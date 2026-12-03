from pathlib import Path

import pytest

from monkey.ai_context import BuiltContext
from monkey.ai_provider import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    ProviderUnavailableError,
)
from monkey.conversation import ConversationHistory, ConversationService
from monkey.module_registry import ModuleRegistry
from monkey.modules.mock_hardware_monitor import MockHardwareMonitor
from monkey.tooling import ToolCatalog, ToolExecutor, ToolSelector, mock_hardware_operations


class FakeProvider:
    model = "local-test"

    def __init__(self, responses: list[ChatResponse | Exception]) -> None:
        self.responses = list(responses)
        self.requests: list[ChatRequest] = []

    def is_available(self) -> bool:
        return True

    def list_models(self) -> list[str]:
        return [self.model]

    def chat(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def context() -> BuiltContext:
    return BuiltContext((ChatMessage("system", "Policy"),), ())


def test_conversation_keeps_history_across_exchanges() -> None:
    provider = FakeProvider(
        [
            ChatResponse("local-test", "Hello."),
            ChatResponse("local-test", "You said hi."),
        ]
    )
    conversation = ConversationService(provider)

    assert conversation.send("Hi", context()).text == "Hello."
    assert conversation.send("What did I say?", context()).text == "You said hi."
    assert [message.content for message in provider.requests[1].messages] == [
        "Policy",
        "Hi",
        "Hello.",
        "What did I say?",
    ]
    assert [message.role for message in conversation.history.messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_clear_conversation_removes_session_history() -> None:
    provider = FakeProvider(
        [ChatResponse("local-test", "First."), ChatResponse("local-test", "After clear.")]
    )
    history = ConversationHistory()
    conversation = ConversationService(provider, history)
    conversation.send("First", context())
    history.clear()

    conversation.send("Second", context())

    assert len(provider.requests[1].messages) == 2
    assert provider.requests[1].messages[-1].content == "Second"


def test_empty_input_does_not_call_provider() -> None:
    provider = FakeProvider([])
    conversation = ConversationService(provider)

    assert conversation.send("  ", context()).text == ""
    assert provider.requests == []


def test_provider_failure_is_reported_without_committing_message() -> None:
    provider = FakeProvider(
        [ProviderUnavailableError("connection failed with token=super-secret")]
    )
    conversation = ConversationService(provider)

    result = conversation.send("Hello", context())

    assert "could not get a response" in result.text
    assert "super-secret" not in result.text
    assert conversation.history.messages == []


@pytest.mark.parametrize("content", ["", " \t\n "])
def test_empty_initial_response_gets_visible_fallback(
    content: str, caplog: pytest.LogCaptureFixture
) -> None:
    provider = FakeProvider([ChatResponse("local-test", content)])
    selector = ToolSelector(ToolCatalog(None, mock_hardware_operations()))
    conversation = ConversationService(provider, selector=selector)
    caplog.set_level("INFO", logger="monkey.ai.tools")

    result = conversation.send("Hello", context())

    assert result.text == "The model returned an empty response. Please try again."
    assert result.text.strip()
    assert len(provider.requests) == 1
    assert "outcome=EMPTY_RESPONSE" in caplog.text


@pytest.mark.parametrize(
    ("content", "outcome"),
    [
        ("{", "MALFORMED_JSON"),
        ('{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",', "MALFORMED_JSON"),
        ("Hello, how can I help?", "NO_TOOL"),
    ],
)
def test_non_tool_and_malformed_outputs_are_not_executed(
    tmp_path: Path,
    content: str,
    outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider([ChatResponse("local-test", content)])
    catalog = ToolCatalog(registry, mock_hardware_operations())
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, lambda _selection: True),
    )
    caplog.set_level("INFO", logger="monkey.ai.tools")

    result = service.send("modules list", context())

    assert result.text == content
    assert len(provider.requests) == 1
    assert f"outcome={outcome}" in caplog.text


def test_invalid_tool_call_is_reported_without_exposing_selector_details(
    tmp_path: Path,
) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider(
        [ChatResponse("local-test", '{"tool_call":{"operation":"unknown.op","arguments":{}}}')]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, lambda _selection: True),
    )

    result = service.send("Do something", context())

    assert result.text == "I rejected the model's tool request."
    assert "unknown.op" not in result.text
    assert len(provider.requests) == 1


