"""SSH connection support."""

from .executor import SSHExecutor
from .manager import SSHConnectionManager
from .ssh import (
    SSHAuthenticationError,
    SSHCommandResult,
    SSHConnectionError,
    SSHProfile,
    SSHResult,
    SSHTimeoutError,
)

__all__ = [
    "SSHAuthenticationError",
    "SSHConnectionError",
    "SSHProfile",
    "SSHResult",
    "SSHCommandResult",
    "SSHTimeoutError",
    "SSHConnectionManager",
    "SSHExecutor",
]
