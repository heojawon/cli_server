from __future__ import annotations

import os
import socket
import stat
from pathlib import Path

import asyncssh


class HostKeyStoreError(RuntimeError):
    """A known-host key could not be safely stored."""


def default_known_hosts_path() -> Path:
    return Path.home() / ".ssh" / "known_hosts"


def has_host_entry(host: str, port: int, path: str | Path | None = None) -> bool:
    known_hosts_path = Path(path) if path is not None else default_known_hosts_path()
    try:
        known_hosts = asyncssh.read_known_hosts(str(known_hosts_path))
    except FileNotFoundError:
        return False
    try:
        addresses = {
            entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        }
    except socket.gaierror:
        addresses = {"0.0.0.0"}
    try:
        return any(
            any(asyncssh.match_known_hosts(known_hosts, host, address, port))
            for address in addresses
        )
    except (OSError, ValueError) as error:
        raise HostKeyStoreError(f"Could not inspect known-hosts file: {error}") from error


def store_host_key(
    host: str,
    port: int,
    key: asyncssh.SSHKey,
    path: str | Path | None = None,
) -> Path:
    """Store a user-approved host key without overwriting existing host entries."""
    known_hosts_path = Path(path) if path is not None else default_known_hosts_path()
    if has_host_entry(host, port, known_hosts_path):
        raise HostKeyStoreError(
            "A known-host entry already exists for this endpoint. "
            "Do not replace it automatically; verify any key change out of band."
        )

    public_key = key.export_public_key("openssh").decode("ascii").strip().split()
    if len(public_key) < 2:
        raise HostKeyStoreError("Could not export a valid OpenSSH public host key")
    host_token = host if port == 22 else f"[{host}]:{port}"
    line = f"{host_token} {public_key[0]} {public_key[1]}\n"
    try:
        known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            known_hosts_path.parent.chmod(stat.S_IRWXU)
        descriptor = os.open(
            known_hosts_path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            stat.S_IRUSR | stat.S_IWUSR,
        )
        try:
            if os.name == "posix":
                os.fchmod(descriptor, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(descriptor, "a", encoding="ascii", newline="\n") as stream:
                descriptor = -1
                stream.write(line)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except (OSError, UnicodeError) as error:
        raise HostKeyStoreError(
            f"Could not update known-hosts file '{known_hosts_path}': {error}"
        ) from error
    return known_hosts_path
