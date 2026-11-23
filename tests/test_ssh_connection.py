from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import asyncssh
import pytest

from serverscope.connection.executor import SSHExecutor
from serverscope.connection.manager import SSHConnectionManager
from serverscope.connection.ssh import (
    SSHProfile,
    SSHTimeoutError,
)


class FakeConnection:
    def __init__(self, result: SimpleNamespace | None = None) -> None:
        self.result = result
        self.run = AsyncMock(
            return_value=result or SimpleNamespace(stdout="ok", stderr="", exit_status=0)
        )
        self.close = Mock()
        self.wait_closed = AsyncMock()
        self.is_closed = Mock(return_value=False)


@pytest.mark.asyncio
async def test_profile_resolves_server_profile_fields(monkeypatch) -> None:
    connection = FakeConnection()
    monkeypatch.setattr(asyncssh, "connect", AsyncMock(return_value=connection))

    manager = SSHConnectionManager()
    profile = SimpleNamespace(
        host="resolved.example",
        port=2222,
        user="deploy",
        key_path="/keys/deploy",
        alias="prod",
    )
    result = await manager.connect_profile(SSHProfile.from_profile(profile))

    assert result is connection
    kwargs = asyncssh.connect.await_args.kwargs
    assert kwargs["port"] == 2222
    assert kwargs["username"] == "deploy"
    assert kwargs["client_keys"] == ["/keys/deploy"]
    assert "known_hosts" not in kwargs
    await manager.close()


@pytest.mark.asyncio
async def test_connection_is_reused(monkeypatch) -> None:
    connection = FakeConnection()
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(asyncssh, "connect", connect)

    manager = SSHConnectionManager()
    first = await manager.connect("host", username="alice")
    second = await manager.connect("host", username="alice")

    assert first is second
    assert connect.await_count == 1
    await manager.close()


@pytest.mark.asyncio
async def test_password_callback_is_passed_without_password_storage(monkeypatch) -> None:
    connection = FakeConnection()
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(asyncssh, "connect", connect)

    async def password_callback() -> str:
        return "secret"

    manager = SSHConnectionManager()
    await manager.connect("host", password_callback=password_callback)
    kwargs = connect.await_args.kwargs

    assert kwargs["password_cb"] is password_callback
    assert "password" not in kwargs
    await manager.close()


@pytest.mark.asyncio
async def test_executor_returns_typed_result(monkeypatch) -> None:
    connection = FakeConnection(SimpleNamespace(stdout="hello", stderr="warning", exit_status=7))
    monkeypatch.setattr(asyncssh, "connect", AsyncMock(return_value=connection))

    executor = SSHExecutor("host", username="alice")
    result = await executor.run("printf hello", timeout=2)

    assert result.stdout == "hello"
    assert result.stderr == "warning"
    assert result.exit_status == 7
    assert result.elapsed >= 0
    await executor.close()


@pytest.mark.asyncio
async def test_executor_enforces_command_timeout(monkeypatch) -> None:
    connection = FakeConnection()

    async def slow_run(command: str, check: bool = False) -> SimpleNamespace:
        await asyncio.sleep(1)
        return SimpleNamespace(stdout="", stderr="", exit_status=0)

    connection.run = slow_run
    monkeypatch.setattr(asyncssh, "connect", AsyncMock(return_value=connection))

    executor = SSHExecutor("host")
    with pytest.raises(SSHTimeoutError):
        await executor.run("sleep 10", timeout=0.01)
    await executor.close()
