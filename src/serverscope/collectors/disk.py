"""Mounted filesystem usage collection using df."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from ._common import run_readonly

_PARTITION = re.compile(r"(?:sd[a-z]+\d+|vd[a-z]+\d+|xvd[a-z]+\d+|nvme\d+n\d+p\d+|mmcblk\d+p\d+)$")


@dataclass(frozen=True)
class DiskInfo:
    filesystem: str
    filesystem_type: str | None
    size_bytes: int | None
    used_bytes: int | None
    available_bytes: int | None
    use_percent: int | None
    mountpoint: str | None


@dataclass(frozen=True)
class DiskSnapshot:
    filesystems: tuple[DiskInfo, ...] = ()
    read_bytes_per_second: float | None = None
    write_bytes_per_second: float | None = None
    io_in_progress: int | None = None
    io_error: str | None = None
    error: str | None = None


def _parse_df(output: str) -> tuple[DiskInfo, ...]:
    rows: list[DiskInfo] = []
    lines = output.splitlines()
    for line in lines[1:]:
        fields = line.split(None, 6)
        if len(fields) < 7:
            continue
        try:
            size, used, available = (int(value) for value in fields[2:5])
        except ValueError:
            size = used = available = None
        pct = fields[5].rstrip("%")
        try:
            use_percent = int(pct)
        except ValueError:
            use_percent = None
        rows.append(
            DiskInfo(
                filesystem=fields[0],
                filesystem_type=fields[1] or None,
                size_bytes=size,
                used_bytes=used,
                available_bytes=available,
                use_percent=use_percent,
                mountpoint=fields[6].replace(r"\040", " "),
            )
        )
    return tuple(rows)


def _parse_diskstats(output: str) -> tuple[int, int, int]:
    sectors_read = 0
    sectors_written = 0
    io_in_progress = 0
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 10:
            continue
        name = fields[2]
        if name.startswith(("loop", "ram")) or _PARTITION.fullmatch(name):
            continue
        try:
            sectors_read += int(fields[5])
            sectors_written += int(fields[9])
            io_in_progress += int(fields[11]) if len(fields) > 11 else 0
        except ValueError:
            continue
    return sectors_read * 512, sectors_written * 512, io_in_progress


class DiskCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor
        self._previous_io: tuple[int, int] | None = None
        self._sampled_at: float | None = None

    async def collect(self) -> DiskSnapshot:
        try:
            filesystems = _parse_df(await run_readonly(self.executor, "df -P -T -B1"))
        except Exception as exc:
            return DiskSnapshot(error=str(exc))
        try:
            io_counters = _parse_diskstats(await run_readonly(self.executor, "cat /proc/diskstats"))
        except Exception as exc:
            return DiskSnapshot(filesystems=filesystems, io_error=str(exc))

        sampled_at = time.monotonic()
        elapsed = sampled_at - self._sampled_at if self._sampled_at is not None else None
        read_rate = write_rate = None
        if self._previous_io is not None and elapsed and elapsed > 0:
            read_rate = self._rate(self._previous_io[0], io_counters[0], elapsed)
            write_rate = self._rate(self._previous_io[1], io_counters[1], elapsed)
        self._previous_io = io_counters
        self._sampled_at = sampled_at
        return DiskSnapshot(
            filesystems=filesystems,
            read_bytes_per_second=read_rate,
            write_bytes_per_second=write_rate,
            io_in_progress=io_counters[2],
        )

    @staticmethod
    def _rate(previous: int, current: int, elapsed: float) -> float | None:
        if current < previous:
            return None
        return (current - previous) / elapsed
