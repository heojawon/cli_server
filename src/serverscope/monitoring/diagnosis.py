"""Rule-based diagnosis over existing collector snapshots."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from serverscope.collectors.system import SystemSnapshot

from .alerts import Severity


@dataclass(frozen=True)
class DiagnosisRule:
    name: str
    required_metrics: tuple[str, ...]
    matches: Callable[[Mapping[str, float]], bool]
    evidence: Callable[[Mapping[str, float]], tuple[str, ...]]
    recommendation: str
    severity: Severity = Severity.WARNING

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.required_metrics:
            raise ValueError("diagnosis rule needs a name and required metrics")
        if self.severity not in (Severity.WARNING, Severity.CRITICAL):
            raise ValueError("diagnosis severity must be WARNING or CRITICAL")


@dataclass(frozen=True)
class DiagnosisFinding:
    rule_name: str
    severity: Severity
    evidence: tuple[str, ...]
    recommendation: str


def _correlated_pressure(metrics: Mapping[str, float]) -> bool:
    return metrics["memory.available_percent"] <= 15 and metrics["disk.max_use_percent"] >= 90


def _pressure_evidence(metrics: Mapping[str, float]) -> tuple[str, ...]:
    return (
        f"Memory available is {metrics['memory.available_percent']:.1f}%.",
        f"Highest filesystem usage is {metrics['disk.max_use_percent']:.1f}%.",
    )


def _has_down_interface(metrics: Mapping[str, float]) -> bool:
    return metrics["network.down_interfaces"] > 0


def _network_evidence(metrics: Mapping[str, float]) -> tuple[str, ...]:
    return (f"{int(metrics['network.down_interfaces'])} interface(s) report DOWN.",)


def _process_hotspot(metrics: Mapping[str, float]) -> bool:
    return metrics["cpu.utilization_percent"] >= 80 and metrics["process.top_cpu_percent"] >= 30


def _process_evidence(metrics: Mapping[str, float]) -> tuple[str, ...]:
    return (
        f"CPU utilization is {metrics['cpu.utilization_percent']:.1f}%.",
        f"PID {int(metrics['process.top_cpu_pid'])} uses "
        f"{metrics['process.top_cpu_percent']:.1f}% CPU.",
    )


def _memory_swap_pressure(metrics: Mapping[str, float]) -> bool:
    return metrics["memory.available_percent"] <= 10 and metrics["memory.swap_used_percent"] >= 50


def _memory_swap_evidence(metrics: Mapping[str, float]) -> tuple[str, ...]:
    return (
        f"Memory available is {metrics['memory.available_percent']:.1f}%.",
        f"Swap usage is {metrics['memory.swap_used_percent']:.1f}%.",
    )


def _io_pressure(metrics: Mapping[str, float]) -> bool:
    return metrics["cpu.iowait_percent"] >= 20 and metrics["disk.io_in_progress"] > 0


def _io_evidence(metrics: Mapping[str, float]) -> tuple[str, ...]:
    return (
        f"CPU I/O wait is {metrics['cpu.iowait_percent']:.1f}%.",
        f"{int(metrics['disk.io_in_progress'])} disk I/O request(s) are in progress.",
    )


def _failed_service(metrics: Mapping[str, float]) -> bool:
    return metrics["service.failed_count"] > 0


def _service_evidence(metrics: Mapping[str, float]) -> tuple[str, ...]:
    return (f"{int(metrics['service.failed_count'])} service(s) are failed.",)


DEFAULT_DIAGNOSIS_RULES = (
    DiagnosisRule(
        name="memory-and-disk-pressure",
        required_metrics=("memory.available_percent", "disk.max_use_percent"),
        matches=_correlated_pressure,
        evidence=_pressure_evidence,
        recommendation=(
            "Identify memory-consuming processes, restore memory headroom, and investigate "
            "large or rapidly growing filesystems."
        ),
        severity=Severity.CRITICAL,
    ),
    DiagnosisRule(
        name="network-interface-down",
        required_metrics=("network.down_interfaces",),
        matches=_has_down_interface,
        evidence=_network_evidence,
        recommendation="Check interface link state, cabling, and network configuration.",
        severity=Severity.WARNING,
    ),
    DiagnosisRule(
        name="cpu-utilization",
        required_metrics=("cpu.utilization_percent",),
        matches=lambda metrics: metrics["cpu.utilization_percent"] >= 90,
        evidence=lambda metrics: (
            f"CPU utilization is {metrics['cpu.utilization_percent']:.1f}%.",
        ),
        recommendation="Inspect CPU-intensive processes and compare utilization over time.",
        severity=Severity.WARNING,
    ),
    DiagnosisRule(
        name="cpu-process-hotspot",
        required_metrics=(
            "cpu.utilization_percent",
            "process.top_cpu_percent",
            "process.top_cpu_pid",
        ),
        matches=_process_hotspot,
        evidence=_process_evidence,
        recommendation="Inspect the reported process, its recent CPU trend, and workload changes.",
        severity=Severity.WARNING,
    ),
    DiagnosisRule(
        name="memory-and-swap-pressure",
        required_metrics=("memory.available_percent", "memory.swap_used_percent"),
        matches=_memory_swap_pressure,
        evidence=_memory_swap_evidence,
        recommendation=(
            "Inspect top memory processes and reduce memory pressure before swap exhaustion."
        ),
        severity=Severity.CRITICAL,
    ),
    DiagnosisRule(
        name="disk-io-pressure",
        required_metrics=("cpu.iowait_percent", "disk.io_in_progress"),
        matches=_io_pressure,
        evidence=_io_evidence,
        recommendation="Compare per-device I/O rates and inspect storage latency and queue depth.",
        severity=Severity.WARNING,
    ),
    DiagnosisRule(
        name="cpu-temperature",
        required_metrics=("cpu.temperature_celsius",),
        matches=lambda metrics: metrics["cpu.temperature_celsius"] >= 90,
        evidence=lambda metrics: (
            f"CPU sensor temperature is {metrics['cpu.temperature_celsius']:.1f}°C.",
        ),
        recommendation="Check cooling, airflow, fan operation, and sustained workload.",
        severity=Severity.CRITICAL,
    ),
    DiagnosisRule(
        name="failed-services",
        required_metrics=("service.failed_count",),
        matches=_failed_service,
        evidence=_service_evidence,
        recommendation="Inspect failed systemd units and their journal entries.",
        severity=Severity.WARNING,
    ),
)


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def metrics_from_snapshot(
    snapshot: SystemSnapshot,
    processes: object | None = None,
    temperature_celsius: float | None = None,
    services: object | None = None,
) -> dict[str, float | None]:
    """Extract only values actually supplied by collectors; absent values remain unknown."""
    memory = getattr(snapshot, "memory", None)
    memory_total = _finite_number(getattr(memory, "total_bytes", None))
    memory_available = _finite_number(getattr(memory, "available_bytes", None))
    memory_percent = None
    if (
        not getattr(memory, "error", None)
        and memory_total is not None
        and memory_total > 0
        and memory_available is not None
        and 0 <= memory_available <= memory_total
    ):
        memory_percent = memory_available / memory_total * 100
    swap_total = _finite_number(getattr(memory, "swap_total_bytes", None))
    swap_free = _finite_number(getattr(memory, "swap_free_bytes", None))
    swap_used_percent = None
    if not getattr(memory, "error", None) and swap_total is not None and swap_free is not None:
        swap_used_percent = (
            max(0.0, min(100.0, (swap_total - swap_free) / swap_total * 100))
            if swap_total > 0
            else 0.0
        )

    disk = getattr(snapshot, "disk", None)
    filesystems = getattr(disk, "filesystems", None)
    disk_percent: float | None = None
    if not getattr(disk, "error", None) and filesystems:
        percentages = [
            number
            for item in filesystems
            if (number := _finite_number(getattr(item, "use_percent", None))) is not None
            and 0 <= number <= 100
        ]
        if percentages:
            disk_percent = max(percentages)

    network = getattr(snapshot, "network", None)
    interfaces = getattr(network, "interfaces", None)
    down_interfaces: float | None = None
    if not getattr(network, "error", None) and interfaces:
        states = [getattr(interface, "state", None) for interface in interfaces]
        if all(
            isinstance(state, str) and state.strip().upper() in {"UP", "DOWN"} for state in states
        ):
            down_interfaces = float(sum(state.strip().upper() == "DOWN" for state in states))

    cpu = getattr(snapshot, "cpu", None)
    cpu_utilization = _finite_number(getattr(cpu, "usage_percent", None))
    if getattr(cpu, "error", None) or (
        cpu_utilization is not None and not 0 <= cpu_utilization <= 100
    ):
        cpu_utilization = None
    cpu_iowait = _finite_number(getattr(cpu, "iowait_percent", None))
    disk_io = _finite_number(getattr(disk, "io_in_progress", None))
    process_items = getattr(processes, "processes", processes)
    top_process = None
    if processes is not None and not getattr(processes, "error", None) and process_items:
        top_process = max(
            process_items,
            key=lambda item: _finite_number(getattr(item, "cpu_percent", None)) or 0,
        )
    top_cpu_percent = (
        _finite_number(getattr(top_process, "cpu_percent", None))
        if top_process is not None
        else None
    )
    top_cpu_pid = (
        _finite_number(getattr(top_process, "pid", None)) if top_process is not None else None
    )
    temperature = _finite_number(temperature_celsius)
    service_items = getattr(services, "services", services)
    failed_service_count = None
    if services is not None and not getattr(services, "error", None):
        if not hasattr(services, "supported") or getattr(services, "supported"):
            failed_service_count = float(
                sum(
                    str(getattr(item, "state", "")).lower() == "failed"
                    for item in (service_items or ())
                )
            )

    return {
        "cpu.utilization_percent": cpu_utilization,
        "cpu.iowait_percent": cpu_iowait,
        "cpu.temperature_celsius": temperature,
        "memory.available_percent": memory_percent,
        "memory.swap_used_percent": swap_used_percent,
        "disk.max_use_percent": disk_percent,
        "disk.io_in_progress": disk_io,
        "network.down_interfaces": down_interfaces,
        "process.top_cpu_percent": top_cpu_percent,
        "process.top_cpu_pid": top_cpu_pid,
        "service.failed_count": failed_service_count,
    }


class DiagnosisEngine:
    def __init__(self, rules: tuple[DiagnosisRule, ...] = DEFAULT_DIAGNOSIS_RULES) -> None:
        names = [rule.name for rule in rules]
        if len(set(names)) != len(names):
            raise ValueError("diagnosis rule names must be unique")
        self.rules = tuple(rules)

    def diagnose(
        self,
        snapshot: SystemSnapshot,
        processes: object | None = None,
        temperature_celsius: float | None = None,
        services: object | None = None,
    ) -> tuple[DiagnosisFinding, ...]:
        return self.evaluate(
            metrics_from_snapshot(snapshot, processes, temperature_celsius, services)
        )

    def evaluate(self, metrics: Mapping[str, float | None]) -> tuple[DiagnosisFinding, ...]:
        findings: list[DiagnosisFinding] = []
        for rule in self.rules:
            missing = [
                name for name in rule.required_metrics if _finite_number(metrics.get(name)) is None
            ]
            if missing:
                findings.append(
                    DiagnosisFinding(
                        rule_name=rule.name,
                        severity=Severity.UNKNOWN,
                        evidence=(f"Telemetry unavailable for: {', '.join(missing)}.",),
                        recommendation="Restore or enable the missing telemetry before diagnosing.",
                    )
                )
                continue
            available = {name: float(metrics[name]) for name in rule.required_metrics}
            if rule.matches(available):
                severity = rule.severity
                evidence = rule.evidence(available)
                recommendation = rule.recommendation
            else:
                severity = Severity.NORMAL
                evidence = ("Required metrics are present; this rule's conditions are not met.",)
                recommendation = "Continue monitoring."
            findings.append(
                DiagnosisFinding(
                    rule_name=rule.name,
                    severity=severity,
                    evidence=evidence,
                    recommendation=recommendation,
                )
            )
        return tuple(findings)
