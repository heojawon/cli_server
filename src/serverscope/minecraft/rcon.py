"""Asynchronous Minecraft Java Edition RCON client."""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass
from typing import Final


class MinecraftRCONError(Exception):
    """Base exception for Minecraft RCON operations."""


class MinecraftRCONTimeoutError(MinecraftRCONError, TimeoutError):
    """The RCON server did not answer before the timeout."""


class MinecraftRCONUnreachableError(MinecraftRCONError, ConnectionError):
    """A TCP connection could not be established."""


class MinecraftRCONAuthenticationError(MinecraftRCONError):
    """The RCON server rejected the password."""


class MinecraftRCONMalformedPacketError(MinecraftRCONError, ValueError):
    """The RCON server sent an invalid packet."""


# Short and status-style aliases keep the module convenient and consistent.
RCONError = MinecraftRCONError
RCONTimeoutError = MinecraftRCONTimeoutError
RCONUnreachableError = MinecraftRCONUnreachableError
RCONAuthenticationError = MinecraftRCONAuthenticationError
RCONMalformedPacketError = MinecraftRCONMalformedPacketError
MinecraftTimeoutError = MinecraftRCONTimeoutError
MinecraftUnreachableError = MinecraftRCONUnreachableError
MinecraftMalformedPayloadError = MinecraftRCONMalformedPacketError
MinecraftRconError = MinecraftRCONError
MinecraftRconTimeoutError = MinecraftRCONTimeoutError
MinecraftRconUnreachableError = MinecraftRCONUnreachableError
MinecraftRconAuthenticationError = MinecraftRCONAuthenticationError
MinecraftRconMalformedPacketError = MinecraftRCONMalformedPacketError

SERVERDATA_AUTH: Final = 3
SERVERDATA_AUTH_RESPONSE: Final = 2
SERVERDATA_EXECCOMMAND: Final = 2
SERVERDATA_RESPONSE_VALUE: Final = 0
MAX_PACKET_SIZE: Final = 4096


@dataclass(frozen=True, slots=True)
class _Packet:
    request_id: int
    packet_type: int
    payload: bytes


def _encode_packet(request_id: int, packet_type: int, payload: str) -> bytes:
    payload_bytes = payload.encode("utf-8")
    if len(payload_bytes) > MAX_PACKET_SIZE - 14:
        raise MinecraftRCONError("RCON command is too large")
    body = struct.pack("<ii", request_id, packet_type) + payload_bytes + b"\0\0"
    return struct.pack("<i", len(body)) + body


async def _read_packet(
    reader: asyncio.StreamReader,
    timeout: float,
) -> _Packet:
    try:
        header = await asyncio.wait_for(reader.readexactly(4), timeout)
        length = struct.unpack("<i", header)[0]
        if length < 10 or length > MAX_PACKET_SIZE:
            raise MinecraftRCONMalformedPacketError(
                f"RCON packet length is invalid: {length}"
            )
        body = await asyncio.wait_for(reader.readexactly(length), timeout)
    except asyncio.IncompleteReadError as exc:
        raise MinecraftRCONMalformedPacketError(
            "server closed before a complete RCON packet"
        ) from exc

    request_id, packet_type = struct.unpack("<ii", body[:8])
    payload = body[8:]
    if len(payload) < 2 or payload[-2:] != b"\0\0":
        raise MinecraftRCONMalformedPacketError(
            "RCON packet payload is missing terminator bytes"
        )
    return _Packet(request_id=request_id, packet_type=packet_type, payload=payload[:-2])


