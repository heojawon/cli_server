"""Shared helpers for read-only Linux collectors."""

from __future__ import annotations

from typing import Any


class CommandError(RuntimeError):
    """Raised when an executor command cannot be completed successfully."""


async def run_readonly(executor: Any, command: str) -> str:
    """Run a fixed, read-only command through the supplied executor."""
    result = await executor.run(command)
    status = getattr(result, "exit_status", None)
    if status != 0:
        stderr = (getattr(result, "stderr", "") or "").strip()
        detail = f": {stderr}" if stderr else ""
        raise CommandError(f"command failed with exit status {status}{detail}")
    return getattr(result, "stdout", "") or ""


def parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return None
