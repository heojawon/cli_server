"""systemd service management helpers with explicit confirmation."""

from __future__ import annotations

import inspect
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

Confirmation = Callable[[str], bool | Awaitable[bool]]
_SERVICE_NAME = re.compile(r"^[A-Za-z0-9_.@:-]+$")


@dataclass(frozen=True)
class ServiceActionResult:
    success: bool
    confirmed: bool
    command: str | None = None
    stdout: str = ""
    stderr: str = ""
    exit_status: int | None = None


def validate_service_name(name: str) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError("service name must be non-empty")
    if len(name) > 256:
        raise ValueError("service name is too long")
    if name.startswith("-") or not _SERVICE_NAME.fullmatch(name):
        raise ValueError("invalid systemd service name")
    return name


async def _confirm(confirm: Confirmation | None, prompt: str) -> bool:
    if confirm is None:
        raise ValueError("explicit confirmation callback is required")
    result = confirm(prompt)
    if inspect.isawaitable(result):
        result = await result
    return result is True


async def _run_action(
    executor: object,
    action: str,
    service_name: str,
    confirm: Confirmation | None,
) -> ServiceActionResult:
    service_name = validate_service_name(service_name)
    if not await _confirm(confirm, f"{action.capitalize()} systemd service '{service_name}'?"):
        return ServiceActionResult(success=False, confirmed=False)
    quoted_name = shlex.quote(service_name)
    command = f"systemctl {action} {quoted_name}"
    result = await executor.run(command, timeout=None)
    status = getattr(result, "exit_status", None)
    return ServiceActionResult(
        success=status == 0,
        confirmed=True,
        command=command,
        stdout=getattr(result, "stdout", "") or "",
        stderr=getattr(result, "stderr", "") or "",
        exit_status=status,
    )


async def restart_service(
    executor: object,
    service_name: str,
    confirm: Confirmation | None,
) -> ServiceActionResult:
    return await _run_action(executor, "restart", service_name, confirm)


async def start_service(
    executor: object,
    service_name: str,
    confirm: Confirmation | None,
) -> ServiceActionResult:
    return await _run_action(executor, "start", service_name, confirm)


async def stop_service(
    executor: object,
    service_name: str,
    confirm: Confirmation | None,
) -> ServiceActionResult:
    return await _run_action(executor, "stop", service_name, confirm)


class ServiceManager:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def restart(self, service_name: str, confirm: Confirmation | None) -> ServiceActionResult:
        return await restart_service(self.executor, service_name, confirm)

    async def start(self, service_name: str, confirm: Confirmation | None) -> ServiceActionResult:
        return await start_service(self.executor, service_name, confirm)

    async def stop(self, service_name: str, confirm: Confirmation | None) -> ServiceActionResult:
        return await stop_service(self.executor, service_name, confirm)