class MinecraftRCONClient:
    """Maintain an authenticated RCON connection to a Minecraft Java server."""

    def __init__(
        self,
        host: str,
        port: int = 25575,
        password: str = "",
        timeout: float = 5.0,
    ) -> None:
        if not isinstance(host, str) or not host.strip():
            raise ValueError("host must not be blank")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("port must be an integer from 1 to 65535")
        if not isinstance(password, str) or not password:
            raise ValueError("password must not be blank")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be positive")

        self.host = host.strip()
        self.port = port
        self.timeout = float(timeout)
        self._password: str | None = password
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._authenticated = False
        self._next_request_id = 1

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(host={self.host!r}, port={self.port}, "
            f"authenticated={self.authenticated})"
        )

    @property
    def connected(self) -> bool:
        return self._reader is not None and self._writer is not None

    @property
    def authenticated(self) -> bool:
        return self._authenticated

    async def connect(self) -> MinecraftRCONClient:
        if self.connected:
            if self.authenticated:
                return self
            await self.close()

        password = self._password
        if password is None:
            raise MinecraftRCONError("the RCON password is not available")

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=self.timeout,
            )
            self._reader = reader
            self._writer = writer
            request_id = self._next_request_id
            self._next_request_id += 1
            await self._send(request_id, SERVERDATA_AUTH, password)
            response = await _read_packet(reader, self.timeout)

            if response.request_id == -1:
                self._authenticated = False
                raise MinecraftRCONAuthenticationError("RCON authentication failed")
            if response.request_id != request_id:
                raise MinecraftRCONMalformedPacketError(
                    "RCON authentication response has an unexpected request id"
                )
            if response.packet_type != SERVERDATA_AUTH_RESPONSE:
                raise MinecraftRCONMalformedPacketError(
                    "RCON authentication response has an unexpected type"
                )
            self._authenticated = True
            self._password = None
            return self
        except TimeoutError as exc:
            await self.close()
            raise MinecraftRCONTimeoutError(
                f"Minecraft RCON timed out after {self.timeout:g}s"
            ) from exc
        except (OSError, asyncio.IncompleteReadError) as exc:
            await self.close()
            raise MinecraftRCONUnreachableError(
                f"cannot reach Minecraft RCON server {self.host}:{self.port}"
            ) from exc
        except (MinecraftRCONAuthenticationError, MinecraftRCONMalformedPacketError):
            await self.close()
            raise

    async def _send(self, request_id: int, packet_type: int, payload: str) -> None:
        if self._writer is None:
            raise MinecraftRCONError("RCON client is not connected")
        try:
            self._writer.write(_encode_packet(request_id, packet_type, payload))
            await asyncio.wait_for(self._writer.drain(), timeout=self.timeout)
        except TimeoutError as exc:
            await self.close()
            raise MinecraftRCONTimeoutError(
                f"Minecraft RCON timed out after {self.timeout:g}s"
            ) from exc
        except OSError as exc:
            await self.close()
            raise MinecraftRCONUnreachableError(
                f"cannot reach Minecraft RCON server {self.host}:{self.port}"
            ) from exc

    async def execute(self, command: str) -> str:
        if not isinstance(command, str) or not command:
            raise ValueError("command must not be blank")
        if not self.connected or not self.authenticated:
            raise MinecraftRCONError("RCON client is not authenticated")
        if self._reader is None:
            raise MinecraftRCONError("RCON client is not connected")

        request_id = self._next_request_id
        self._next_request_id += 1
        sentinel_request_id = self._next_request_id
        self._next_request_id += 1
        try:
            await self._send(request_id, SERVERDATA_EXECCOMMAND, command)
            await self._send(sentinel_request_id, SERVERDATA_RESPONSE_VALUE, "")
            chunks: list[bytes] = []
            while True:
                packet = await _read_packet(self._reader, self.timeout)
                if packet.request_id == sentinel_request_id:
                    if packet.packet_type != SERVERDATA_RESPONSE_VALUE:
                        raise MinecraftRCONMalformedPacketError(
                            "RCON sentinel response has an unexpected type"
                        )
                    break
                if packet.request_id != request_id:
                    raise MinecraftRCONMalformedPacketError(
                        "RCON command response has an unexpected request id"
                    )
                if packet.packet_type != SERVERDATA_RESPONSE_VALUE:
                    raise MinecraftRCONMalformedPacketError(
                        "RCON command response has an unexpected type"
                    )
                chunks.append(packet.payload)
            try:
                return b"".join(chunks).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MinecraftRCONMalformedPacketError(
                    "RCON command response is not valid UTF-8"
                ) from exc
        except TimeoutError as exc:
            await self.close()
            raise MinecraftRCONTimeoutError(
                f"Minecraft RCON timed out after {self.timeout:g}s"
            ) from exc
        except OSError as exc:
            await self.close()
            raise MinecraftRCONUnreachableError(
                f"connection to Minecraft RCON server {self.host}:{self.port} was lost"
            ) from exc

    async def close(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        self._authenticated = False
        self._password = None
        if writer is not None:
            writer.close()
            wait_closed = getattr(writer, "wait_closed", None)
            if callable(wait_closed):
                result = wait_closed()
                if hasattr(result, "__await__"):
                    try:
                        await result
                    except (OSError, TimeoutError):
                        pass

    command = execute
    send_command = execute

    async def __aenter__(self) -> MinecraftRCONClient:
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()


MinecraftRconClient = MinecraftRCONClient
RCONClient = MinecraftRCONClient
RconClient = MinecraftRCONClient


async def query_minecraft_rcon(
    host: str,
    password: str,
    command: str,
    port: int = 25575,
    timeout: float = 5.0,
) -> str:
    """Authenticate, execute one command, and close the RCON connection."""

    client = MinecraftRCONClient(host, port=port, password=password, timeout=timeout)
    try:
        await client.connect()
        return await client.execute(command)
    finally:
        await client.close()


execute_rcon_command = query_minecraft_rcon
rcon_command = query_minecraft_rcon
