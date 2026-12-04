import sqlite3
from pathlib import Path

import pytest

from monkey.ai_provider import ChatRequest, ChatResponse
from monkey.app import _create_module_registry, run_cli
from monkey.config import AppConfig
from monkey.module_registry import ModuleLifecycleState
from monkey.skill_manager import SkillManager


def create_cli_skill(directory: Path, permissions: str = "[]") -> Path:
    directory.mkdir(parents=True)
    (directory / "manifest.toml").write_text(
        "\n".join(
            [
                'id = "cli_skill"',
                'name = "CLI Skill"',
                'version = "1.0.0"',
                'description = "A CLI test skill."',
                f"permissions = {permissions}",
                "capabilities = []",
            ]
        ),
        encoding="utf-8",
    )
    (directory / "SKILL.md").write_text("# CLI Skill\nInstructions.\n", encoding="utf-8")
    return directory


def test_cli_handles_help_status_and_exit(tmp_path: Path) -> None:
    commands = iter(["help", "status", "exit"])
    output: list[str] = []

    exit_code = run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    )

    assert exit_code == 0
    assert any("Commands: help, status, exit" in line for line in output)
    assert any(str(tmp_path) in line for line in output)


def test_cli_exits_cleanly_on_eof(tmp_path: Path) -> None:
    output: list[str] = []

    def end_input(_prompt: str) -> str:
        raise EOFError

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=end_input,
        output_fn=output.append,
    ) == 0
    assert output[-1] == ""


def test_cli_skill_list_show_enable_and_disable(tmp_path: Path) -> None:
    commands = iter(
        [
            "skills list",
            "skills show system_information",
            "skills enable system_information",
            "skills disable system_information",
            "exit",
        ]
    )
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any("system_information - System Information" in line for line in output)
    assert any("Instructions:" == line for line in output)
    assert any("Skill 'system_information' is now enabled." == line for line in output)
    assert any("Skill 'system_information' is now disabled." == line for line in output)


def test_cli_prompts_before_enabling_permission_request(tmp_path: Path) -> None:
    manager = SkillManager(tmp_path)
    source = create_cli_skill(
        tmp_path / "source", permissions='["system_info.read"]'
    )
    manager.install_skill(source)
    commands = iter(["skills enable cli_skill", "yes", "exit"])
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any("Explicit approval is required." in line for line in output)
    assert any("Skill 'cli_skill' is now enabled." == line for line in output)


def test_cli_module_list_show_enable_disable_and_unknown_id(
    tmp_path: Path,
) -> None:
    commands = iter(
        [
            "help",
            "modules list",
            "modules show mock_hardware_monitor",
            "modules enable mock_hardware_monitor",
            "modules show mock_hardware_monitor",
            "modules disable mock_hardware_monitor",
            "modules enable missing_module",
            "quit",
        ]
    )
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any("modules list|show|enable|disable" in line for line in output)
    assert any("mock_hardware_monitor - Mock Hardware Monitor" in line for line in output)
    assert any("Lifecycle: DISCOVERED" == line for line in output)
    assert any("Health: healthy" == line for line in output)
    assert any(
        "Module 'mock_hardware_monitor' is active." == line for line in output
    )
    assert any(
        "Module 'mock_hardware_monitor' is disabled." == line for line in output
    )
    assert any("Module error: Module 'missing_module' is not registered." == line for line in output)


def test_jobhunter_is_registered_inactive_until_explicitly_enabled(
    tmp_path: Path,
) -> None:
    config = AppConfig(data_dir=tmp_path)
    registry = _create_module_registry(config)
    status = registry.get_status("jobhunter", check_health=False)

    assert status.state is ModuleLifecycleState.DISCOVERED
    assert not status.enabled
    assert not (tmp_path / "jobhunter").exists()

    enabled = registry.enable_module("jobhunter")

    assert enabled.state is ModuleLifecycleState.ACTIVE
    assert (tmp_path / "jobhunter" / "candidate_profile.md").is_file()
    assert (tmp_path / "jobhunter" / "jobhunter.sqlite3").is_file()

    registry.disable_module("jobhunter")


