from __future__ import annotations

import asyncio
import struct
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from serverscope.minecraft.rcon import (
    MinecraftRCONAuthenticationError,
    MinecraftRCONClient,
    MinecraftRCONMalformedPacketError,
    MinecraftRCONTimeoutError,
    MinecraftRCONUnreachableError,
)


class _InMemoryLoop(asyncio.SelectorEventLoop):
    """Selector loop without an OS self-pipe, for fully mocked StreamReader tests."""

    def _make_self_pipe(self) -> None:
        self._ssock = None
        self._csock = None

    def _close_self_pipe(self) -> None:
        pass

    def run_forever(self) -> None:
        self._check_running()
        self._set_coroutine_origin_tracking(self._debug)
        old_running_loop = asyncio.events._get_running_loop()
        asyncio.events._set_running_loop(self)
        self._thread_id = threading.get_ident()
        try:
            while not self._stopping:
                now = time.monotonic()
                while self._scheduled:
                    handle = self._scheduled[0]
                    if handle.cancelled():
                        import heapq

                        heapq.heappop(self._scheduled)
                    elif handle._when > now:
                        break
                    else:
                        import heapq

                        heapq.heappop(self._scheduled)
                        handle._scheduled = False
                        self._ready.append(handle)

                if not self._ready:
                    if self._scheduled:
                        delay = max(0.0, self._scheduled[0]._when - time.monotonic())
                        if delay:
                            time.sleep(min(delay, 0.01))
                            continue
                    else:
                        time.sleep(0.001)

                ntodo = len(self._ready)
                for _ in range(ntodo):
                    handle = self._ready.popleft()
                    if not handle.cancelled():
                        handle._run()
        finally:
            self._stopping = False
            asyncio.events._set_running_loop(old_running_loop)
            self._thread_id = None


class _InMemoryLoopPolicy(asyncio.AbstractEventLoopPolicy):
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None

    def get_event_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or self._loop.is_closed():
            self._loop = self.new_event_loop()
        return self._loop

    def set_event_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def new_event_loop(self) -> asyncio.AbstractEventLoop:
        return _InMemoryLoop()

    def get_child_watcher(self):
        return None

    def set_child_watcher(self, watcher) -> None:
        return None


if sys.platform == "win32":
    asyncio.set_event_loop_policy(_InMemoryLoopPolicy())


def rcon_packet(request_id: int, packet_type: int, payload: bytes = b"") -> bytes:
    body = struct.pack("<ii", request_id, packet_type) + payload + b"\0\0"
    return struct.pack("<i", len(body)) + body


