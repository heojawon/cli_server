"""Small logging helpers for application modules."""

import logging


def get_logger(name: str) -> logging.Logger:
    """Return a namespaced logger without configuring global logging."""
    return logging.getLogger(name)


def configure_logging(level: str = "INFO") -> None:
    """Configure the root logger using a validated standard level name."""
    normalized = level.upper()
    numeric_level = logging.getLevelNamesMapping().get(normalized)
    if not isinstance(numeric_level, int):
        raise ValueError(f"Unknown logging level: {level!r}")
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
