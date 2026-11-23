from __future__ import annotations

import os
import stat
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from serverscope.collectors.cpu import CPUInfo
from serverscope.collectors.disk import DiskInfo, DiskSnapshot
from serverscope.collectors.memory import MemoryInfo
from serverscope.collectors.network import NetworkInterface, NetworkSnapshot
from serverscope.collectors.services import ServiceInfo, ServiceSnapshot
from serverscope.collectors.system import SystemSnapshot
from serverscope.collectors.system_info import SystemInfo
from serverscope.monitoring.alerts import AlertEngine, AlertRule, Severity
from serverscope.monitoring.diagnosis import DiagnosisEngine
from serverscope.monitoring.history import MetricHistory


class MonitoringTests(unittest.TestCase):
    def test_metric_history_is_bounded_and_computes_counter_rate(self) -> None:
        history = MetricHistory(samples_per_metric=2, max_metrics=1)
        start = datetime(2026, 1, 1, tzinfo=UTC)
        history.record("rx_bytes", 100, start)
        self.assertIsNone(history.rate("rx_bytes"))
        history.record("rx_bytes", 250, start + timedelta(seconds=3))
        self.assertEqual(history.rate("rx_bytes"), 50)
        history.record("rx_bytes", 20, start + timedelta(seconds=4))
        self.assertIsNone(history.rate("rx_bytes"))
        history.record("tx_bytes", 4, start)
        self.assertEqual(history.samples("rx_bytes"), ())
        self.assertEqual(len(history.samples("tx_bytes")), 1)

    def test_metric_history_persists_bounded_samples_with_private_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history" / "server.jsonl"
            timestamp = datetime(2026, 1, 1, tzinfo=UTC)
            history = MetricHistory(samples_per_metric=2, max_metrics=2, path=path)
            history.record("cpu", 10, timestamp)
            history.record("cpu", 20, timestamp + timedelta(seconds=1))
            history.record("cpu", 30, timestamp + timedelta(seconds=2))
            history.record("memory", 40, timestamp)
            history.record("memory", 50, timestamp + timedelta(seconds=1))

            restored = MetricHistory(samples_per_metric=2, max_metrics=2, path=path)
            self.assertEqual([item.value for item in restored.samples("cpu")], [20, 30])
            self.assertEqual([item.value for item in restored.samples("memory")], [40, 50])
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_alert_requires_sustained_samples_and_deduplicates_transitions(self) -> None:
        engine = AlertEngine([AlertRule("hot-cpu", "cpu", 80, consecutive_samples=3)])
        self.assertEqual(engine.evaluate({"cpu": 95})[0].current, Severity.NORMAL)
        self.assertEqual(engine.evaluate({"cpu": 96}), ())
        triggered = engine.evaluate({"cpu": 97})
        self.assertEqual(len(triggered), 1)
        self.assertEqual(triggered[0].current, Severity.CRITICAL)
        self.assertEqual(engine.evaluate({"cpu": 98}), ())
        cleared = engine.evaluate({"cpu": 50})
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0].current, Severity.NORMAL)

    def test_missing_alert_telemetry_becomes_unknown(self) -> None:
        engine = AlertEngine([AlertRule("disk-full", "disk", 90)])
        engine.evaluate({"disk": 95})
        transition = engine.evaluate({})[0]
        self.assertEqual(transition.current, Severity.UNKNOWN)
        self.assertIsNone(transition.value)

    def test_correlated_diagnosis_and_absent_telemetry(self) -> None:
        snapshot = SystemSnapshot(
            system=SystemInfo(),
            cpu=CPUInfo(logical_cpus=8),
            memory=MemoryInfo(total_bytes=1000, available_bytes=100),
            disk=DiskSnapshot(filesystems=(DiskInfo("/dev/root", "ext4", 1000, 950, 50, 95, "/"),)),
            network=NetworkSnapshot(interfaces=(NetworkInterface(name="eth0", state="UP"),)),
        )

        findings = {finding.rule_name: finding for finding in DiagnosisEngine().diagnose(snapshot)}
        correlated = findings["memory-and-disk-pressure"]
        self.assertEqual(correlated.severity, Severity.CRITICAL)
        self.assertTrue(any("10.0%" in item for item in correlated.evidence))
        self.assertTrue(any("95.0%" in item for item in correlated.evidence))
        self.assertEqual(findings["network-interface-down"].severity, Severity.NORMAL)
        self.assertEqual(findings["cpu-utilization"].severity, Severity.UNKNOWN)

    def test_missing_snapshot_values_are_unknown_not_assumed_normal(self) -> None:
        snapshot = SystemSnapshot(
            system=SystemInfo(),
            cpu=CPUInfo(),
            memory=MemoryInfo(),
            disk=DiskSnapshot(),
            network=NetworkSnapshot(),
        )
        findings = DiagnosisEngine().diagnose(snapshot)
        self.assertTrue(findings)
        self.assertTrue(all(finding.severity is Severity.UNKNOWN for finding in findings))
        self.assertTrue(all(finding.evidence for finding in findings))

    def test_failed_service_is_detected_and_unsupported_systemd_is_unknown(self) -> None:
        snapshot = SystemSnapshot(
            system=SystemInfo(),
            cpu=CPUInfo(),
            memory=MemoryInfo(),
            disk=DiskSnapshot(),
            network=NetworkSnapshot(),
        )
        failed = ServiceSnapshot(
            services=(ServiceInfo("api.service", "loaded", "failed", "failed", "API"),)
        )
        findings = {
            item.rule_name: item
            for item in DiagnosisEngine().diagnose(snapshot, services=failed)
        }
        self.assertEqual(findings["failed-services"].severity, Severity.WARNING)

        unsupported = ServiceSnapshot(supported=False, error="systemd unavailable")
        findings = {
            item.rule_name: item
            for item in DiagnosisEngine().diagnose(snapshot, services=unsupported)
        }
        self.assertEqual(findings["failed-services"].severity, Severity.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