@pytest.mark.parametrize(
    ("answer", "expected_import_count"),
    [("n", 0), ("yes", 1)],
)
def test_jobhunter_cli_profile_import_requires_explicit_confirmation(
    tmp_path: Path,
    answer: str,
    expected_import_count: int,
) -> None:
    commands = iter(
        [
            "modules enable jobhunter",
            "jobhunter profile import",
            answer,
            "exit",
        ]
    )
    output: list[str] = []
    prompts: list[str] = []

    def input_fn(prompt: str) -> str:
        prompts.append(prompt)
        response = next(commands)
        if prompt == "monkey> " and response == "jobhunter profile import":
            (tmp_path / "jobhunter" / "candidate_profile.md").write_text(
                "# Candidate Profile\n\n"
                "## Personal Information\n"
                "- **Full name:** Example Candidate\n",
                encoding="utf-8",
            )
        return response

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=input_fn,
        output_fn=output.append,
    ) == 0

    assert any("Candidate profile import preview" in line for line in output)
    assert any(
        "Import this profile snapshot into the local database? [y/N] " == prompt
        for prompt in prompts
    )
    database_path = tmp_path / "jobhunter" / "jobhunter.sqlite3"
    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM profile_imports"
        ).fetchone()[0] == expected_import_count
    if answer == "n":
        assert any("database was not changed" in line for line in output)
    else:
        assert any("Profile imported as version" in line for line in output)


def test_jobhunter_jobs_cli_crud_search_and_persistence(
    tmp_path: Path,
) -> None:
    commands = iter(
        [
            "modules enable jobhunter",
            (
                'jobhunter jobs add --title "Senior Data Engineer" '
                '--employer "Example Corp" --location "New York" '
                '--country "United States" '
                '--url "https://Jobs.Example/Posting/42" '
                '--description "Build ETL pipelines.\nUse Python and SQL." '
                '--posted-at 2026-12-01 --deadline 2026-12-31'
            ),
            "jobhunter jobs list",
            "jobhunter jobs search Python",
            "jobhunter jobs show 1",
            'jobhunter jobs update 1 --title "Principal Data Engineer" '
            "--location none",
            "jobhunter jobs show 1",
            "exit",
        ]
    )
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    combined = "\n".join(output)
    assert "Job added with ID 1." in combined
    assert "Senior Data Engineer" in combined
    assert "Example Corp" in combined
    assert "https://Jobs.Example/Posting/42" in combined
    assert "Build ETL pipelines.\nUse Python and SQL." in combined
    assert "1 saved job(s):" in combined
    assert "Job 1 updated." in combined
    assert "Principal Data Engineer" in combined
    assert "Location: (none)" in combined

    with sqlite3.connect(tmp_path / "jobhunter" / "jobhunter.sqlite3") as connection:
        row = connection.execute(
            """
            SELECT title, employer, location, country, url, description,
                   posted_at, deadline
            FROM jobs WHERE job_id = 1
            """
        ).fetchone()
    assert row == (
        "Principal Data Engineer",
        "Example Corp",
        None,
        "United States",
        "https://Jobs.Example/Posting/42",
        "Build ETL pipelines.\nUse Python and SQL.",
        "2026-12-01",
        "2026-12-31",
    )


def test_jobhunter_jobs_cli_requires_active_module(tmp_path: Path) -> None:
    output: list[str] = []
    commands = iter(["jobhunter jobs list", "exit"])

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any("JobHunter is inactive." in line for line in output)
    assert not (tmp_path / "jobhunter").exists()


def test_jobhunter_jobs_without_action_displays_usage(
    tmp_path: Path,
) -> None:
    commands = iter(["jobhunter jobs", "exit"])
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any(line.startswith("Usage: jobhunter jobs add") for line in output)


