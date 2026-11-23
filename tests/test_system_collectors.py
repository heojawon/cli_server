from __future__ import annotations

import asyncio
import time
import unittest
from dataclasses import dataclass

from serverscope.collectors import SystemCollector
from serverscope.collectors.cpu import CPUCollector
from serverscope.collectors.disk import DiskCollector
from serverscope.collectors.memory import MemoryCollector
from serverscope.collectors.network import (
    NetworkCollector,
    NetworkDiagnosticCollector,
    PortCollector,
)
from serverscope.collectors.system_info import SystemInfoCollector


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


def fixtures() -> dict[str, Result]:
    return {
        "cat /etc/os-release": Result(
            'NAME="Example Linux"\nVERSION_ID="42"\nID=example\nPRETTY_NAME="Example Linux 42"\n'
        ),
        "uname -srm": Result("Linux 6.8.1 x86_64\n"),
        "hostname; cat /proc/uptime; cat /proc/loadavg": Result(
            "node-a\n12345.67 20000.00\n0.50 0.40 0.30 1/100 42\n"
        ),
        "lscpu": Result(
            "Architecture:                         x86_64\n"
            "CPU(s):                               8\n"
            "Vendor ID:                            GenuineIntel\n"
            "Model name:                           Example CPU\n"
            "Socket(s):                            1\n"
            "Core(s) per socket:                   4\n"
            "Thread(s) per core:                   2\n"
            "CPU MHz:                              2400.5\n"
        ),
        "cat /proc/stat": Result("cpu 100 0 50 850 0 0 0 0 0 0\n"),
        "cat /proc/meminfo": Result(
            "MemTotal:       16384 kB\nMemFree:         4096 kB\n"
            "MemAvailable:   8192 kB\nBuffers:          512 kB\n"
            "Cached:         1024 kB\nSwapTotal:       2048 kB\nSwapFree:        1024 kB\n"
        ),
        "df -P -T -B1": Result(
            "Filesystem     Type    1B-blocks       Used Available Use% Mounted on\n"
            "/dev/sda1      ext4    1000000000 400000000 600000000  40% /\n"
            "/dev/sdb1      xfs     2000000000 500000000 1500000000 25% /data\\040set\n"
        ),
        "cat /proc/diskstats": Result(
            "8 0 sda 1 0 100 0 2 0 200 0 0 0 0\n8 1 sda1 1 0 50 0 1 0 50 0 0 0 0\n"
        ),
        "ip -j -s address": Result(
            '[{"ifname":"eth0","operstate":"UP","address":"00:11:22:33:44:55","mtu":1500,'
            '"addr_info":[{"local":"192.0.2.3","prefixlen":24}],'
            '"stats64":{"rx":{"bytes":100,"packets":2},"tx":{"bytes":200,"packets":3}}}]'
        ),
    }


