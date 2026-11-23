"""Memory and swap information collection from /proc/meminfo."""

from __future__ import annotations

from dataclasses import dataclass

from ._common import run_readonly


@dataclass(frozen=True)
class MemoryInfo:
    total_bytes: int | None = None
    available_bytes: int | None = None
    free_bytes: int | None = None
    buffers_bytes: int | None = None
    cached_bytes: int | None = None
    swap_total_bytes: int | None = None
    swap_free_bytes: int | None = None
    error: str | None = None


def _parse_meminfo(output: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        parts = raw_value.strip().split()
        if not parts:
            continue
        try:
            amount = int(parts[0])
        except ValueError:
            continue
        # Linux reports these entries in kB; keep bytes in the public model.
        values[key] = amount * 1024 if len(parts) > 1 and parts[1].lower() == "kb" else amount
    return values


class MemoryCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> MemoryInfo:
        try:
            values = _parse_meminfo(await run_readonly(self.executor, "cat /proc/meminfo"))
            return MemoryInfo(
                total_bytes=values.get("MemTotal"),
                available_bytes=values.get("MemAvailable"),
                free_bytes=values.get("MemFree"),
                buffers_bytes=values.get("Buffers"),
                cached_bytes=values.get("Cached"),
                swap_total_bytes=values.get("SwapTotal"),
                swap_free_bytes=values.get("SwapFree"),
            )
        except Exception as exc:
            return MemoryInfo(error=str(exc))
