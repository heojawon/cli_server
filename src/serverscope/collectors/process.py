"""Read-only Linux process collection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str
    user: str
    state: str
    cpu_percent: float
    memory_percent: float
    rss_kb: int | None
    elapsed: str
    elapsed_seconds: int | None
    command: str


@dataclass(frozen=True)
class ProcessSnapshot:
    processes: tuple[ProcessInfo, ...] = ()
    error: str | None = None


def _elapsed(seconds: int | None) -> str:
    if seconds is None:
        return ""
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)
    if days:
        return f"{days}-{hours:02d}:{minutes:02d}:{secs:02d}"
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _parse_processes(output: str) -> tuple[ProcessInfo, ...]:
    processes: list[ProcessInfo] = []
    for line in output.splitlines():
        fields = line.strip().split(None, 8)
        if len(fields) < 9:
            continue
        pid_text, name, user, state, cpu, mem, rss, elapsed, command = fields
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        try:
            cpu_percent = float(cpu)
        except ValueError:
            cpu_percent = 0.0
        try:
            memory_percent = float(mem)
        except ValueError:
            memory_percent = 0.0
        try:
            rss_kb = int(rss)
        except ValueError:
            rss_kb = None
        try:
            elapsed_seconds = int(elapsed)
        except ValueError:
            elapsed_seconds = None
        processes.append(
            ProcessInfo(
                pid=pid,
                name=name,
                user=user,
                state=state,
                cpu_percent=cpu_percent,
                memory_percent=memory_percent,
                rss_kb=rss_kb,
                elapsed=_elapsed(elapsed_seconds),
                elapsed_seconds=elapsed_seconds,
                command=command,
            )
        )
    return tuple(processes)


class ProcessCollector:
    """Collect bounded process information from a Linux host."""

    def __init__(self, executor: object, limit: int = 200) -> None:
        self.executor = executor
        self.limit = limit

    async def collect(
        self,
        limit: int | None = None,
        sort_by: Literal["cpu", "memory", "pid", "name"] = "cpu",
    ) -> ProcessSnapshot:
        limit = max(1, min(int(self.limit if limit is None else limit), 1000))
        command = "ps -eo pid=,comm=,user=,stat=,%cpu=,%mem=,rss=,etimes=,args="
        try:
            result = await self.executor.run(command, timeout=None)
            status = getattr(result, "exit_status", None)
            if status != 0:
                stderr = (getattr(result, "stderr", "") or "").strip()
                raise RuntimeError(
                    f"command failed with exit status {status}" + (f": {stderr}" if stderr else "")
                )
            processes = list(_parse_processes(getattr(result, "stdout", "") or ""))
            if sort_by == "memory":
                processes.sort(
                    key=lambda item: (item.memory_percent, item.rss_kb or 0),
                    reverse=True,
                )
            elif sort_by == "pid":
                processes.sort(key=lambda item: item.pid)
            elif sort_by == "name":
                processes.sort(key=lambda item: (item.name.lower(), item.pid))
            else:
                processes.sort(key=lambda item: (item.cpu_percent, item.pid), reverse=True)
            return ProcessSnapshot(processes=tuple(processes[:limit]))
        except Exception as exc:
            return ProcessSnapshot(error=str(exc))
