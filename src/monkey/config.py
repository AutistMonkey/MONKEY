"""Application configuration and local data paths."""

from __future__ import annotations

import ipaddress
import json
import os
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}


def validate_ollama_base_url(value: str) -> str:
    """Validate and normalize a loopback-only Ollama HTTP(S) URL."""
    if not isinstance(value, str) or not value:
        raise ValueError("Ollama base_url must be a non-empty URL string.")
    try:
        parsed_url = urlsplit(value)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError as error:
        raise ValueError(
            "Ollama base_url must be a valid loopback HTTP(S) URL."
        ) from error

    host_is_loopback = False
    if hostname is not None:
        host_is_loopback = hostname.lower() in {"localhost", "localhost."}
        if not host_is_loopback and "%" not in hostname:
            try:
                host_is_loopback = ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                pass

    if (
        parsed_url.scheme not in {"http", "https"}
        or not hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
        or not host_is_loopback
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError(
            "Ollama base_url must use HTTP(S) on localhost or a loopback IP "
            "address, without credentials, query, or fragment."
        )
    return value.rstrip("/")


@dataclass(frozen=True)
class AppConfig:
    """Resolved configuration used by the MONKEY application."""

    data_dir: Path
    log_level: str
    config_file: Path
    ollama_base_url: str
    ollama_model: str
    ollama_timeout: float
    generation_options: dict[str, int | float]
    max_skill_context_chars: int
    ollama_think: bool

    def __init__(
        self,
        data_dir: Path,
        log_level: str = "INFO",
        config_file: Path | None = None,
        ollama_base_url: str = "http://127.0.0.1:11434",
        ollama_model: str = "",
        ollama_timeout: float = 30.0,
        generation_options: dict[str, int | float] | None = None,
        max_skill_context_chars: int = 12_000,
        ollama_think: bool = False,
    ) -> None:
        object.__setattr__(self, "data_dir", data_dir)
        object.__setattr__(self, "log_level", log_level)
        object.__setattr__(
            self, "config_file", config_file or data_dir / "config.toml"
        )
        object.__setattr__(
            self, "ollama_base_url", validate_ollama_base_url(ollama_base_url)
        )
        object.__setattr__(self, "ollama_model", ollama_model)
        object.__setattr__(self, "ollama_timeout", ollama_timeout)
        object.__setattr__(self, "generation_options", generation_options or {})
        object.__setattr__(self, "max_skill_context_chars", max_skill_context_chars)
        if not isinstance(ollama_think, bool):
            raise ValueError("Ollama think setting must be a boolean.")
        object.__setattr__(self, "ollama_think", ollama_think)

    @property
    def log_file(self) -> Path:
        """Return the application log file location."""
        return self.data_dir / "logs" / "monkey.log"


def default_data_dir() -> Path:
    """Resolve a platform-appropriate local application data directory."""
    override = os.environ.get("MONKEY_HOME")
    if override:
        return Path(override).expanduser()

    if os.name == "nt":
        base_dir = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base_dir:
            return Path(base_dir) / "MONKEY"
        return Path.home() / "AppData" / "Local" / "MONKEY"

    if sys_platform_is_macos():
        return Path.home() / "Library" / "Application Support" / "MONKEY"

    base_dir = os.environ.get("XDG_DATA_HOME")
    if base_dir:
        return Path(base_dir) / "monkey"
    return Path.home() / ".local" / "share" / "monkey"


def sys_platform_is_macos() -> bool:
    """Return whether the current platform is macOS."""
    import sys

    return sys.platform == "darwin"


def load_config(config_file: Path | None = None) -> AppConfig:
    """Load configuration from TOML, falling back to safe defaults."""
    path = config_file
    if path is None:
        data_dir = default_data_dir().resolve()
        path = data_dir / "config.toml"
    else:
        path = path.expanduser().resolve()
        data_dir = path.parent

    if not path.is_file():
        return AppConfig(data_dir=data_dir, config_file=path)

    try:
        with path.open("rb") as file:
            values: dict[str, Any] = tomllib.load(file)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"Invalid configuration in {path}: {error}") from error
    except OSError as error:
        raise OSError(f"Could not read configuration file {path}: {error}") from error

    log_level = values.get("log_level", "INFO")
    if not isinstance(log_level, str) or log_level.upper() not in _LOG_LEVELS:
        expected = ", ".join(sorted(_LOG_LEVELS))
        raise ValueError(
            f"Invalid log_level in {path}: expected one of {expected}."
        )

    ollama = values.get("ollama", {})
    if not isinstance(ollama, dict):
        raise ValueError(f"Configuration section 'ollama' in {path} must be a table.")
    base_url = ollama.get("base_url", "http://127.0.0.1:11434")
    if not isinstance(base_url, str):
        raise ValueError(
            f"Invalid Ollama base_url in {path}; expected a loopback HTTP(S) URL."
        )
    try:
        base_url = validate_ollama_base_url(base_url)
    except ValueError as error:
        raise ValueError(f"Invalid Ollama base_url in {path}: {error}") from error
    model = ollama.get("model", "")
    if not isinstance(model, str):
        raise ValueError(f"Ollama model in {path} must be a string.")
    timeout = ollama.get("request_timeout", 30.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError(f"Ollama request_timeout in {path} must be a positive number.")
    think = ollama.get("think", False)
    if not isinstance(think, bool):
        raise ValueError(f"Ollama think setting in {path} must be a boolean.")

    generation = values.get("generation", {})
    if not isinstance(generation, dict):
        raise ValueError(f"Configuration section 'generation' in {path} must be a table.")
    allowed_options = {"temperature", "top_p", "top_k", "num_predict", "num_ctx", "seed"}
    unknown_options = set(generation) - allowed_options
    if unknown_options:
        raise ValueError(
            f"Unsupported generation options in {path}: "
            + ", ".join(sorted(unknown_options))
        )
    generation_options: dict[str, int | float] = {}
    for key, option in generation.items():
        if isinstance(option, bool) or not isinstance(option, (int, float)):
            raise ValueError(f"Generation option '{key}' in {path} must be numeric.")
        if key in {"top_k", "num_predict", "num_ctx", "seed"} and not isinstance(option, int):
            raise ValueError(f"Generation option '{key}' in {path} must be an integer.")
        if key in {"temperature", "top_p"} and option < 0:
            raise ValueError(f"Generation option '{key}' in {path} cannot be negative.")
        if key in {"top_k", "num_predict", "num_ctx"} and option <= 0:
            raise ValueError(f"Generation option '{key}' in {path} must be positive.")
        generation_options[key] = option

    context = values.get("context", {})
    if not isinstance(context, dict):
        raise ValueError(f"Configuration section 'context' in {path} must be a table.")
    max_skill_context_chars = context.get("max_skill_chars", 12_000)
    if (
        isinstance(max_skill_context_chars, bool)
        or not isinstance(max_skill_context_chars, int)
        or max_skill_context_chars < 0
    ):
        raise ValueError(f"Context max_skill_chars in {path} must be a non-negative integer.")

    return AppConfig(
        data_dir=data_dir,
        log_level=log_level.upper(),
        config_file=path,
        ollama_base_url=base_url,
        ollama_model=model,
        ollama_timeout=float(timeout),
        generation_options=generation_options,
        max_skill_context_chars=max_skill_context_chars,
        ollama_think=think,
    )


def save_config(config: AppConfig) -> None:
    """Atomically save supported settings to the configured TOML file."""
    config.config_file.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"log_level = {json.dumps(config.log_level)}",
        "",
        "[ollama]",
        f"base_url = {json.dumps(config.ollama_base_url)}",
        f"model = {json.dumps(config.ollama_model)}",
        f"request_timeout = {config.ollama_timeout}",
        f"think = {str(config.ollama_think).lower()}",
        "",
        "[generation]",
    ]
    for name, value in sorted(config.generation_options.items()):
        lines.append(f"{name} = {value}")
    lines.extend(["", "[context]", f"max_skill_chars = {config.max_skill_context_chars}", ""])
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=config.config_file.parent,
            prefix=".monkey-config-",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            file.write("\n".join(lines))
        os.replace(temporary_path, config.config_file)
    except OSError as error:
        raise OSError(f"Could not save configuration {config.config_file}: {error}") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
