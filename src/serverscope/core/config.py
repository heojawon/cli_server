"""TOML configuration loading and safely permissioned persistence."""

import json
import os
import stat
import sys
import tomllib
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .exceptions import (
    ConfigNotFoundError,
    ConfigReadError,
    ConfigValidationError,
    ConfigWriteError,
)
from .models import Settings


def default_config_path() -> Path:
    """Return the platform-appropriate per-user configuration file path."""
    if sys.platform == "win32":
        root = os.environ.get("APPDATA")
        base = Path(root) if root else Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        root = os.environ.get("XDG_CONFIG_HOME")
        base = Path(root) if root else Path.home() / ".config"
    return base / "serverscope" / "config.toml"


def _validation_message(error: ValidationError) -> str:
    # Do not embed rejected input values (which may contain secrets) in errors.
    details = []
    for item in error.errors(include_url=False, include_input=False):
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        details.append(f"{location}: {item['msg']}")
    return "Invalid configuration: " + "; ".join(details)


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load and validate TOML settings.

    A missing implicit default file means first-run defaults. A missing explicitly
    supplied path is an error, and malformed files are never silently ignored.
    """
    explicit_path = path is not None
    config_path = Path(path) if explicit_path else default_config_path()
    try:
        with config_path.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError as error:
        if not explicit_path:
            return Settings()
        message = f"Configuration file not found: {config_path}"
        raise ConfigNotFoundError(message) from error
    except (OSError, tomllib.TOMLDecodeError) as error:
        message = f"Could not read configuration file {config_path}: {error}"
        raise ConfigReadError(message) from error

    try:
        return Settings.model_validate(data)
    except ValidationError as error:
        raise ConfigValidationError(_validation_message(error)) from error


def _toml_value(value: Any) -> str:
    if isinstance(value, Path):
        value = str(value)
    if hasattr(value, "value") and isinstance(value.value, (str, int, float)):
        value = value.value
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def _toml_document(settings: Settings) -> str:
    lines: list[str] = []
    sections = (
        ("general", settings.general.model_dump(mode="python", exclude_none=True)),
        ("ssh", settings.ssh.model_dump(mode="python", exclude_none=True)),
        ("minecraft", settings.minecraft.model_dump(mode="python", exclude_none=True)),
        ("monitoring", settings.monitoring.model_dump(mode="python", exclude_none=True)),
    )
    for name, values in sections:
        lines.append(f"[{name}]")
        lines.extend(f"{key} = {_toml_value(value)}" for key, value in values.items())
        lines.append("")

    for alias, profile in settings.servers.items():
        lines.append(f"[servers.{json.dumps(alias, ensure_ascii=False)}]")
        values = profile.model_dump(mode="python", exclude_none=True)
        lines.extend(f"{key} = {_toml_value(value)}" for key, value in values.items())
        lines.append("")
    return "\n".join(lines)


def save_settings(settings: Settings, path: str | os.PathLike[str] | None = None) -> None:
    """Write settings as TOML, restricting file permissions on POSIX systems."""
    config_path = Path(path) if path is not None else default_config_path()
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = _toml_document(settings)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        descriptor = os.open(config_path, flags, 0o600)
        try:
            if os.name == "posix":
                os.fchmod(descriptor, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                descriptor = -1
                stream.write(payload)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except (OSError, TypeError, ValueError) as error:
        raise ConfigWriteError(f"Could not save configuration to {config_path}: {error}") from error
