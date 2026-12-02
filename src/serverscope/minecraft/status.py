"""Asynchronous Minecraft Java Edition server status queries."""

from __future__ import annotations

import asyncio
import json
import struct
from dataclasses import dataclass


class MinecraftStatusError(Exception):
    """Base exception for Minecraft status queries."""


class MinecraftTimeoutError(MinecraftStatusError, TimeoutError):
    """The Minecraft server did not answer before the query timeout."""


class MinecraftUnreachableError(MinecraftStatusError, ConnectionError):
    """A TCP connection could not be established to the Minecraft server."""


class MinecraftMalformedPayloadError(MinecraftStatusError, ValueError):
    """The server returned a response that is not valid status data."""


@dataclass(frozen=True)
class MinecraftStatus:
    """Reported player counts and optional sample names."""

    online: int
    max: int
    players: tuple[str, ...] = ()

    @property
    def online_players(self) -> int:
        return self.online

    @property
    def max_players(self) -> int:
        return self.max

    @property
    def player_names(self) -> tuple[str, ...]:
        return self.players

    @property
    def sample_names(self) -> tuple[str, ...]:
        return self.players


StatusResult = MinecraftStatus


def _pack_varint(value: int) -> bytes:
    if not -(1 << 31) <= value < (1 << 31):
        raise ValueError("varint is outside the supported range")
    value &= 0xFFFFFFFF
    encoded = bytearray()
    for _ in range(5):
        byte = value & 0x7F
        value >>= 7
        if value:
            encoded.append(byte | 0x80)
        else:
            encoded.append(byte)
            return bytes(encoded)
    raise ValueError("varint is too long")


def _read_varint(data: bytes, offset: int = 0) -> tuple[int, int]:
    value = 0
    for index in range(5):
        if offset + index >= len(data):
            raise MinecraftMalformedPayloadError("truncated varint")
        byte = data[offset + index]
        value |= (byte & 0x7F) << (7 * index)
        if not byte & 0x80:
            if value & 0x80000000:
                value -= 1 << 32
            return value, offset + index + 1
    raise MinecraftMalformedPayloadError("varint is too long")


def _packet(payload: bytes) -> bytes:
    return _pack_varint(len(payload)) + payload


async def _read_packet(reader: asyncio.StreamReader, timeout: float) -> bytes:
    length_bytes = bytearray()
    for _ in range(5):
        chunk = await asyncio.wait_for(reader.readexactly(1), timeout)
        byte = chunk[0]
        length_bytes.append(byte)
        if not byte & 0x80:
            break
    else:
        raise MinecraftMalformedPayloadError("packet length varint is too long")

    length, _ = _read_varint(bytes(length_bytes))
    if length < 0 or length > 1_048_576:
        raise MinecraftMalformedPayloadError("packet length is invalid")
    return await asyncio.wait_for(reader.readexactly(length), timeout)


def _parse_status(payload: bytes) -> MinecraftStatus:
    try:
        packet_id, offset = _read_varint(payload)
        if packet_id != 0:
            raise MinecraftMalformedPayloadError("unexpected status packet id")
        json_length, offset = _read_varint(payload, offset)
        if json_length < 0 or offset + json_length != len(payload):
            raise MinecraftMalformedPayloadError("invalid status JSON length")
        decoded = json.loads(payload[offset:].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MinecraftMalformedPayloadError("server returned malformed JSON") from exc

    if not isinstance(decoded, dict):
        raise MinecraftMalformedPayloadError("status payload must be an object")
    players = decoded.get("players")
    if not isinstance(players, dict):
        raise MinecraftMalformedPayloadError("status payload lacks a players object")

    online = players.get("online")
    maximum = players.get("max")
    if (
        isinstance(online, bool)
        or not isinstance(online, int)
        or isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or online < 0
        or maximum < 0
    ):
        raise MinecraftMalformedPayloadError("player counts are missing or invalid")

    names: list[str] = []
    sample = players.get("sample")
    if sample is not None:
        if not isinstance(sample, list):
            raise MinecraftMalformedPayloadError("player sample must be an array")
        for entry in sample:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise MinecraftMalformedPayloadError("player sample entry is invalid")
            names.append(entry["name"])

    return MinecraftStatus(online=online, max=maximum, players=tuple(names))


async def query_minecraft_status(
    host: str,
    port: int = 25565,
    timeout: float = 5.0,
) -> MinecraftStatus:
    """Query a Minecraft Java Edition server using the standard status protocol."""

    if not isinstance(host, str) or not host.strip():
        raise ValueError("host must not be blank")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be an integer from 1 to 65535")
    if isinstance(timeout, bool) or timeout <= 0:
        raise ValueError("timeout must be positive")

    host = host.strip()
    host_bytes = host.encode("utf-8")
    handshake_payload = (
        _pack_varint(0)
        + _pack_varint(-1)
        + _pack_varint(len(host_bytes))
        + host_bytes
        + struct.pack(">H", port)
        + _pack_varint(1)
    )
    request_payload = _pack_varint(0)

    writer = None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout,
        )
        writer.write(_packet(handshake_payload))
        writer.write(_packet(request_payload))
        await writer.drain()

        packet = await _read_packet(reader, timeout)
        return _parse_status(packet)
    except TimeoutError as exc:
        raise MinecraftTimeoutError(f"Minecraft status query timed out after {timeout:g}s") from exc
    except (OSError, asyncio.IncompleteReadError) as exc:
        if isinstance(exc, asyncio.IncompleteReadError):
            raise MinecraftMalformedPayloadError(
                "server closed before a complete response"
            ) from exc
        raise MinecraftUnreachableError(f"cannot reach Minecraft server {host}:{port}") from exc
    finally:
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


probe_minecraft_status = query_minecraft_status
query_status = query_minecraft_status
get_minecraft_status = query_minecraft_status
