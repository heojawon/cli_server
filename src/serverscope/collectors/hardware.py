"""Read-only hardware inventory and sensor collection from standard Linux tools."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

HardwareStatus = Literal["ok", "command_not_installed", "permission_denied", "unsupported", "error"]
_TEMPERATURE = re.compile(
    r"^\s*([^:]+):\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*°\s*([CF])\b", re.IGNORECASE
)


@dataclass(frozen=True)
class SensorReading:
    label: str
    value: float
    unit: str


@dataclass(frozen=True)
class SensorSnapshot:
    readings: tuple[SensorReading, ...] = ()
    status: HardwareStatus = "ok"
    error: str | None = None


@dataclass(frozen=True)
class HardwareDevice:
    description: str


@dataclass(frozen=True)
class HardwareInventory:
    devices: tuple[HardwareDevice, ...] = ()
    status: HardwareStatus = "ok"
    error: str | None = None


@dataclass(frozen=True)
class HardwareSnapshot:
    sensors: SensorSnapshot
    pci: HardwareInventory
    usb: HardwareInventory


def _failure_status(exit_status: int | None, message: str) -> HardwareStatus:
    lowered = message.lower()
    if exit_status == 127 or any(
        phrase in lowered
        for phrase in ("command not found", "not installed", "no such file or directory")
    ):
        return "command_not_installed"
    if any(phrase in lowered for phrase in ("permission denied", "operation not permitted")):
        return "permission_denied"
    if any(
        phrase in lowered
        for phrase in ("unsupported", "not supported", "unknown option", "unknown command")
    ):
        return "unsupported"
    return "error"


async def _run(executor: object, command: str) -> tuple[str | None, HardwareStatus, str | None]:
    try:
        result = await executor.run(command, timeout=None)
    except Exception as exc:
        error = str(exc)
        return None, _failure_status(None, error), error
    if getattr(result, "exit_status", None) != 0:
        error = (getattr(result, "stderr", "") or "").strip()
        if not error:
            error = f"command failed with exit status {getattr(result, 'exit_status', None)}"
        return None, _failure_status(getattr(result, "exit_status", None), error), error
    return getattr(result, "stdout", "") or "", "ok", None


def _parse_sensors(output: str) -> tuple[SensorReading, ...]:
    readings: list[SensorReading] = []
    for line in output.splitlines():
        match = _TEMPERATURE.match(line)
        if match:
            readings.append(
                SensorReading(
                    label=match.group(1).strip(),
                    value=float(match.group(2)),
                    unit=match.group(3).upper(),
                )
            )
    return tuple(readings)


class SensorCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> SensorSnapshot:
        output, status, error = await _run(self.executor, "sensors")
        if output is None:
            return SensorSnapshot(status=status, error=error)
        if any(phrase in output.lower() for phrase in ("no sensors found", "no sensors detected")):
            return SensorSnapshot(status="unsupported", error=output.strip())
        return SensorSnapshot(readings=_parse_sensors(output))


class HardwareInventoryCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect_pci(self) -> HardwareInventory:
        return await self._collect("lspci")

    async def collect_usb(self) -> HardwareInventory:
        return await self._collect("lsusb")

    async def _collect(self, command: str) -> HardwareInventory:
        output, status, error = await _run(self.executor, command)
        if output is None:
            return HardwareInventory(status=status, error=error)
        devices = tuple(
            HardwareDevice(description=line.strip()) for line in output.splitlines() if line.strip()
        )
        return HardwareInventory(devices=devices)


class HardwareCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> HardwareSnapshot:
        sensors = await SensorCollector(self.executor).collect()
        inventory = HardwareInventoryCollector(self.executor)
        pci, usb = await inventory.collect_pci(), await inventory.collect_usb()
        return HardwareSnapshot(sensors=sensors, pci=pci, usb=usb)
