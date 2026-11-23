"""SSH command executor implementing the collector-facing run contract."""

from __future__ import annotations

import asyncio
import time

from .manager import SSHConnectionManager
from .ssh import (
    PasswordCallback,
    SSHConnectionError,
    SSHResult,
    SSHTimeoutError,
)


class SSHExecutor:
    """Execute commands over a reusable SSH connection."""

    def __init__(
        self,
        host: str | object | None = None,
        port: int = 22,
        username: str | None = None,
        client_key: str | None = None,
        password_callback: PasswordCallback | None = None,
        manager: SSHConnectionManager | None = None,
        profile: object | None = None,
        key_path: str | None = None,
        connect_timeout: float = 10.0,
        keepalive_interval: float = 30.0,
    ) -> None:
        if profile is not None:
            from .ssh import SSHProfile

            resolved = (
                profile if isinstance(profile, SSHProfile) else SSHProfile.from_profile(profile)
            )
            host = resolved.host
            port = resolved.port
            username = resolved.username
            client_key = resolved.client_key
        if key_path is not None:
            client_key = key_path
        if host is None:
            raise ValueError("host or profile must be provided")
        self.host = str(host)
        self.port = int(port)
        self.username = username
        self.client_key = client_key
        self.password_callback = password_callback
        self.manager = manager or SSHConnectionManager()
        self.connect_timeout = connect_timeout
        self.keepalive_interval = keepalive_interval

    async def connect(self) -> object:
        return await self.manager.connect(
            host=self.host,
            port=self.port,
            username=self.username,
            client_key=self.client_key,
            password_callback=self.password_callback,
            connect_timeout=self.connect_timeout,
            keepalive_interval=self.keepalive_interval,
        )

    async def run(
        self,
        command: str,
        timeout: float | None = None,
    ) -> SSHResult:
        """Run a command and return separate output streams and timing."""
        if not isinstance(command, str) or not command:
            raise ValueError("command must be a non-empty string")
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be greater than zero")

        connection = await self.connect()
        started = time.perf_counter()
        try:
            if timeout is None:
                completed = await connection.run(command, check=False)
            else:
                completed = await asyncio.wait_for(
                    connection.run(command, check=False),
                    timeout=timeout,
                )
        except TimeoutError as exc:
            elapsed = time.perf_counter() - started
            raise SSHTimeoutError(f"SSH command timed out after {timeout:g} seconds") from exc
        except Exception as exc:
            if isinstance(exc, (SSHConnectionError,)):
                raise
            raise SSHConnectionError(f"SSH command failed: {exc}") from exc

        elapsed = time.perf_counter() - started
        return SSHResult(
            stdout=str(completed.stdout or ""),
            stderr=str(completed.stderr or ""),
            exit_status=int(completed.exit_status),
            elapsed=elapsed,
        )

    async def close(self) -> None:
        await self.manager.close()
