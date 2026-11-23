"""Linux distribution and kernel information collection."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ._common import run_readonly


@dataclass(frozen=True)
class SystemInfo:
    name: str | None = None
    version: str | None = None
    id: str | None = None
    pretty_name: str | None = None
    kernel_name: str | None = None
    kernel_release: str | None = None
    architecture: str | None = None
    hostname: str | None = None
    uptime_seconds: float | None = None
    load_average: tuple[float, float, float] | None = None
    error: str | None = None


def _parse_os_release(output: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z0-9_]+", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            quote = value[0]
            value = value[1:-1]
            if quote == '"':
                value = re.sub(r"\\([\\\"$`])", r"\1", value)
        values[key] = value
    return values


class SystemInfoCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> SystemInfo:
        try:
            release = await run_readonly(self.executor, "cat /etc/os-release")
            uname = await run_readonly(self.executor, "uname -srm")
            details = await run_readonly(
                self.executor, "hostname; cat /proc/uptime; cat /proc/loadavg"
            )
            uname_parts = uname.strip().split()
            detail_lines = details.splitlines()
            uptime_parts = detail_lines[1].split() if len(detail_lines) > 1 else []
            load_parts = detail_lines[2].split() if len(detail_lines) > 2 else []
            try:
                uptime_seconds = float(uptime_parts[0]) if uptime_parts else None
            except ValueError:
                uptime_seconds = None
            try:
                load_average = tuple(float(value) for value in load_parts[:3])
                if len(load_average) != 3:
                    load_average = None
            except ValueError:
                load_average = None
            os_release = _parse_os_release(release)
            return SystemInfo(
                name=os_release.get("NAME"),
                version=os_release.get("VERSION_ID"),
                id=os_release.get("ID"),
                pretty_name=os_release.get("PRETTY_NAME"),
                kernel_name=uname_parts[0] if len(uname_parts) > 0 else None,
                kernel_release=uname_parts[1] if len(uname_parts) > 1 else None,
                architecture=uname_parts[2] if len(uname_parts) > 2 else None,
                hostname=detail_lines[0].strip() if detail_lines else None,
                uptime_seconds=uptime_seconds,
                load_average=load_average,
            )
        except Exception as exc:
            return SystemInfo(error=str(exc))
