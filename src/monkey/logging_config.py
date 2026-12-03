"""Logging setup for the MONKEY application."""

import logging
from logging.handlers import RotatingFileHandler

from monkey.config import AppConfig

_configured_handlers: list[logging.Handler] = []


def configure_logging(config: AppConfig) -> logging.Logger:
    """Configure MONKEY-owned handlers while preserving unrelated handlers."""
    config.log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("monkey")
    logger.setLevel(config.log_level)
    logger.propagate = False

    for handler in _configured_handlers:
        if handler in logger.handlers:
            logger.removeHandler(handler)
        handler.close()
    _configured_handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    file_handler = RotatingFileHandler(
        config.log_file,
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    _configured_handlers.extend((console_handler, file_handler))
    return logger
