"""CPU information collection using Linux lscpu output."""

from __future__ import annotations

from dataclasses import dataclass

from ._common import parse_int, run_readonly


@dataclass(frozen=True)
class CPUInfo:
    architecture: str | None = None
    model_name: str | None = None
    vendor: str | None = None
    sockets: int | None = None
    cores_per_socket: int | None = None
    threads_per_core: int | None = None
    logical_cpus: int | None = None
    mhz: float | None = None
    usage_percent: float | None = None
    iowait_percent: float | None = None
    error: str | None = None


def _parse_lscpu(output: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        result[key.strip().lower()] = value.strip()
    return result


def _parse_cpu_times(output: str) -> tuple[int, ...] | None:
    for line in output.splitlines():
        fields = line.split()
        if fields and fields[0] == "cpu":
            try:
                return tuple(int(value) for value in fields[1:])
            except ValueError:
                return None
    return None


def _cpu_percent(previous: tuple[int, ...], current: tuple[int, ...]) -> tuple[float, float] | None:
    if len(previous) < 4 or len(current) < 4:
        return None
    length = min(len(previous), len(current), 8)
    deltas = [current[index] - previous[index] for index in range(length)]
    if any(delta < 0 for delta in deltas):
        return None
    total = sum(deltas)
    if total == 0:
        return None
    iowait = deltas[4] if length > 4 else 0
    idle = deltas[3] + iowait
    return 100.0 * (total - idle) / total, 100.0 * iowait / total


class CPUCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor
        self._previous_times: tuple[int, ...] | None = None

    async def collect(self) -> CPUInfo:
        try:
            fields = _parse_lscpu(await run_readonly(self.executor, "lscpu"))
            cpu_times = _parse_cpu_times(await run_readonly(self.executor, "cat /proc/stat"))
            usage = (
                _cpu_percent(self._previous_times, cpu_times)
                if self._previous_times is not None and cpu_times is not None
                else None
            )
            self._previous_times = cpu_times
            mhz_text = fields.get("cpu mhz")
            try:
                mhz = float(mhz_text) if mhz_text else None
            except ValueError:
                mhz = None
            return CPUInfo(
                architecture=fields.get("architecture"),
                model_name=fields.get("model name"),
                vendor=fields.get("vendor id"),
                sockets=parse_int(fields.get("socket(s)")),
                cores_per_socket=parse_int(fields.get("core(s) per socket")),
                threads_per_core=parse_int(fields.get("thread(s) per core")),
                logical_cpus=parse_int(fields.get("cpu(s)")),
                mhz=mhz,
                usage_percent=usage[0] if usage else None,
                iowait_percent=usage[1] if usage else None,
            )
        except Exception as exc:
            return CPUInfo(error=str(exc))