class FakeWriter:
    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False
        self.drain_count = 0

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        self.drain_count += 1

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class MinecraftRCONTests(unittest.TestCase):
    def setUp(self) -> None:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(_InMemoryLoopPolicy())

    def test_authenticate_and_execute_with_packet_framing(self) -> None:
        writer = FakeWriter()

        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(
                rcon_packet(1, 2)
                + rcon_packet(2, 0, b"say hello")
                + rcon_packet(3, 0)
            )
            reader.feed_eof()
            return reader, writer

        async def scenario() -> str:
            async with MinecraftRCONClient(
                "localhost", 25575, "top-secret", timeout=1
            ) as client:
                self.assertNotIn("top-secret", repr(client))
                return await client.execute("say hello")

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            result = asyncio.run(scenario())

        self.assertEqual(result, "say hello")
        self.assertTrue(writer.closed)
        frames = bytes(writer.data)
        auth_length = struct.unpack("<i", frames[:4])[0]
        auth_body = frames[4 : 4 + auth_length]
        auth_id, auth_type = struct.unpack("<ii", auth_body[:8])
        self.assertEqual((auth_id, auth_type), (1, 3))

    def test_authentication_failure(self) -> None:
        writer = FakeWriter()

        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(rcon_packet(-1, 2))
            reader.feed_eof()
            return reader, writer

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftRCONAuthenticationError):
                asyncio.run(
                    MinecraftRCONClient("localhost", password="wrong", timeout=1).connect()
                )
        self.assertTrue(writer.closed)

    def test_timeout_is_reported_and_connection_is_closed(self) -> None:
        async def open_connection(*args, **kwargs):
            await asyncio.sleep(0.05)
            raise AssertionError("should be cancelled")

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftRCONTimeoutError):
                asyncio.run(
                    MinecraftRCONClient("localhost", password="secret", timeout=0.01).connect()
                )

    def test_unreachable_server_is_reported(self) -> None:
        async def open_connection(*args, **kwargs):
            raise ConnectionRefusedError("closed")

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftRCONUnreachableError):
                asyncio.run(
                    MinecraftRCONClient("127.0.0.1", password="secret", timeout=1).connect()
                )

    def test_malformed_packet_length_is_rejected(self) -> None:
        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(struct.pack("<i", 9))
            reader.feed_eof()
            return reader, FakeWriter()

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftRCONMalformedPacketError):
                asyncio.run(
                    MinecraftRCONClient("localhost", password="secret", timeout=1).connect()
                )

    def test_malformed_packet_terminators_are_rejected(self) -> None:
        body = struct.pack("<ii", 1, 2) + b"bad\0"

        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(struct.pack("<i", len(body)) + body)
            reader.feed_eof()
            return reader, FakeWriter()

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftRCONMalformedPacketError):
                asyncio.run(
                    MinecraftRCONClient("localhost", password="secret", timeout=1).connect()
                )

    def test_response_from_persistent_connection_does_not_require_eof(self) -> None:
        writer = FakeWriter()

        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(
                rcon_packet(1, 2)
                + rcon_packet(2, 0, b"persistent response")
                + rcon_packet(3, 0)
            )
            return reader, writer

        async def scenario() -> str:
            client = MinecraftRCONClient(
                "localhost", password="secret", timeout=1
            )
            await client.connect()
            try:
                return await client.execute("list")
            finally:
                await client.close()

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            result = asyncio.run(scenario())

        self.assertEqual(result, "persistent response")
        self.assertTrue(writer.closed)

    def test_split_response_collects_all_packets_until_sentinel(self) -> None:
        writer = FakeWriter()

        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(
                rcon_packet(1, 2)
                + rcon_packet(2, 0, b"first ")
                + rcon_packet(2, 0, b"second ")
                + rcon_packet(2, 0, b"packet")
                + rcon_packet(3, 0)
            )
            return reader, writer

        async def scenario() -> str:
            client = MinecraftRCONClient(
                "localhost", password="secret", timeout=1
            )
            await client.connect()
            try:
                return await client.execute("list")
            finally:
                await client.close()

        with patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection):
            result = asyncio.run(scenario())

        self.assertEqual(result, "first second packet")
        frames = bytes(writer.data)
        sentinel_marker = rcon_packet(3, 0)
        self.assertIn(sentinel_marker, frames)

    def test_connection_reset_during_command_is_reported_and_closed(self) -> None:
        writer = FakeWriter()
        read_count = 0

        async def open_connection(*args, **kwargs):
            return asyncio.StreamReader(), writer

        async def read_packet(reader, timeout):
            nonlocal read_count
            read_count += 1
            if read_count == 1:
                return SimpleNamespace(request_id=1, packet_type=2, payload=b"")
            raise ConnectionResetError("connection reset")

        async def scenario() -> None:
            client = MinecraftRCONClient("localhost", password="secret", timeout=1)
            await client.connect()
            await client.execute("list")

        with (
            patch("serverscope.minecraft.rcon.asyncio.open_connection", open_connection),
            patch("serverscope.minecraft.rcon._read_packet", side_effect=read_packet),
        ):
            with self.assertRaises(MinecraftRCONUnreachableError):
                asyncio.run(scenario())

        self.assertTrue(writer.closed)


if __name__ == "__main__":
    unittest.main()