def test_jobhunter_jobs_cli_rejects_commands_after_module_is_disabled(
    tmp_path: Path,
) -> None:
    commands = iter(
        [
            "modules enable jobhunter",
            "modules disable jobhunter",
            "jobhunter jobs list",
            "exit",
        ]
    )
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any("JobHunter is inactive." in line for line in output)
    assert any("Module 'jobhunter' is disabled." in line for line in output)


def test_jobhunter_jobs_cli_reports_validation_and_missing_record(
    tmp_path: Path,
) -> None:
    commands = iter(
        [
            "modules enable jobhunter",
            'jobhunter jobs add --title "" --employer Example',
            "jobhunter jobs show 99",
            "jobhunter jobs search '   '",
            "jobhunter jobs update 99 --title Missing",
            "exit",
        ]
    )
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert any("JobHunter jobs error:" in line for line in output)
    assert any("No saved job found with ID 99." in line for line in output)
    assert not any("Traceback" in line for line in output)
    with sqlite3.connect(tmp_path / "jobhunter" / "jobhunter.sqlite3") as connection:
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_cli_model_configuration_and_ollama_listing(
    tmp_path: Path, monkeypatch: object
) -> None:
    config = AppConfig(data_dir=tmp_path)
    calls: list[tuple[str, float]] = []

    class Response:
        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"models":[{"name":"qwen-local:latest"}]}'

    def fake_open(request: object, timeout: float) -> Response:
        calls.append((request.full_url, timeout))
        return Response()

    class FakeOpener:
        def open(self, request: object, timeout: float) -> Response:
            return fake_open(request, timeout)

    monkeypatch.setattr(
        "monkey.ollama_provider.build_opener",
        lambda *_handlers: FakeOpener(),
    )
    commands = iter(
        [
            "ollama status",
            "ollama models",
            "model set Qwen3:8B-Q4_K_M",
            "model show",
            "exit",
        ]
    )
    output: list[str] = []

    assert run_cli(
        config,
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
    ) == 0

    assert "Ollama is available at http://127.0.0.1:11434." in output
    assert "qwen-local:latest" in output
    assert "Configured model 'Qwen3:8B-Q4_K_M'." in "\n".join(output)
    assert "Qwen3:8B-Q4_K_M" in (tmp_path / "config.toml").read_text(
        encoding="utf-8"
    )
    assert len(calls) == 2


def test_cli_chat_uses_session_and_supports_clear_and_back(tmp_path: Path) -> None:
    class FakeProvider:
        model = "qwen-local:latest"

        def __init__(self, _config: AppConfig) -> None:
            self.calls = 0
            self.requests: list[ChatRequest] = []

        def is_available(self) -> bool:
            return True

        def list_models(self) -> list[str]:
            return [self.model]

        def chat(self, request: ChatRequest) -> ChatResponse:
            self.requests.append(request)
            self.calls += 1
            return ChatResponse(self.model, f"reply-{self.calls}")

    commands = iter(
        ["chat", "Hello MONKEY", "", "Second message", ":clear", "After clear", ":back", "exit"]
    )
    output: list[str] = []
    providers: list[FakeProvider] = []

    def factory(config: AppConfig) -> FakeProvider:
        provider = FakeProvider(config)
        providers.append(provider)
        return provider

    assert run_cli(
        AppConfig(data_dir=tmp_path, ollama_model="qwen-local:latest"),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
        provider_factory=factory,
    ) == 0

    assert "Enter a message, or use :back to return." in output
    assert "Conversation history cleared." in output
    assert len(providers[0].requests) == 3
    assert [message.content for message in providers[0].requests[1].messages][-3:] == [
        "Hello MONKEY",
        "reply-1",
        "Second message",
    ]
    assert providers[0].requests[2].messages[-1].content == "After clear"
    assert providers[0].requests[2].messages[-2].role == "user"


