"""AsyncSSH connection lifecycle and reuse."""

from __future__ import annotations

import asyncio

try:
    import asyncssh
except ImportError as exc:  # pragma: no cover - exercised only in broken environments
    asyncssh = None
    _ASYNCSSH_IMPORT_ERROR = exc
else:
    _ASYNCSSH_IMPORT_ERROR = None

from .ssh import (
    PasswordCallback,
    SSHAuthenticationError,
    SSHConnectionError,
    SSHHostKeyError,
    SSHProfile,
)


class SSHConnectionManager:
    """Create, reuse, and close AsyncSSH connections."""

    def __init__(self) -> None:
        self._connections: dict[
            tuple[str, int, str | None, str | None],
            object,
        ] = {}
        self._callbacks: dict[
            tuple[str, int, str | None, str | None],
            PasswordCallback,
        ] = {}
        self._locks: dict[
            tuple[str, int, str | None, str | None],
            asyncio.Lock,
        ] = {}

    async def connect(
        self,
        host: str,
        port: int = 22,
        username: str | None = None,
        client_key: str | None = None,
        password_callback: PasswordCallback | None = None,
        connect_timeout: float = 10.0,
        keepalive_interval: float = 30.0,
    ) -> object:
        """Connect to an SSH endpoint and reuse a live connection.

        Host-key checking is left enabled by omitting ``known_hosts=None``.
        """
        if asyncssh is None:
            raise SSHConnectionError(
                "AsyncSSH is required but not installed"
            ) from _ASYNCSSH_IMPORT_ERROR
        if connect_timeout <= 0:
            raise ValueError("connect_timeout must be greater than zero")
        if keepalive_interval < 0:
            raise ValueError("keepalive_interval must not be negative")

        profile = SSHProfile(
            host=host,
            port=port,
            username=username,
            client_key=client_key,
        )
        key = profile.cache_key()
        lock = self._locks.setdefault(key, asyncio.Lock())

        async with lock:
            connection = self._connections.get(key)
            if connection is not None and not getattr(connection, "is_closed", lambda: True)():
                return connection

            kwargs: dict[str, object] = {}
            if username is not None:
                kwargs["username"] = username
            if client_key is not None:
                kwargs["client_keys"] = [client_key]
            if password_callback is not None:
                kwargs["password_cb"] = password_callback
            kwargs["connect_timeout"] = connect_timeout
            kwargs["keepalive_interval"] = keepalive_interval

            try:
                connection = await asyncssh.connect(
                    host,
                    port=port,
                    **kwargs,
                )
            except asyncssh.Error as exc:
                if isinstance(exc, asyncssh.HostKeyNotVerifiable):
                    raise SSHHostKeyError(
                        f"Host key for {host}:{port} is not trusted or has changed. "
                        "Verify its fingerprint out of band before trusting it."
                    ) from exc
                authentication_types = tuple(
                    cls
                    for cls in (
                        getattr(asyncssh, "PermissionDenied", None),
                        getattr(asyncssh, "AuthenticationError", None),
                    )
                    if isinstance(cls, type)
                )
                if authentication_types and isinstance(exc, authentication_types):
                    raise SSHAuthenticationError(
                        f"SSH authentication failed for {username or 'user'}@{host}:{port}"
                    ) from exc
                raise SSHConnectionError(
                    f"Could not connect to SSH server {host}:{port}: {exc}"
                ) from exc
            except (TimeoutError, OSError) as exc:
                raise SSHConnectionError(
                    f"Could not connect to SSH server {host}:{port}: {exc}"
                ) from exc

            self._connections[key] = connection
            if password_callback is not None:
                self._callbacks[key] = password_callback
            return connection

    async def connect_profile(
        self,
        profile: SSHProfile,
        password_callback: PasswordCallback | None = None,
        connect_timeout: float = 10.0,
        keepalive_interval: float = 30.0,
    ) -> object:
        """Connect using an already resolved (possibly alias-resolved) profile."""
        return await self.connect(
            host=profile.host,
            port=profile.port,
            username=profile.username,
            client_key=profile.client_key,
            password_callback=password_callback,
            connect_timeout=connect_timeout,
            keepalive_interval=keepalive_interval,
        )

    async def get_connection(
        self,
        host: str,
        port: int = 22,
        username: str | None = None,
        client_key: str | None = None,
        password_callback: PasswordCallback | None = None,
        connect_timeout: float = 10.0,
        keepalive_interval: float = 30.0,
    ) -> object:
        """Alias for :meth:`connect`."""
        return await self.connect(
            host=host,
            port=port,
            username=username,
            client_key=client_key,
            password_callback=password_callback,
            connect_timeout=connect_timeout,
            keepalive_interval=keepalive_interval,
        )

    async def close(self, connection: object | None = None) -> None:
        """Close one connection or all connections when no connection is given."""
        if connection is not None:
            connection.close()
            wait_closed = getattr(connection, "wait_closed", None)
            if wait_closed is not None:
                await wait_closed()
            for key, cached in list(self._connections.items()):
                if cached is connection:
                    del self._connections[key]
                    self._callbacks.pop(key, None)
                    self._locks.pop(key, None)
            return

        connections = list(self._connections.values())
        self._connections.clear()
        self._callbacks.clear()
        self._locks.clear()
        for cached in connections:
            cached.close()
        for cached in connections:
            wait_closed = getattr(cached, "wait_closed", None)
            if wait_closed is not None:
                await wait_closed()

    async def __aenter__(self) -> SSHConnectionManager:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()
