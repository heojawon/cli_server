from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from unittest.mock import patch

from serverscope.minecraft.status import (
    MinecraftMalformedPayloadError,
    MinecraftTimeoutError,
    MinecraftUnreachableError,
    query_minecraft_status,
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
        self._thread_id = __import__("threading").get_ident()
        try:
            while not self._stopping:
                now = time.monotonic()
                while self._scheduled:
                    handle = self._scheduled[0]
                    if handle.cancelled():
                        __import__("heapq").heappop(self._scheduled)
                    elif handle._when > now:
                        break
                    else:
                        __import__("heapq").heappop(self._scheduled)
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


def varint(value: int) -> bytes:
    value &= 0xFFFFFFFF
    out = bytearray()
    for _ in range(5):
        byte = value & 0x7F
        value >>= 7
        out.append(byte | 0x80 if value else byte)
        if not value:
            break
    return bytes(out)


def status_packet(payload: dict) -> bytes:
    body = varint(0) + varint(len(json_bytes := json.dumps(payload).encode()))
    body += json_bytes
    return varint(len(body)) + body


class FakeWriter:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


class MinecraftStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(_InMemoryLoopPolicy())

    def test_successful_status_response_reports_counts_and_names(self) -> None:
        payload = {
            "players": {
                "online": 2,
                "max": 20,
                "sample": [{"name": "Alex"}, {"name": "Steve"}],
            }
        }
        writer = FakeWriter()

        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(status_packet(payload))
            reader.feed_eof()
            return reader, writer

        with patch("serverscope.minecraft.status.asyncio.open_connection", open_connection):
            status = asyncio.run(query_minecraft_status("play.example", 25565, timeout=1))

        self.assertEqual(status.online, 2)
        self.assertEqual(status.max, 20)
        self.assertEqual(status.players, ("Alex", "Steve"))

    def test_timeout_is_reported(self) -> None:
        async def open_connection(*args, **kwargs):
            await asyncio.sleep(0.05)
            raise AssertionError("should be cancelled")

        with patch("serverscope.minecraft.status.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftTimeoutError):
                asyncio.run(query_minecraft_status("example", timeout=0.01))

    def test_unreachable_server_is_reported(self) -> None:
        async def open_connection(*args, **kwargs):
            raise ConnectionRefusedError("closed")

        with patch("serverscope.minecraft.status.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftUnreachableError):
                asyncio.run(query_minecraft_status("127.0.0.1", 25565))

    def test_malformed_payloads_are_rejected(self) -> None:
        async def open_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(b"\x00")
            reader.feed_eof()
            return reader, FakeWriter()

        with patch("serverscope.minecraft.status.asyncio.open_connection", open_connection):
            with self.assertRaises(MinecraftMalformedPayloadError):
                asyncio.run(query_minecraft_status("example"))

        async def malformed_json_connection(*args, **kwargs):
            reader = asyncio.StreamReader()
            body = varint(0) + varint(3) + b"xxx"
            reader.feed_data(varint(len(body)) + body)
            reader.feed_eof()
            return reader, FakeWriter()

        with patch(
            "serverscope.minecraft.status.asyncio.open_connection",
            malformed_json_connection,
        ):
            with self.assertRaises(MinecraftMalformedPayloadError):
                asyncio.run(query_minecraft_status("example"))


if __name__ == "__main__":
    unittest.main()