class SystemCollectorTests(unittest.TestCase):
    def test_system_collectors_parse_linux_fixtures(self) -> None:
        fixture_data = fixtures()
        executor = FakeExecutor(fixture_data)
        snapshot = asyncio.run(SystemCollector(executor).collect())

        self.assertEqual(snapshot.system.pretty_name, "Example Linux 42")
        self.assertEqual(snapshot.system.kernel_release, "6.8.1")
        self.assertEqual(snapshot.system.hostname, "node-a")
        self.assertEqual(snapshot.system.load_average, (0.5, 0.4, 0.3))
        self.assertEqual(snapshot.cpu.logical_cpus, 8)
        self.assertEqual(snapshot.cpu.mhz, 2400.5)
        self.assertEqual(snapshot.memory.total_bytes, 16 * 1024 * 1024)
        self.assertEqual(snapshot.memory.available_bytes, 8 * 1024 * 1024)
        self.assertEqual(snapshot.disk.filesystems[0].use_percent, 40)
        self.assertEqual(snapshot.disk.filesystems[1].mountpoint, "/data set")
        self.assertEqual(snapshot.network.interfaces[0].addresses, ("192.0.2.3/24",))
        self.assertEqual(snapshot.network.interfaces[0].tx_bytes, 200)
        self.assertEqual(set(executor.commands), set(fixture_data))

    def test_section_failure_does_not_prevent_other_sections(self) -> None:
        fixture_data = fixtures()
        fixture_data["lscpu"] = Result("", "lscpu unavailable", 127)
        snapshot = asyncio.run(SystemCollector(FakeExecutor(fixture_data)).collect())

        self.assertIn("lscpu unavailable", snapshot.cpu.error or "")
        self.assertIsNone(snapshot.system.error)
        self.assertIsNone(snapshot.memory.error)
        self.assertIsNone(snapshot.disk.error)
        self.assertIsNone(snapshot.network.error)

    def test_subcollectors_are_independently_callable(self) -> None:
        fixture_data = fixtures()
        self.assertEqual(
            asyncio.run(SystemInfoCollector(FakeExecutor(fixture_data)).collect()).id, "example"
        )
        self.assertEqual(
            asyncio.run(CPUCollector(FakeExecutor(fixture_data)).collect()).cores_per_socket, 4
        )
        self.assertEqual(
            asyncio.run(MemoryCollector(FakeExecutor(fixture_data)).collect()).swap_free_bytes,
            1024 * 1024,
        )
        self.assertEqual(
            len(asyncio.run(DiskCollector(FakeExecutor(fixture_data)).collect()).filesystems), 2
        )
        self.assertEqual(
            asyncio.run(NetworkCollector(FakeExecutor(fixture_data)).collect()).interfaces[0].name,
            "eth0",
        )

    def test_cpu_usage_is_derived_from_counter_deltas(self) -> None:
        class SequenceExecutor:
            def __init__(self) -> None:
                self.stat_samples = iter(
                    (
                        "cpu 100 0 0 900 0 0 0 0 0 0\n",
                        "cpu 250 0 50 1700 0 0 0 0 0 0\n",
                    )
                )

            async def run(self, command: str, timeout: float | None = None) -> Result:
                if command == "lscpu":
                    return fixtures()["lscpu"]
                if command == "cat /proc/stat":
                    return Result(next(self.stat_samples))
                raise AssertionError(f"Unexpected command: {command}")

        collector = CPUCollector(SequenceExecutor())
        self.assertIsNone(asyncio.run(collector.collect()).usage_percent)
        sample = asyncio.run(collector.collect())
        self.assertEqual(sample.usage_percent, 20.0)

    def test_disk_io_rate_uses_whole_disk_counters(self) -> None:
        class SequenceExecutor:
            def __init__(self) -> None:
                self.disk_samples = iter(
                    (
                        "8 0 sda 1 0 100 0 2 0 200 0 0 0 0\n",
                        "8 0 sda 1 0 200 0 2 0 300 0 0 0 0\n",
                    )
                )

            async def run(self, command: str, timeout: float | None = None) -> Result:
                if command == "df -P -T -B1":
                    return fixtures()["df -P -T -B1"]
                if command == "cat /proc/diskstats":
                    return Result(next(self.disk_samples))
                raise AssertionError(f"Unexpected command: {command}")

        collector = DiskCollector(SequenceExecutor())
        self.assertIsNone(asyncio.run(collector.collect()).read_bytes_per_second)
        time.sleep(0.02)
        sample = asyncio.run(collector.collect())
        self.assertIsNotNone(sample.read_bytes_per_second)
        self.assertGreater(sample.read_bytes_per_second or 0, 0)

    def test_network_rates_are_derived_from_counter_deltas(self) -> None:
        interface = (
            '{"ifname":"eth0","operstate":"UP","stats64":'
            '{"rx":{"bytes":VALUE},"tx":{"bytes":VALUE}}}'
        )

        class SequenceExecutor:
            def __init__(self) -> None:
                self.samples = iter(
                    (interface.replace("VALUE", "100"), interface.replace("VALUE", "200"))
                )

            async def run(self, command: str, timeout: float | None = None) -> Result:
                if command != "ip -j -s address":
                    raise AssertionError(f"Unexpected command: {command}")
                return Result(f"[{next(self.samples)}]")

        collector = NetworkCollector(SequenceExecutor())
        self.assertIsNone(asyncio.run(collector.collect()).interfaces[0].rx_bytes_per_second)
        time.sleep(0.02)
        sample = asyncio.run(collector.collect())
        self.assertIsNotNone(sample.interfaces[0].rx_bytes_per_second)
        self.assertGreater(sample.interfaces[0].rx_bytes_per_second or 0, 0)

    def test_network_ports_and_diagnostics_parse_readonly_commands(self) -> None:
        executor = FakeExecutor(
            {
                "ss -tulpen": Result(
                    "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
                    "tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(('sshd',pid=10,fd=3))\n"
                ),
                "ip route": Result("default via 192.0.2.1 dev eth0\n"),
                "cat /etc/resolv.conf": Result("nameserver 192.0.2.53\n"),
            }
        )
        ports = asyncio.run(PortCollector(executor).collect())
        diagnostics = asyncio.run(NetworkDiagnosticCollector(executor).collect())
        self.assertEqual(len(ports.ports), 1)
        self.assertEqual(ports.ports[0].local_address, "0.0.0.0:22")
        self.assertEqual(diagnostics.dns_servers, ("192.0.2.53",))
        self.assertEqual(diagnostics.routes, ("default via 192.0.2.1 dev eth0",))


if __name__ == "__main__":
    unittest.main()
