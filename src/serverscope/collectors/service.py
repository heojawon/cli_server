"""Compatibility alias for the systemd service collector."""

from .services import ServiceCollector, ServiceInfo, ServiceSnapshot

__all__ = ["ServiceCollector", "ServiceInfo", "ServiceSnapshot"]
