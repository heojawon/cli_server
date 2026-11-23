"""Network interface metadata and counters from iproute2 JSON output."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from typing import Any

from ._common import run_readonly


@dataclass(frozen=True)
class NetworkInterface:
    name: str
    state: str | None = None
    mac_address: str | None = None
    mtu: int | None = None
    addresses: tuple[str, ...] = ()
    rx_bytes: int | None = None
    tx_bytes: int | None = None
    rx_packets: int | None = None
    tx_packets: int | None = None
    rx_bytes_per_second: float | None = None
    tx_bytes_per_second: float | None = None


@dataclass(frozen=True)
class NetworkSnapshot:
    interfaces: tuple[NetworkInterface, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class NetworkPort:
    protocol: str
    state: str
    local_address: str
    peer_address: str
    process: str | None = None


@dataclass(frozen=True)
class PortsSnapshot:
    ports: tuple[NetworkPort, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class NetworkDiagnostics:
    routes: tuple[str, ...] = ()
    dns_servers: tuple[str, ...] = ()
    error: str | None = None


def _number(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _parse_ip_json(output: str) -> tuple[NetworkInterface, ...]:
    raw: Any = json.loads(output)
    if not isinstance(raw, list):
        raise ValueError("ip address output must be a JSON array")
    interfaces: list[NetworkInterface] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("ifname"), str):
            continue
        stats = item.get("stats64") or item.get("stats") or {}
        rx = stats.get("rx", {}) if isinstance(stats, dict) else {}
        tx = stats.get("tx", {}) if isinstance(stats, dict) else {}
        address_items = item.get("addr_info", [])
        addresses = (
            tuple(
                f"{address['local']}/{address['prefixlen']}"
                for address in address_items
                if isinstance(address, dict)
                and isinstance(address.get("local"), str)
                and address.get("prefixlen") is not None
            )
            if isinstance(address_items, list)
            else ()
        )
        interfaces.append(
            NetworkInterface(
                name=item["ifname"],
                state=item.get("operstate"),
                mac_address=item.get("address"),
                mtu=_number(item.get("mtu")),
                addresses=addresses,
                rx_bytes=_number(rx.get("bytes")) if isinstance(rx, dict) else None,
                tx_bytes=_number(tx.get("bytes")) if isinstance(tx, dict) else None,
                rx_packets=_number(rx.get("packets")) if isinstance(rx, dict) else None,
                tx_packets=_number(tx.get("packets")) if isinstance(tx, dict) else None,
            )
        )
    return tuple(interfaces)


def _parse_ports(output: str) -> tuple[NetworkPort, ...]:
    ports: list[NetworkPort] = []
    for line in output.splitlines():
        fields = line.split(None, 6)
        if len(fields) < 5 or fields[0].lower() == "netid":
            continue
        ports.append(
            NetworkPort(
                protocol=fields[0],
                state=fields[1],
                local_address=fields[4],
                peer_address=fields[5] if len(fields) > 5 else "",
                process=fields[6] if len(fields) > 6 else None,
            )
        )
    return tuple(ports)


class NetworkCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor
        self._previous: dict[str, tuple[int | None, int | None]] = {}
        self._sampled_at: float | None = None

    async def collect(self) -> NetworkSnapshot:
        try:
            output = await run_readonly(self.executor, "ip -j -s address")
            interfaces = _parse_ip_json(output)
            sampled_at = time.monotonic()
            elapsed = sampled_at - self._sampled_at if self._sampled_at is not None else None
            current = {item.name: (item.rx_bytes, item.tx_bytes) for item in interfaces}
            if elapsed and elapsed > 0:
                interfaces = tuple(
                    replace(
                        item,
                        rx_bytes_per_second=self._rate(
                            self._previous.get(item.name, (None, None))[0],
                            item.rx_bytes,
                            elapsed,
                        ),
                        tx_bytes_per_second=self._rate(
                            self._previous.get(item.name, (None, None))[1],
                            item.tx_bytes,
                            elapsed,
                        ),
                    )
                    for item in interfaces
                )
            self._previous = current
            self._sampled_at = sampled_at
            return NetworkSnapshot(interfaces=interfaces)
        except Exception as exc:
            return NetworkSnapshot(error=str(exc))

    @staticmethod
    def _rate(previous: int | None, current: int | None, elapsed: float) -> float | None:
        if previous is None or current is None or current < previous:
            return None
        return (current - previous) / elapsed


class PortCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> PortsSnapshot:
        try:
            output = await run_readonly(self.executor, "ss -tulpen")
            return PortsSnapshot(ports=_parse_ports(output))
        except Exception as exc:
            return PortsSnapshot(error=str(exc))


class NetworkDiagnosticCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> NetworkDiagnostics:
        try:
            routes = await run_readonly(self.executor, "ip route")
            resolvers = await run_readonly(self.executor, "cat /etc/resolv.conf")
            dns_servers = tuple(
                fields[1]
                for line in resolvers.splitlines()
                if (fields := line.split()) and fields[0] == "nameserver" and len(fields) > 1
            )
            return NetworkDiagnostics(
                routes=tuple(line for line in routes.splitlines() if line.strip()),
                dns_servers=dns_servers,
            )
        except Exception as exc:
            return NetworkDiagnostics(error=str(exc))
