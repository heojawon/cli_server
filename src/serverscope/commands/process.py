"""Process management helpers with explicit confirmation."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

Confirmation = Callable[[str], bool | Awaitable[bool]]


@dataclass(frozen=True)
class ProcessActionResult:
    success: bool
    confirmed: bool
    command: str | None = None
    stdout: str = ""
    stderr: str = ""
    exit_status: int | None = None


def validate_pid(pid: int) -> int:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("pid must be a positive integer")
    return pid


async def _confirm(confirm: Confirmation | None, prompt: str) -> bool:
    if confirm is None:
        raise ValueError("explicit confirmation callback is required")
    result = confirm(prompt)
    if inspect.isawaitable(result):
        result = await result
    return result is True


async def _run_action(
    executor: object,
    pid: int,
    signal: str,
    confirm: Confirmation | None,
) -> ProcessActionResult:
    pid = validate_pid(pid)
    prompt = f"Send {signal} to process {pid}?"
    if not await _confirm(confirm, prompt):
        return ProcessActionResult(success=False, confirmed=False)
    command = f"kill -{signal} {pid}"
    result = await executor.run(command, timeout=None)
    status = getattr(result, "exit_status", None)
    return ProcessActionResult(
        success=status == 0,
        confirmed=True,
        command=command,
        stdout=getattr(result, "stdout", "") or "",
        stderr=getattr(result, "stderr", "") or "",
        exit_status=status,
    )


async def terminate_process(
    executor: object,
    pid: int,
    confirm: Confirmation | None,
) -> ProcessActionResult:
    return await _run_action(executor, pid, "TERM", confirm)


async def restart_process(
    executor: object,
    pid: int,
    confirm: Confirmation | None,
) -> ProcessActionResult:
    return await _run_action(executor, pid, "HUP", confirm)


class ProcessManager:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def terminate(self, pid: int, confirm: Confirmation | None) -> ProcessActionResult:
        return await terminate_process(self.executor, pid, confirm)

    async def restart(self, pid: int, confirm: Confirmation | None) -> ProcessActionResult:
        return await restart_process(self.executor, pid, confirm)
