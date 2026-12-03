import logging
from io import StringIO
from pathlib import Path

from monkey.config import AppConfig
from monkey.logging_config import configure_logging


def test_configure_logging_writes_to_local_log_file(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path, log_level="DEBUG")
    logger = configure_logging(config)
    baseline_handlers = list(logger.handlers)

    try:
        logging.getLogger("monkey.test").debug("test log entry")
        for handler in logger.handlers:
            handler.flush()

        assert config.log_file.is_file()
        assert "test log entry" in config.log_file.read_text(encoding="utf-8")
    finally:
        for handler in logger.handlers[:]:
            if handler not in baseline_handlers:
                logger.removeHandler(handler)
                handler.close()


def test_reconfiguration_preserves_unrelated_handlers(tmp_path: Path) -> None:
    logger = logging.getLogger("monkey")
    stream = StringIO()
    unrelated_handler = logging.StreamHandler(stream)
    logger.addHandler(unrelated_handler)
    baseline_handlers = list(logger.handlers)

    try:
        configure_logging(AppConfig(data_dir=tmp_path / "first"))
        first_handlers = [
            handler
            for handler in logger.handlers
            if handler not in baseline_handlers and handler is not unrelated_handler
        ]
        configure_logging(AppConfig(data_dir=tmp_path / "second"))

        assert unrelated_handler in logger.handlers
        assert all(handler not in logger.handlers for handler in first_handlers)
        current_handlers = [
            handler
            for handler in logger.handlers
            if handler not in baseline_handlers and handler is not unrelated_handler
        ]
        assert len(first_handlers) == 2
        assert len(current_handlers) == 2
        logging.getLogger("monkey.child").warning("child logger entry")
        unrelated_handler.flush()
        assert "child logger entry" in stream.getvalue()
    finally:
        logger.removeHandler(unrelated_handler)
        unrelated_handler.close()
        for handler in logger.handlers[:]:
            if handler not in baseline_handlers:
                logger.removeHandler(handler)
                handler.close()
