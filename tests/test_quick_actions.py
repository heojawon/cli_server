from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from serverscope.actions import (
    ActionConfigError,
    ActionRegistry,
    ConfirmationDeniedError,
    ConfirmationRequiredError,
)


def test_parse_actions_validates_fields_and_unique_ids() -> None:
    text = """
[[actions]]
id = "check-host"
name = "Check host"
description = "Print a static hostname."
command = "hostname"
timeout = 5

[[actions]]
id = "check-host"
name = "Duplicate"
description = "This is duplicate."
command = "uptime"
"""
    with pytest.raises(ActionConfigError, match="duplicate action identifier"):
        ActionRegistry.from_toml(text)

    bad = """
[[actions]]
id = "bad"
name = "Bad"
description = "Unsafe interpolation."
command = "echo {server_name}"
"""
    with pytest.raises(ActionConfigError, match="unsafe shell syntax"):
        ActionRegistry.from_toml(bad)


@pytest.mark.asyncio
async def test_read_only_action_uses_executor_protocol() -> None:
    executor = SimpleNamespace(
        run=AsyncMock(
            return_value=SimpleNamespace(
                stdout="host-a",
                stderr="",
                exit_status=0,
            )
        )
    )
    registry = ActionRegistry()

    result = await registry.run(executor, "hostname", timeout=3)

    assert result.stdout == "host-a"
    assert result.stderr == ""
    assert result.exit_status == 0
    executor.run.assert_awaited_once_with("hostname", timeout=3)


@pytest.mark.asyncio
async def test_mutating_action_requires_and_honors_confirmation() -> None:
    text = """
[[actions]]
id = "restart-service"
name = "Restart service"
description = "Restart a fixed service."
command = "systemctl restart nginx"
mutating = true
"""
    registry = ActionRegistry.from_toml(text)
    executor = SimpleNamespace(run=AsyncMock())

    with pytest.raises(ConfirmationRequiredError):
        await registry.run(executor, "restart-service")
    executor.run.assert_not_awaited()

    with pytest.raises(ConfirmationDeniedError):
        await registry.run(executor, "restart-service", confirmation=lambda action: False)
    executor.run.assert_not_awaited()

    executor.run.return_value = SimpleNamespace(stdout="", stderr="", exit_status=0)
    confirmation = AsyncMock(return_value=True)
    result = await registry.run(
        executor,
        "restart-service",
        confirmation=confirmation,
    )

    assert result.exit_status == 0
    confirmation.assert_awaited_once()
    executor.run.assert_awaited_once_with("systemctl restart nginx", timeout=None)


@pytest.mark.asyncio
async def test_execution_errors_are_normalized() -> None:
    registry = ActionRegistry()
    executor = SimpleNamespace(run=AsyncMock(side_effect=RuntimeError("offline")))

    with pytest.raises(Exception, match="quick action 'hostname' failed"):
        await registry.run(executor, "hostname")
