from __future__ import annotations

import asyncio
import json
import unittest
from dataclasses import dataclass

from serverscope.collectors.docker import (
    DockerImageCollector,
    DockerInventoryCollector,
    DockerLogCollector,
    DockerNetworkCollector,
    DockerStatsCollector,
    DockerVolumeCollector,
)
from serverscope.collectors.hardware import (
    HardwareCollector,
    HardwareInventoryCollector,
    SensorCollector,
)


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


class ExtendedCollectorTests(unittest.TestCase):
    def test_docker_collectors_parse_json_format_fixtures(self) -> None:
        fixtures = {
            "docker ps -a --no-trunc --format '{{json .}}'": Result(
                json.dumps({"ID": "a" * 64, "Names": "web", "Image": "nginx:latest"})
            ),
            "docker stats --no-stream --format '{{json .}}'": Result(
                json.dumps({"ID": "a" * 12, "Name": "web", "CPUPerc": "1.25%"})
            ),
            "docker image ls --no-trunc --format '{{json .}}'": Result(
                json.dumps({"ID": "sha256:abc", "Repository": "nginx", "Tag": "latest"})
            ),
            "docker volume ls --format '{{json .}}'": Result(
                json.dumps({"Name": "data", "Driver": "local", "Mountpoint": "/data"})
            ),
            "docker network ls --no-trunc --format '{{json .}}'": Result(
                json.dumps({"ID": "netid", "Name": "bridge", "Driver": "bridge"})
            ),
        }
        executor = FakeExecutor(fixtures)
        self.assertEqual(
            asyncio.run(DockerInventoryCollector(executor).collect()).items[0].names, "web"
        )
        self.assertEqual(
            asyncio.run(DockerStatsCollector(executor).collect()).items[0].cpu_percent, "1.25%"
        )
        self.assertEqual(
            asyncio.run(DockerImageCollector(executor).collect()).items[0].repository, "nginx"
        )
        self.assertEqual(
            asyncio.run(DockerVolumeCollector(executor).collect()).items[0].mountpoint, "/data"
        )
        self.assertEqual(
            asyncio.run(DockerNetworkCollector(executor).collect()).items[0].driver, "bridge"
        )
        self.assertTrue(all(command.startswith("docker ") for command in executor.commands))

    def test_docker_absence_and_permission_are_explicit(self) -> None:
        missing = FakeExecutor(
            {"docker ps -a --no-trunc --format '{{json .}}'": Result("", "docker: not found", 127)}
        )
        result = asyncio.run(DockerInventoryCollector(missing).collect())
        self.assertEqual(result.status, "command_not_installed")
        denied = FakeExecutor(
            {
                "docker volume ls --format '{{json .}}'": Result(
                    "", "permission denied while connecting", 1
                )
            }
        )
        self.assertEqual(
            asyncio.run(DockerVolumeCollector(denied).collect()).status, "permission_denied"
        )
        daemon_down = FakeExecutor(
            {
                "docker ps -a --no-trunc --format '{{json .}}'": Result(
                    "", "Cannot connect to the Docker daemon", 1
                )
            }
        )
        self.assertEqual(
            asyncio.run(DockerInventoryCollector(daemon_down).collect()).status, "unavailable"
        )

    def test_logs_validate_ids_and_tail_before_running_command(self) -> None:
        executor = FakeExecutor(
            {"docker logs --tail 20 " + "b" * 12: Result("line one\nline two\n")}
        )
        collector = DockerLogCollector(executor)
        invalid = asyncio.run(collector.collect("abc; whoami"))
        self.assertEqual(invalid.status, "error")
        self.assertEqual(executor.commands, [])
        logs = asyncio.run(collector.collect("b" * 12, tail=20))
        self.assertEqual(logs.lines, ("line one", "line two"))
        self.assertEqual(len(executor.commands), 1)

    def test_hardware_fixture_reports_real_values_and_missing_tools(self) -> None:
        executor = FakeExecutor(
            {
                "sensors": Result(
                    "coretemp-isa-0000\n"
                    "Package id 0:  +42.5°C  (high = +80.0°C, crit = +100.0°C)\n"
                    "fan1: 1200 RPM\n"
                ),
                "lspci": Result("00:00.0 Host bridge: Example Vendor Device\n"),
                "lsusb": Result("Bus 001 Device 002: ID 1234:5678 Example USB device\n"),
            }
        )
        snapshot = asyncio.run(HardwareCollector(executor).collect())
        self.assertEqual(snapshot.sensors.readings[0].value, 42.5)
        self.assertEqual(snapshot.sensors.readings[0].unit, "C")
        self.assertEqual(len(snapshot.sensors.readings), 1)
        self.assertIn("Host bridge", snapshot.pci.devices[0].description)
        self.assertIn("Example USB", snapshot.usb.devices[0].description)

        unavailable = FakeExecutor({"sensors": Result("", "sensors: command not found", 127)})
        self.assertEqual(
            asyncio.run(SensorCollector(unavailable).collect()).status, "command_not_installed"
        )
        no_sensor_hardware = FakeExecutor({"sensors": Result("No sensors found!\n")})
        unsupported = asyncio.run(SensorCollector(no_sensor_hardware).collect())
        self.assertEqual(unsupported.status, "unsupported")
        self.assertFalse(unsupported.readings)
        denied = FakeExecutor({"lsusb": Result("", "Permission denied", 1)})
        self.assertEqual(
            asyncio.run(HardwareInventoryCollector(denied).collect_usb()).status,
            "permission_denied",
        )

    def test_sensor_without_reported_temperature_does_not_invent_one(self) -> None:
        executor = FakeExecutor({"sensors": Result("Adapter: ISA adapter\nfan1: 900 RPM\n")})
        snapshot = asyncio.run(SensorCollector(executor).collect())
        self.assertEqual(snapshot.readings, ())
        self.assertEqual(snapshot.status, "ok")


if __name__ == "__main__":
    unittest.main()
