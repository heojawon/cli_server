"""Read-only Docker CLI collectors."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

CollectionStatus = Literal[
    "ok", "command_not_installed", "permission_denied", "unsupported", "unavailable", "error"
]
_CONTAINER_ID = re.compile(r"(?:[0-9a-f]{12}|[0-9a-f]{64})\Z", re.IGNORECASE)


@dataclass(frozen=True)
class DockerContainer:
    container_id: str
    names: str | None = None
    image: str | None = None
    command: str | None = None
    status: str | None = None
    state: str | None = None
    ports: str | None = None


@dataclass(frozen=True)
class DockerStats:
    container_id: str
    name: str | None = None
    cpu_percent: str | None = None
    memory_usage: str | None = None
    memory_percent: str | None = None
    network_io: str | None = None
    block_io: str | None = None
    pids: str | None = None


@dataclass(frozen=True)
class DockerImage:
    image_id: str
    repository: str | None = None
    tag: str | None = None
    created: str | None = None
    size: str | None = None


@dataclass(frozen=True)
class DockerVolume:
    name: str
    driver: str | None = None
    mountpoint: str | None = None
    scope: str | None = None


@dataclass(frozen=True)
class DockerNetwork:
    network_id: str
    name: str | None = None
    driver: str | None = None
    scope: str | None = None
    ipv6: str | None = None
    subnet: str | None = None
    gateway: str | None = None


@dataclass(frozen=True)
class DockerLogs:
    container_id: str
    lines: tuple[str, ...] = ()
    status: CollectionStatus = "ok"
    error: str | None = None


@dataclass(frozen=True)
class DockerSnapshot[T]:
    items: tuple[T, ...] = ()
    status: CollectionStatus = "ok"
    error: str | None = None


def _failure_status(exit_status: int | None, message: str) -> CollectionStatus:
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
        for phrase in ("cannot connect to the docker daemon", "is the docker daemon running")
    ):
        return "unavailable"
    if any(
        phrase in lowered
        for phrase in ("unsupported", "not supported", "unknown flag", "not a docker command")
    ):
        return "unsupported"
    return "error"


async def _run(executor: object, command: str) -> tuple[str | None, CollectionStatus, str | None]:
    try:
        result = await executor.run(command, timeout=None)
    except Exception as exc:
        message = str(exc)
        return None, _failure_status(None, message), message
    status = getattr(result, "exit_status", None)
    if status != 0:
        error = (getattr(result, "stderr", "") or "").strip()
        if not error:
            error = f"command failed with exit status {status}"
        return None, _failure_status(status, error), error
    return getattr(result, "stdout", "") or "", "ok", None


def _json_lines(output: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if isinstance(value, dict):
            records.append(value)
    return records


async def _collect[T](
    executor: object, command: str, parser: Callable[[str], tuple[T, ...]]
) -> DockerSnapshot[T]:
    output, status, error = await _run(executor, command)
    if output is None:
        return DockerSnapshot(status=status, error=error)
    try:
        return DockerSnapshot(items=tuple(parser(output)), status="ok")
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return DockerSnapshot(status="error", error=f"invalid Docker output: {exc}")


def _containers(output: str) -> tuple[DockerContainer, ...]:
    return tuple(
        DockerContainer(
            container_id=str(row.get("ID", "")),
            names=row.get("Names"),
            image=row.get("Image"),
            command=row.get("Command"),
            status=row.get("Status"),
            state=row.get("State"),
            ports=row.get("Ports"),
        )
        for row in _json_lines(output)
    )


def _stats(output: str) -> tuple[DockerStats, ...]:
    return tuple(
        DockerStats(
            container_id=str(row.get("ID", "")),
            name=row.get("Name"),
            cpu_percent=row.get("CPUPerc"),
            memory_usage=row.get("MemUsage"),
            memory_percent=row.get("MemPerc"),
            network_io=row.get("NetIO"),
            block_io=row.get("BlockIO"),
            pids=row.get("PIDs"),
        )
        for row in _json_lines(output)
    )


def _images(output: str) -> tuple[DockerImage, ...]:
    return tuple(
        DockerImage(
            image_id=str(row.get("ID", "")),
            repository=row.get("Repository"),
            tag=row.get("Tag"),
            created=row.get("CreatedAt"),
            size=row.get("Size"),
        )
        for row in _json_lines(output)
    )


def _volumes(output: str) -> tuple[DockerVolume, ...]:
    return tuple(
        DockerVolume(
            name=str(row.get("Name", "")),
            driver=row.get("Driver"),
            mountpoint=row.get("Mountpoint"),
            scope=row.get("Scope"),
        )
        for row in _json_lines(output)
    )


def _networks(output: str) -> tuple[DockerNetwork, ...]:
    return tuple(
        DockerNetwork(
            network_id=str(row.get("ID", "")),
            name=row.get("Name"),
            driver=row.get("Driver"),
            scope=row.get("Scope"),
            ipv6=row.get("IPv6"),
            subnet=row.get("Subnet"),
            gateway=row.get("Gateway"),
        )
        for row in _json_lines(output)
    )


class DockerInventoryCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> DockerSnapshot[DockerContainer]:
        return await _collect(
            self.executor,
            "docker ps -a --no-trunc --format '{{json .}}'",
            _containers,
        )


class DockerStatsCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> DockerSnapshot[DockerStats]:
        return await _collect(
            self.executor, "docker stats --no-stream --format '{{json .}}'", _stats
        )


class DockerImageCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> DockerSnapshot[DockerImage]:
        return await _collect(
            self.executor, "docker image ls --no-trunc --format '{{json .}}'", _images
        )


class DockerVolumeCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> DockerSnapshot[DockerVolume]:
        return await _collect(self.executor, "docker volume ls --format '{{json .}}'", _volumes)


class DockerNetworkCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self) -> DockerSnapshot[DockerNetwork]:
        return await _collect(
            self.executor, "docker network ls --no-trunc --format '{{json .}}'", _networks
        )


class DockerLogCollector:
    def __init__(self, executor: object) -> None:
        self.executor = executor

    async def collect(self, container_id: str, tail: int = 100) -> DockerLogs:
        if not _CONTAINER_ID.fullmatch(container_id):
            return DockerLogs(
                container_id=container_id,
                status="error",
                error="container_id must be a 12- or 64-character hexadecimal ID",
            )
        if not 1 <= tail <= 10000:
            return DockerLogs(
                container_id=container_id,
                status="error",
                error="tail must be between 1 and 10000",
            )
        output, status, error = await _run(
            self.executor, f"docker logs --tail {tail} {container_id}"
        )
        return DockerLogs(
            container_id=container_id,
            lines=tuple(output.splitlines()) if output is not None else (),
            status=status,
            error=error,
        )
