from __future__ import annotations

import asyncio
import unittest
from dataclasses import dataclass

from serverscope.collectors.process import ProcessCollector
from serverscope.collectors.services import ServiceCollector
from serverscope.commands.process import terminate_process
from serverscope.commands.services import start_service, stop_service


@dataclass
class Result:
    stdout: str
    stderr: str = ""
    exit_status: int = 0


class FakeExecutor:
    def __init__(self, results: dict[str, Result]) -> None:
        self.results = results
        self.commands: list[str] = []

    async def run(self, command: str, timeout: float | None = None) -> Result:
        self.commands.append(command)
        return self.results[command]


class ProcessServiceTests(unittest.TestCase):
    def test_process_collection_is_sorted_and_bounded(self) -> None:
        command = "ps -eo pid=,comm=,user=,stat=,%cpu=,%mem=,rss=,etimes=,args="
        executor = FakeExecutor(
            {
                command: Result(
                    " 12 nginx nginx S 1.5 2.0 4096 3661 /usr/sbin/nginx -g daemon off;\n"
                    "  3 python root R 9.2 4.0 8192 65 python worker.py\n"
                )
            }
        )
        snapshot = asyncio.run(ProcessCollector(executor).collect(limit=1))

        self.assertIsNone(snapshot.error)
        self.assertEqual(len(snapshot.processes), 1)
        self.assertEqual(snapshot.processes[0].pid, 3)
        self.assertEqual(snapshot.processes[0].command, "python worker.py")
        self.assertEqual(snapshot.processes[0].rss_kb, 8192)
        self.assertEqual(snapshot.processes[0].elapsed_seconds, 65)

    def test_service_collection_parses_running_and_failed_only(self) -> None:
        command = "systemctl list-units --type=service --all --no-pager --no-legend"
        executor = FakeExecutor(
            {
                command: Result(
                    "ssh.service loaded active running Secure Shell\n"
                    "db.service loaded failed failed Database\n"
                    "cron.service loaded active exited Periodic jobs\n"
                )
            }
        )
        snapshot = asyncio.run(ServiceCollector(executor).collect())

        self.assertTrue(snapshot.supported)
        self.assertEqual([item.name for item in snapshot.services], ["db.service", "ssh.service"])
        self.assertEqual(snapshot.services[1].state, "running")

    def test_service_unavailable_is_explicit(self) -> None:
        command = "systemctl list-units --type=service --all --no-pager --no-legend"
        executor = FakeExecutor({command: Result("", "System has not been booted with systemd", 1)})
        snapshot = asyncio.run(ServiceCollector(executor).collect())

        self.assertFalse(snapshot.supported)
        self.assertIn("systemd", snapshot.error or "")

    def test_process_requires_confirmation_and_rejects_invalid_pid(self) -> None:
        executor = FakeExecutor({"kill -TERM 42": Result("")})

        canceled = asyncio.run(terminate_process(executor, 42, lambda prompt: False))
        self.assertFalse(canceled.confirmed)
        self.assertEqual(executor.commands, [])

        confirmed = asyncio.run(terminate_process(executor, 42, lambda prompt: True))
        self.assertTrue(confirmed.success)
        self.assertEqual(executor.commands, ["kill -TERM 42"])

        with self.assertRaises(ValueError):
            asyncio.run(terminate_process(executor, 0, lambda prompt: True))

    def test_service_control_uses_confirmation_and_validates_names(self) -> None:
        executor = FakeExecutor(
            {
                "systemctl start nginx.service": Result(""),
                "systemctl stop nginx.service": Result(""),
            }
        )
        started = asyncio.run(start_service(executor, "nginx.service", lambda prompt: True))
        stopped = asyncio.run(stop_service(executor, "nginx.service", lambda prompt: False))

        self.assertTrue(started.success)
        self.assertFalse(stopped.confirmed)
        self.assertEqual(executor.commands, ["systemctl start nginx.service"])

        with self.assertRaises(ValueError):
            asyncio.run(start_service(executor, "nginx; rm -rf /", lambda prompt: True))


if __name__ == "__main__":
    unittest.main()