def test_cli_approval_prompt_shows_operation_and_exact_arguments(
    tmp_path: Path,
) -> None:
    class FakeProvider:
        model = "qwen-local:latest"

        def __init__(self, _config: AppConfig) -> None:
            self.calls = 0

        def is_available(self) -> bool:
            return True

        def list_models(self) -> list[str]:
            return [self.model]

        def chat(self, _request: ChatRequest) -> ChatResponse:
            self.calls += 1
            if self.calls == 1:
                return ChatResponse(
                    self.model,
                    '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
                    '"arguments":{}}}',
                )
            return ChatResponse(self.model, "These readings are simulated.")

    commands = iter(["modules enable mock_hardware_monitor", "chat", "Read", "y", ":back", "exit"])
    prompts: list[str] = []
    output: list[str] = []

    def input_fn(prompt: str) -> str:
        prompts.append(prompt)
        return next(commands)

    assert run_cli(
        AppConfig(data_dir=tmp_path, ollama_model="qwen-local:latest"),
        input_fn=input_fn,
        output_fn=output.append,
        provider_factory=FakeProvider,
    ) == 0

    approval_prompt = next(prompt for prompt in prompts if "Approve operation?" in prompt)
    assert "Module: mock_hardware_monitor" in approval_prompt
    assert "Operation: mock_hardware_monitor.read_mock_metrics" in approval_prompt
    assert "Description: Read simulated CPU/GPU metrics; does not access sensors." in approval_prompt
    assert "Arguments: {}" in approval_prompt
    assert "[y/N]" in approval_prompt
    assert any("These readings are simulated." in line for line in output)


@pytest.mark.parametrize(("answer", "expected_jobs", "expected_calls"), [
    ("n", 0, 1),
    ("yes", 1, 2),
])
def test_cli_jobhunter_tool_schema_and_approval(
    tmp_path: Path,
    answer: str,
    expected_jobs: int,
    expected_calls: int,
) -> None:
    class FakeProvider:
        model = "qwen-local:latest"

        def __init__(self, _config: AppConfig) -> None:
            self.calls = 0
            self.requests: list[ChatRequest] = []

        def is_available(self) -> bool:
            return True

        def list_models(self) -> list[str]:
            return [self.model]

        def chat(self, request: ChatRequest) -> ChatResponse:
            self.calls += 1
            self.requests.append(request)
            if self.calls == 1:
                return ChatResponse(
                    self.model,
                    '{"tool_call":{"operation":"jobhunter.add_job",'
                    '"arguments":{"title":"CaseSensitive Engineer",'
                    '"employer":"Example Corp","description":"Role details"}}}',
                )
            return ChatResponse(self.model, "The posting was saved.")

    commands = iter(
        [
            "modules enable jobhunter",
            "chat",
            "Please save this job",
            answer,
            ":back",
            "exit",
        ]
    )
    prompts: list[str] = []
    output: list[str] = []
    providers: list[FakeProvider] = []

    def factory(config: AppConfig) -> FakeProvider:
        provider = FakeProvider(config)
        providers.append(provider)
        return provider

    def input_fn(prompt: str) -> str:
        prompts.append(prompt)
        return next(commands)

    assert run_cli(
        AppConfig(data_dir=tmp_path, ollama_model="qwen-local:latest"),
        input_fn=input_fn,
        output_fn=output.append,
        provider_factory=factory,
    ) == 0

    request_context = "\n".join(
        message.content for message in providers[0].requests[0].messages
    )
    assert "jobhunter.add_job" in request_context
    assert "jobhunter.list_jobs" in request_context
    assert "jobhunter.get_job" in request_context
    assert "jobhunter.update_job" in request_context
    assert '"additionalProperties":false' in request_context
    assert '"source_job_id"' in request_context
    assert '"job_id"' in request_context
    approval_prompt = next(
        prompt for prompt in prompts if "Approve operation?" in prompt
    )
    assert "Operation: jobhunter.add_job" in approval_prompt
    assert "CaseSensitive Engineer" in approval_prompt
    assert providers[0].calls == expected_calls

    with sqlite3.connect(tmp_path / "jobhunter" / "jobhunter.sqlite3") as connection:
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == expected_jobs
        if expected_jobs:
            assert connection.execute(
                "SELECT title, description FROM jobs"
            ).fetchone() == ("CaseSensitive Engineer", "Role details")
    if answer == "n":
        assert any(
            "Operation cancelled. Nothing was executed." in line
            for line in output
        )
    else:
        assert any("The posting was saved." in line for line in output)


