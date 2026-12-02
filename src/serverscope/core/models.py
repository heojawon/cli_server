"""Validated configuration and snapshot models shared by the application."""

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _CoreModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class AuthMethod(StrEnum):
    """SSH authentication mechanism; credentials are deliberately not modeled."""

    KEY = "key"
    AGENT = "agent"
    PASSWORD = "password"


class ServerProfile(_CoreModel):
    """Connection details for one server, without any secret material."""

    alias: str = Field(min_length=1)
    host: str = Field(min_length=1)
    port: int = Field(default=22, ge=1, le=65535)
    user: str = Field(min_length=1)
    key_path: Path | None = None
    auth_method: AuthMethod = AuthMethod.KEY

    @field_validator("alias", "host", "user")
    @classmethod
    def require_non_whitespace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("host")
    @classmethod
    def reject_unsafe_host_text(cls, value: str) -> str:
        if any(character.isspace() or ord(character) < 0x20 for character in value):
            raise ValueError("host must not contain whitespace or control characters")
        if any(character in value for character in "@/\\"):
            raise ValueError("host must be a hostname or IP address, not a path or URL")
        return value


class GeneralSettings(_CoreModel):
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    data_dir: Path | None = None
    refresh_interval: float = Field(default=2.0, gt=0)
    theme: str = "dark"
    default_server: str | None = None


class SSHSettings(_CoreModel):
    connect_timeout: float = Field(default=10.0, gt=0)
    command_timeout: float = Field(default=30.0, gt=0)
    keepalive_interval: int = Field(default=30, ge=0)
    max_retries: int = Field(default=2, ge=0)


class MinecraftSettings(_CoreModel):
    """Minecraft connection settings without storing RCON secrets."""

    host: str | None = None
    status_port: int = Field(default=25565, ge=1, le=65535)
    rcon_port: int = Field(default=25575, ge=1, le=65535)
    timeout: float = Field(default=5.0, gt=0)
    rcon_password_env: str | None = None

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("host must not be blank")
        if any(character.isspace() or ord(character) < 0x20 for character in value):
            raise ValueError("host must not contain whitespace or control characters")
        if any(character in value for character in "@/\\"):
            raise ValueError("host must be a hostname or IP address, not a path or URL")
        return value

    @field_validator("rcon_password_env")
    @classmethod
    def validate_rcon_password_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("RCON password environment variable name must not be blank")
        if not (
            value[0].isalpha() or value[0] == "_"
        ) or not all(character.isalnum() or character == "_" for character in value):
            raise ValueError(
                "RCON password environment variable name must be a valid environment variable name"
            )
        return value


class MonitoringSettings(_CoreModel):
    enabled: bool = True
    interval_seconds: int = Field(default=60, gt=0)
    history_limit: int = Field(default=1440, gt=0)
    metrics: list[str] = Field(default_factory=lambda: ["cpu", "memory", "disk"])
    cpu_warning: float = Field(default=80, ge=0, le=100)
    cpu_critical: float = Field(default=95, ge=0, le=100)
    memory_warning: float = Field(default=85, ge=0, le=100)
    memory_critical: float = Field(default=95, ge=0, le=100)
    disk_warning: float = Field(default=85, ge=0, le=100)
    disk_critical: float = Field(default=95, ge=0, le=100)
    temperature_warning: float = Field(default=75, ge=-50, le=250)
    temperature_critical: float = Field(default=90, ge=-50, le=250)

    @field_validator(
        "cpu_critical",
        "memory_critical",
        "disk_critical",
        "temperature_critical",
    )
    @classmethod
    def critical_threshold_exceeds_warning(cls, value: float, info) -> float:
        warning = info.data.get(info.field_name.removesuffix("_critical") + "_warning")
        if warning is not None and value <= warning:
            raise ValueError("critical threshold must exceed the warning threshold")
        return value

    @field_validator("metrics")
    @classmethod
    def require_metric_names(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned):
            raise ValueError("metric names must not be blank")
        return cleaned


class Settings(_CoreModel):
    general: GeneralSettings = Field(default_factory=GeneralSettings)
    ssh: SSHSettings = Field(default_factory=SSHSettings)
    minecraft: MinecraftSettings = Field(default_factory=MinecraftSettings)
    monitoring: MonitoringSettings = Field(default_factory=MonitoringSettings)
    servers: dict[str, ServerProfile] = Field(default_factory=dict)

    @field_validator("servers")
    @classmethod
    def validate_server_aliases(cls, servers: dict[str, ServerProfile]) -> dict[str, ServerProfile]:
        for alias, profile in servers.items():
            if not alias.strip():
                raise ValueError("server aliases must not be blank")
            if alias != profile.alias:
                raise ValueError("server mapping keys must match profile aliases")
        return servers


class MetricValue(_CoreModel):
    value: float
    unit: str | None = None


class ServerSnapshot(_CoreModel):
    alias: str = Field(min_length=1)
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metrics: dict[str, MetricValue] = Field(default_factory=dict)


class SnapshotResult(_CoreModel):
    snapshots: list[ServerSnapshot] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
