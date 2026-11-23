"""Read-only systemd service collection."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceInfo:
    name: str
    load_state: str
    active_state: str
    sub_state: str
    description: str

    @property
    def state(self) -> str:
        """Canonical state used for running/failed representations."""
        return "running" if self.sub_state.lower() == "running" else "failed"


@dataclass(frozen=True)
class ServiceSnapshot:
    services: tuple[ServiceInfo, ...] = ()
    supported: bool = True
    error: str | None = None


class ServiceCollector:
    """Collect running and failed systemd services."""

    def __init__(self, executor: object, limit: int = 500) -> None:
        self.executor = executor
        self.limit = limit

    async def collect(self, limit: int | None = None) -> ServiceSnapshot:
        limit = max(1, min(int(self.limit if limit is None else limit), 1000))
        command = "systemctl list-units --type=service --all --no-pager --no-legend"
        try:
            result = await self.executor.run(command, timeout=None)
            status = getattr(result, "exit_status", None)
            if status != 0:
                stderr = (getattr(result, "stderr", "") or "").strip()
                detail = stderr or "systemctl returned an error"
                lower_detail = detail.lower()
                unsupported = (
                    status in (127, 126)
                    or "system has not been booted" in lower_detail
                    or "not been booted" in lower_detail
                    or "no such file" in lower_detail
                )
                return ServiceSnapshot(
                    supported=not unsupported,
                    error=f"systemctl unavailable or failed (exit status {status}): {detail}",
                )

            services: list[ServiceInfo] = []
            for line in (getattr(result, "stdout", "") or "").splitlines():
                fields = line.strip().split(None, 4)
                if len(fields) < 4:
                    continue
                name, load_state, active_state, sub_state = fields[:4]
                description = fields[4] if len(fields) == 5 else ""
                if active_state.lower() not in ("active", "failed"):
                    continue
                if sub_state.lower() not in ("running", "failed"):
                    continue
                services.append(
                    ServiceInfo(
                        name=name,
                        load_state=load_state,
                        active_state=active_state,
                        sub_state=sub_state,
                        description=description,
                    )
                )
            services.sort(key=lambda item: (item.sub_state != "failed", item.name))
            return ServiceSnapshot(services=tuple(services[:limit]))
        except Exception as exc:
            message = str(exc)
            unsupported = "systemctl" in message.lower() or "systemd" in message.lower()
            return ServiceSnapshot(
                supported=not unsupported,
                error=message,
            )
