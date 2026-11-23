"""Aggregate Linux system information collection."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .cpu import CPUCollector, CPUInfo
from .disk import DiskCollector, DiskSnapshot
from .memory import MemoryCollector, MemoryInfo
from .network import NetworkCollector, NetworkSnapshot
from .system_info import SystemInfo, SystemInfoCollector


@dataclass(frozen=True)
class SystemSnapshot:
    system: SystemInfo
    cpu: CPUInfo
    memory: MemoryInfo
    disk: DiskSnapshot
    network: NetworkSnapshot


class SystemCollector:
    def __init__(self, executor: object) -> None:
        self.system = SystemInfoCollector(executor)
        self.cpu = CPUCollector(executor)
        self.memory = MemoryCollector(executor)
        self.disk = DiskCollector(executor)
        self.network = NetworkCollector(executor)

    async def collect(self) -> SystemSnapshot:
        system, cpu, memory, disk, network = await asyncio.gather(
            self.system.collect(),
            self.cpu.collect(),
            self.memory.collect(),
            self.disk.collect(),
            self.network.collect(),
        )
        return SystemSnapshot(system=system, cpu=cpu, memory=memory, disk=disk, network=network)