def test_one_safe_tool_call_is_executed_and_followed_by_model_response(
    tmp_path: Path,
) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider(
        [
            ChatResponse(
                "local-test",
                '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
                '"arguments":{}}}',
            ),
            ChatResponse("local-test", "The simulated GPU temperature is 42 C."),
        ]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, lambda _selection: True),
    )

    result = service.send("Check simulated readings", context())

    assert result.text == "The simulated GPU temperature is 42 C."
    assert result.tool_result is not None and result.tool_result.success
    assert len(provider.requests) == 2
    assert "Do not request another operation." in provider.requests[1].messages[-1].content


def test_second_model_tool_request_is_not_executed(tmp_path: Path) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    registry.enable_module("mock_hardware_monitor")
    first_call = (
        '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
        '"arguments":{}}}'
    )
    provider = FakeProvider(
        [
            ChatResponse("local-test", first_call),
            ChatResponse("local-test", first_call),
        ]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, lambda _selection: True),
    )

    result = service.send("Read", context())

    assert "only one operation" in result.text


def test_empty_post_tool_response_gets_visible_fallback(tmp_path: Path) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider(
        [
            ChatResponse(
                "local-test",
                '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
                '"arguments":{}}}',
            ),
            ChatResponse("local-test", " \n\t "),
        ]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, lambda _selection: True),
    )

    result = service.send("Read metrics", context())

    assert "model returned an empty response" in result.text
    assert "operation succeeded" in result.text
    assert result.tool_result is not None and result.tool_result.success
    assert len(provider.requests) == 2


def test_unrelated_model_tool_proposal_requires_user_approval(
    tmp_path: Path,
) -> None:
    class SpyMonitor(MockHardwareMonitor):
        calls = 0

        def read_mock_metrics(self) -> dict[str, float]:
            self.calls += 1
            return super().read_mock_metrics()

    monitor = SpyMonitor()
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([monitor])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider(
        [
            ChatResponse(
                "local-test",
                '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
                '"arguments":{}}}',
            ),
            ChatResponse("local-test", "The operation was not approved."),
        ]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, lambda _selection: False),
    )

    result = service.send("modules list", context())

    assert monitor.calls == 0
    assert result.tool_result is None
    assert result.text == "Operation cancelled. Nothing was executed."
    assert len(provider.requests) == 1


@pytest.mark.parametrize("approved", [False, None])
def test_approval_rejection_or_unavailability_stops_before_execution_and_follow_up(
    tmp_path: Path,
    approved: bool | None,
) -> None:
    class SpyMonitor(MockHardwareMonitor):
        calls = 0

        def read_mock_metrics(self) -> dict[str, float]:
            self.calls += 1
            return super().read_mock_metrics()

    monitor = SpyMonitor()
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([monitor])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider(
        [
            ChatResponse(
                "local-test",
                '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
                '"arguments":{}}}',
            ),
            ChatResponse("local-test", "This response must not be requested."),
        ]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())
    approval_calls: list[str] = []
    callback = (
        None
        if approved is None
        else lambda selection: approval_calls.append(selection.operation.operation)
        or approved
    )
    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, callback),
    )

    result = service.send("Read metrics", context())

    assert result.text == "Operation cancelled. Nothing was executed."
    assert result.tool_result is None
    assert monitor.calls == 0
    assert len(provider.requests) == 1
    assert approval_calls == (
        [] if approved is None else ["mock_hardware_monitor.read_mock_metrics"]
    )


def test_approval_callback_error_fails_closed_without_follow_up(
    tmp_path: Path,
) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    registry.enable_module("mock_hardware_monitor")
    provider = FakeProvider(
        [
            ChatResponse(
                "local-test",
                '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
                '"arguments":{}}}',
            ),
        ]
    )
    catalog = ToolCatalog(registry, mock_hardware_operations())

    def fail_approval(_selection: object) -> bool:
        raise RuntimeError("approval input unavailable")

    service = ConversationService(
        provider,
        selector=ToolSelector(catalog),
        executor=ToolExecutor(catalog, fail_approval),
    )

    result = service.send("Read metrics", context())

    assert result.text == "Operation cancelled. Nothing was executed."
    assert result.tool_result is None
    assert len(provider.requests) == 1
