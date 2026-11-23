"""Low-level SSH types and connection helpers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

PasswordCallback = Callable[[], Awaitable[str]]


class SSHConnectionError(RuntimeError):
    """An SSH connection or command operation failed."""


class SSHAuthenticationError(SSHConnectionError):
    """SSH authentication failed."""


class SSHHostKeyError(SSHConnectionError):
    """The host key is unknown or doesn't match the trusted key."""


class SSHTimeoutError(SSHConnectionError):
    """An SSH operation exceeded its timeout."""


@dataclass(frozen=True)
class SSHProfile:
    """A resolved SSH connection profile.

    Password callbacks are intentionally excluded from persistence-oriented
    representations and are held only by the connection setup API.
    """

    host: str
    port: int = 22
    username: str | None = None
    client_key: str | None = None
    alias: str | None = None
    key_path: str | None = None

    def __post_init__(self) -> None:
        if not self.host or not self.host.strip():
            raise ValueError("host must not be empty")
        if any(
            character.isspace() or ord(character) < 0x20 or character in "@/\\"
            for character in self.host
        ):
            raise ValueError("host must be a hostname or IP address")
        if not 1 <= self.port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if self.key_path is not None and self.client_key is None:
            object.__setattr__(self, "client_key", self.key_path)
        if self.client_key is not None and self.key_path is None:
            object.__setattr__(self, "key_path", self.client_key)

    def cache_key(self) -> tuple[str, int, str | None, str | None]:
        return (self.host, self.port, self.username, self.client_key)

    @classmethod
    def from_profile(cls, profile: object) -> SSHProfile:
        """Create a resolved profile from a ServerProfile-compatible object."""
        host = str(getattr(profile, "host"))
        port = int(getattr(profile, "port", 22))
        username = getattr(profile, "user", None)
        if username is None:
            username = getattr(profile, "username", None)
        key_path = getattr(profile, "key_path", None)
        if key_path is None:
            key_path = getattr(profile, "client_key", None)
        alias = getattr(profile, "alias", None)
        return cls(
            host=host,
            port=port,
            username=str(username) if username is not None else None,
            key_path=str(key_path) if key_path is not None else None,
            alias=str(alias) if alias is not None else None,
        )


@dataclass(frozen=True)
class SSHResult:
    """Typed result of an SSH command."""

    stdout: str
    stderr: str
    exit_status: int
    elapsed: float


# Common descriptive aliases for callers that prefer connection/result names.
SSHCommandResult = SSHResult
