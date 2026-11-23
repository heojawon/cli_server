"""Exceptions raised by core configuration operations."""


class ConfigError(Exception):
    """Base exception for configuration failures."""


class ConfigNotFoundError(ConfigError):
    """The requested configuration file does not exist."""


class ConfigReadError(ConfigError):
    """The configuration file could not be read or parsed."""


class ConfigValidationError(ConfigError):
    """Configuration values do not match the supported schema."""


class ConfigWriteError(ConfigError):
    """The configuration could not be safely written."""
