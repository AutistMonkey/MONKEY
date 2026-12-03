from pathlib import Path

import pytest

from monkey.config import AppConfig, default_data_dir, load_config, save_config


def test_default_data_dir_respects_monkey_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MONKEY_HOME", str(tmp_path / "monkey-data"))

    assert default_data_dir() == tmp_path / "monkey-data"


def test_load_config_uses_defaults_when_file_is_missing(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"

    config = load_config(config_file)

    assert config == AppConfig(data_dir=tmp_path, config_file=config_file.resolve())
    assert config.config_file == config_file.resolve()


def test_load_config_reads_log_level(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text('log_level = "debug"\n', encoding="utf-8")

    config = load_config(config_file)

    assert config.log_level == "DEBUG"
    assert config.config_file == config_file.resolve()


def test_load_config_preserves_custom_filename(tmp_path: Path) -> None:
    config_file = tmp_path / "custom-settings.toml"
    config_file.write_text('log_level = "WARNING"\n', encoding="utf-8")

    config = load_config(config_file)

    assert config.config_file == config_file.resolve()
    assert config.data_dir == tmp_path


def test_load_config_rejects_invalid_log_level(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text('log_level = "TRACE"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid log_level"):
        load_config(config_file)


def test_load_config_reports_malformed_toml(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text("log_level = [\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid configuration"):
        load_config(config_file)


def test_load_config_reads_ollama_and_generation_settings(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        '[ollama]\nbase_url = "http://localhost:11434"\n'
        'model = "local-model:latest"\nrequest_timeout = 12.5\n'
        'think = true\n'
        "\n[generation]\ntemperature = 0.4\nnum_ctx = 4096\n"
        "\n[context]\nmax_skill_chars = 2048\n",
        encoding="utf-8",
    )

    config = load_config(config_file)

    assert config.ollama_base_url == "http://localhost:11434"
    assert config.ollama_model == "local-model:latest"
    assert config.ollama_timeout == 12.5
    assert config.ollama_think is True
    assert config.generation_options == {"temperature": 0.4, "num_ctx": 4096}
    assert config.max_skill_context_chars == 2048


@pytest.mark.parametrize(
    ("section", "match"),
    [
        ('[ollama]\nbase_url = "file:///tmp"', "base_url"),
        ('[ollama]\nbase_url = "http://example.com:11434"', "loopback"),
        ('[ollama]\nbase_url = "http://192.0.2.10:11434"', "loopback"),
        ('[ollama]\nrequest_timeout = 0', "request_timeout"),
        ('[ollama]\nmodel = 42', "model"),
        ('[ollama]\nthink = "false"', "think"),
        ("[generation]\nunknown_option = 1", "Unsupported generation options"),
        ("[context]\nmax_skill_chars = -1", "max_skill_chars"),
    ],
)
def test_load_config_rejects_invalid_ai_settings(
    tmp_path: Path, section: str, match: str
) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(section, encoding="utf-8")

    with pytest.raises(ValueError, match=match):
        load_config(config_file)


def test_save_config_persists_model_selection_and_settings(
    tmp_path: Path,
) -> None:
    config = AppConfig(
        data_dir=tmp_path,
        ollama_model='local "model"',
        generation_options={"temperature": 0.3},
        ollama_think=True,
    )

    save_config(config)
    loaded = load_config(config.config_file)

    assert loaded.ollama_model == 'local "model"'
    assert loaded.generation_options == {"temperature": 0.3}
    assert loaded.ollama_think is True


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:11434",
        "http://127.0.0.1:11434",
        "http://[::1]:11434",
    ],
)
def test_app_config_accepts_loopback_ollama_urls(tmp_path: Path, base_url: str) -> None:
    config = AppConfig(data_dir=tmp_path, ollama_base_url=base_url)

    assert config.ollama_base_url == base_url


def test_app_config_rejects_non_loopback_ollama_url(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="loopback"):
        AppConfig(
            data_dir=tmp_path,
            ollama_base_url="https://inference.example.net",
        )