def test_cli_chat_reports_unavailable_provider_without_breaking_commands(
    tmp_path: Path,
) -> None:
    commands = iter(["chat", "status", "exit"])
    output: list[str] = []

    class OfflineProvider:
        model = "qwen-local:latest"

        def __init__(self, _config: AppConfig) -> None:
            pass

        def is_available(self) -> bool:
            return False

        def list_models(self) -> list[str]:
            raise ConnectionError("Ollama offline")

        def chat(self, _request: ChatRequest) -> ChatResponse:
            raise AssertionError("Chat should not start while offline.")

    assert run_cli(
        AppConfig(data_dir=tmp_path, ollama_model="qwen-local:latest"),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
        provider_factory=OfflineProvider,
    ) == 0

    assert any("Chat unavailable:" in line for line in output)
    assert any("MONKEY is running." in line for line in output)


def test_cli_chat_continues_when_module_registry_is_unavailable(
    tmp_path: Path, monkeypatch: object
) -> None:
    class FakeProvider:
        model = "qwen-local:latest"

        def __init__(self, _config: AppConfig) -> None:
            pass

        def is_available(self) -> bool:
            return True

        def list_models(self) -> list[str]:
            return [self.model]

        def chat(self, request: ChatRequest) -> ChatResponse:
            return ChatResponse(self.model, "Still available")

    def fail_registry(_config: AppConfig) -> None:
        raise OSError("module state unavailable")

    monkeypatch.setattr("monkey.app._create_module_registry", fail_registry)
    commands = iter(["chat", "Hello", ":back", "exit"])
    output: list[str] = []

    assert run_cli(
        AppConfig(data_dir=tmp_path, ollama_model="qwen-local:latest"),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
        provider_factory=FakeProvider,
    ) == 0

    assert any("Warning: module context unavailable:" in line for line in output)
    assert "MONKEY> Still available" in output


def test_cli_chat_history_does_not_leak_between_chat_sessions(
    tmp_path: Path,
) -> None:
    class FakeProvider:
        model = "qwen-local:latest"

        def __init__(self, _config: AppConfig) -> None:
            self.requests: list[ChatRequest] = []

        def is_available(self) -> bool:
            return True

        def list_models(self) -> list[str]:
            return [self.model]

        def chat(self, request: ChatRequest) -> ChatResponse:
            self.requests.append(request)
            return ChatResponse(self.model, "reply")

    commands = iter(["chat", "first secret", ":back", "chat", "second turn", ":back", "exit"])
    providers: list[FakeProvider] = []
    output: list[str] = []

    def factory(config: AppConfig) -> FakeProvider:
        provider = FakeProvider(config)
        providers.append(provider)
        return provider

    assert run_cli(
        AppConfig(data_dir=tmp_path, ollama_model="qwen-local:latest"),
        input_fn=lambda _prompt: next(commands),
        output_fn=output.append,
        provider_factory=factory,
    ) == 0

    assert len(providers) == 2
    assert providers[0].requests[0].messages[-1].content == "first secret"
    assert [
        message.content for message in providers[1].requests[0].messages
    ][-1] == "second turn"
    assert all(
        message.content != "first secret"
        for message in providers[1].requests[0].messages
    )
