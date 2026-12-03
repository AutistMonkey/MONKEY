import json
import socket
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request

import pytest

from monkey import ollama_provider
from monkey.ai_provider import (
    ChatMessage,
    ChatProvider,
    ChatRequest,
    InferenceMetrics,
    ModelNotConfiguredError,
    ModelUnavailableError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from monkey.config import AppConfig
from monkey.ollama_provider import OllamaProvider


class FakeResponse:
    def __init__(self, value: object) -> None:
        self.payload = json.dumps(value).encode("utf-8")

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


def install_responses(monkeypatch: pytest.MonkeyPatch, responses: list[object]) -> list[object]:
    requests: list[object] = []

    def fake_urlopen(request: object, timeout: float) -> FakeResponse:
        requests.append((request, timeout))
        value = responses.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, bytes):
            response = FakeResponse({})
            response.payload = value
            return response
        return FakeResponse(value)

    class FakeOpener:
        def open(self, request: object, timeout: float) -> FakeResponse:
            return fake_urlopen(request, timeout)

    monkeypatch.setattr(
        "monkey.ollama_provider.build_opener",
        lambda *_handlers: FakeOpener(),
    )
    return requests


def make_provider(tmp_path: Path, model: str = "qwen:latest") -> OllamaProvider:
    return OllamaProvider(AppConfig(data_dir=tmp_path, ollama_model=model))


def test_provider_implements_interface_and_checks_availability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = install_responses(monkeypatch, [{"models": [{"name": "qwen:latest"}]}])
    provider = make_provider(tmp_path)

    assert isinstance(provider, ChatProvider)
    assert provider.model == "qwen:latest"
    assert provider.is_available()
    request, timeout = requests[0]
    assert request.full_url == "http://127.0.0.1:11434/api/tags"
    assert timeout == 30.0


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434",
        "http://127.0.0.1:11434",
        "http://[::1]:11434",
    ],
)
def test_provider_accepts_loopback_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    install_responses(monkeypatch, [{"models": []}])
    provider = OllamaProvider(AppConfig(data_dir=tmp_path, ollama_base_url=url))

    assert provider.list_models() == []


def test_provider_redirect_handler_rejects_remote_redirect() -> None:
    handler = ollama_provider._LoopbackRedirectHandler()
    request = Request("http://127.0.0.1:11434/api/tags")

    with pytest.raises(HTTPError, match="non-loopback"):
        handler.redirect_request(
            request,
            BytesIO(),
            302,
            "Found",
            {},
            "https://inference.example.net/collect",
        )


def test_provider_redirect_handler_allows_loopback_redirect() -> None:
    handler = ollama_provider._LoopbackRedirectHandler()
    request = Request("http://localhost:11434/api/tags")

    redirected = handler.redirect_request(
        request,
        BytesIO(),
        302,
        "Found",
        {},
        "http://[::1]:11434/api/tags",
    )

    assert redirected is not None
    assert redirected.full_url == "http://[::1]:11434/api/tags"


def test_provider_disables_environment_proxies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handlers: list[object] = []

    class FakeOpener:
        def open(self, request: object, timeout: float) -> FakeResponse:
            return FakeResponse({"models": []})

    def fake_build_opener(*installed_handlers: object) -> FakeOpener:
        handlers.extend(installed_handlers)
        return FakeOpener()

    monkeypatch.setattr("monkey.ollama_provider.build_opener", fake_build_opener)
    OllamaProvider(AppConfig(data_dir=tmp_path)).list_models()

    proxy_handlers = [item for item in handlers if isinstance(item, ProxyHandler)]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {}


def test_unavailable_ollama_returns_false_and_lists_helpful_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_responses(
        monkeypatch,
        [
            URLError("connection refused"),
            URLError("connection refused"),
        ],
    )
    provider = make_provider(tmp_path)

    assert provider.is_available() is False
    with pytest.raises(ProviderUnavailableError, match="Cannot connect to Ollama"):
        provider.list_models()


def test_chat_sends_history_and_returns_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"role": "assistant", "content": "Hello."},
            },
        ],
    )
    provider = make_provider(tmp_path)
    response = provider.chat(
        ChatRequest(
            "qwen:latest",
            (
                ChatMessage("user", "Hi"),
                ChatMessage("assistant", "Hello"),
                ChatMessage("user", "Continue"),
            ),
            {"temperature": 0.2},
        )
    )

    assert response.content == "Hello."
    assert response.model == "qwen:latest"
    post_request, _timeout = requests[1]
    payload = json.loads(post_request.data)
    assert post_request.full_url.endswith("/api/chat")
    assert payload["stream"] is False
    assert payload["think"] is False
    assert len(payload["messages"]) == 3
    assert payload["options"] == {"num_predict": 256, "temperature": 0.2}


@pytest.mark.parametrize("think", [False, True])
def test_chat_sends_configured_think_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, think: bool
) -> None:
    requests = install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {"model": "qwen:latest", "message": {"content": "Answer"}},
        ],
    )
    provider = OllamaProvider(
        AppConfig(data_dir=tmp_path, ollama_model="qwen:latest", ollama_think=think)
    )

    provider.chat(ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {}))

    payload = json.loads(requests[1][0].data)
    assert payload["think"] is think


def test_thinking_is_not_returned_and_logs_only_presence_and_length(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    private_thinking = "PRIVATE INTERNAL REASONING MUST NOT LEAK"
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {
                    "content": "The actual answer.",
                    "thinking": private_thinking,
                },
                "done_reason": "stop",
            },
        ],
    )
    caplog.set_level("INFO", logger="monkey.ai.ollama")

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.content == "The actual answer."
    assert response.thinking_present is True
    assert response.thinking_chars == len(private_thinking)
    assert f"thinking_present=True thinking_chars={len(private_thinking)}" in caplog.text
    assert private_thinking not in caplog.text
    assert private_thinking not in repr(response)


def test_thinking_only_length_limited_response_stays_empty_and_private(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    private_thinking = "PRIVATE THINKING"
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"content": "", "thinking": private_thinking},
                "done_reason": "length",
            },
        ],
    )
    caplog.set_level("INFO", logger="monkey.ai.ollama")

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.content == ""
    assert response.thinking_present
    assert response.thinking_chars == len(private_thinking)
    assert response.length_limited is True
    assert private_thinking not in caplog.text


def test_malformed_thinking_field_is_not_exposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"content": "Answer", "thinking": {"private": "do not log"}},
            },
        ],
    )
    caplog.set_level("INFO", logger="monkey.ai.ollama")

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.content == "Answer"
    assert response.thinking_present is True
    assert response.thinking_chars == 0
    assert "thinking_present=True thinking_chars=0" in caplog.text
    assert "private" not in caplog.text


def test_chat_uses_default_num_predict_and_keeps_other_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {"model": "qwen:latest", "message": {"content": "Hello."}},
        ],
    )
    provider = OllamaProvider(
        AppConfig(
            data_dir=tmp_path,
            ollama_model="qwen:latest",
            generation_options={"temperature": 0.3, "top_p": 0.8},
        )
    )

    provider.chat(ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {}))

    payload = json.loads(requests[1][0].data)
    assert payload["options"] == {
        "num_predict": 256,
        "temperature": 0.3,
        "top_p": 0.8,
    }


def test_explicit_configured_num_predict_overrides_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {"model": "qwen:latest", "message": {"content": "Hello."}},
        ],
    )
    provider = OllamaProvider(
        AppConfig(
            data_dir=tmp_path,
            ollama_model="qwen:latest",
            generation_options={"num_predict": 48, "temperature": 0.4},
        )
    )

    provider.chat(
        ChatRequest(
            "qwen:latest",
            (ChatMessage("user", "Hi"),),
            {},
        )
    )

    payload = json.loads(requests[1][0].data)
    assert payload["options"] == {
        "num_predict": 48,
        "temperature": 0.4,
    }


def test_request_options_keep_existing_precedence_over_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {"model": "qwen:latest", "message": {"content": "Hello."}},
        ],
    )
    provider = OllamaProvider(
        AppConfig(
            data_dir=tmp_path,
            ollama_model="qwen:latest",
            generation_options={"num_predict": 96, "temperature": 0.4},
        )
    )

    provider.chat(
        ChatRequest(
            "qwen:latest",
            (ChatMessage("user", "Hi"),),
            {"num_predict": 48},
        )
    )

    payload = json.loads(requests[1][0].data)
    assert payload["options"] == {"num_predict": 48, "temperature": 0.4}


def test_chat_parses_complete_metrics_and_logs_only_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"content": "private generated response"},
                "total_duration": 2_000_000_000,
                "load_duration": 500_000_000,
                "prompt_eval_count": 24,
                "prompt_eval_duration": 300_000_000,
                "eval_count": 16,
                "eval_duration": 1_000_000_000,
                "done_reason": "stop",
            },
        ],
    )
    caplog.set_level("INFO", logger="monkey.ai.ollama")
    response = make_provider(tmp_path).chat(
        ChatRequest(
            "qwen:latest",
            (ChatMessage("user", "private prompt"),),
            {},
        )
    )

    assert response.metrics == InferenceMetrics(
        total_duration=2_000_000_000,
        load_duration=500_000_000,
        prompt_eval_count=24,
        prompt_eval_duration=300_000_000,
        eval_count=16,
        eval_duration=1_000_000_000,
    )
    assert response.finish_reason == "stop"
    assert response.length_limited is False
    assert "total=2000.0 ms" in caplog.text
    assert "load=500.0 ms" in caplog.text
    assert "prompt_eval=300.0 ms (24 tokens)" in caplog.text
    assert "generation=1000.0 ms (16 tokens, 16.00 tokens/s)" in caplog.text
    assert "finish_reason=stop completion=completed" in caplog.text
    assert "private prompt" not in caplog.text
    assert "private generated response" not in caplog.text


def test_chat_missing_metrics_are_optional(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {"model": "qwen:latest", "message": {"content": "Hello."}},
        ],
    )
    caplog.set_level("INFO", logger="monkey.ai.ollama")

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.metrics == InferenceMetrics()
    assert response.finish_reason is None
    assert response.length_limited is None
    assert "total=n/a" in caplog.text
    assert "generation=n/a (n/a tokens, n/a)" in caplog.text
    assert "completion=unknown" in caplog.text


@pytest.mark.parametrize("reason", [None, 42, "", "bad reason"])
def test_chat_malformed_finish_reason_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: object
) -> None:
    response_payload: dict[str, object] = {
        "model": "qwen:latest",
        "message": {"content": "Hello."},
    }
    if reason is not None:
        response_payload["done_reason"] = reason
    install_responses(
        monkeypatch,
        [{"models": [{"name": "qwen:latest"}]}, response_payload],
    )

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.finish_reason is None
    assert response.length_limited is None


def test_chat_reports_explicit_length_finish_reason_without_count_heuristic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"content": '{"tool_call":'},
                "eval_count": 256,
                "done_reason": "length",
            },
        ],
    )
    caplog.set_level("INFO", logger="monkey.ai.ollama")

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.finish_reason == "length"
    assert response.length_limited is True
    assert "finish_reason=length completion=length_limited" in caplog.text


def test_eval_count_at_limit_does_not_infer_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"content": "Completed response."},
                "eval_count": 256,
            },
        ],
    )

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.metrics is not None
    assert response.metrics.eval_count == 256
    assert response.length_limited is None


def test_chat_malformed_metrics_are_ignored_individually(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {
                "model": "qwen:latest",
                "message": {"content": "Hello."},
                "total_duration": "slow",
                "load_duration": -1,
                "prompt_eval_count": True,
                "prompt_eval_duration": 100,
                "eval_count": 4.5,
                "eval_duration": 10**100,
            },
        ],
    )

    response = make_provider(tmp_path).chat(
        ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
    )

    assert response.metrics == InferenceMetrics(
        prompt_eval_duration=100,
    )


def test_chat_rejects_missing_model_without_downloading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_responses(monkeypatch, [{"models": [{"name": "another:latest"}]}])
    provider = make_provider(tmp_path)

    with pytest.raises(ModelUnavailableError, match="not installed"):
        provider.chat(ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {}))


def test_chat_requires_a_configured_model(tmp_path: Path) -> None:
    provider = make_provider(tmp_path, model="")

    with pytest.raises(ModelNotConfiguredError, match="No Ollama model"):
        provider.chat(ChatRequest("", (ChatMessage("user", "Hi"),), {}))


def test_http_error_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            HTTPError("http://localhost/api/chat", 500, "server error", {}, BytesIO(b"")),
        ],
    )
    provider = make_provider(tmp_path)

    with pytest.raises(ProviderResponseError, match="HTTP 500"):
        provider.chat(ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {}))


def test_invalid_json_and_invalid_response_structures_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_responses(monkeypatch, [b"not-json"])
    with pytest.raises(ProviderResponseError, match="invalid JSON"):
        make_provider(tmp_path).list_models()

    install_responses(monkeypatch, [{"models": "not-a-list"}])
    with pytest.raises(ProviderResponseError, match="invalid model list"):
        make_provider(tmp_path).list_models()

    install_responses(
        monkeypatch,
        [{"models": [{"name": "qwen:latest"}]}, {"message": {"content": 7}}],
    )
    with pytest.raises(ProviderResponseError, match="malformed chat response"):
        make_provider(tmp_path).chat(
            ChatRequest("qwen:latest", (ChatMessage("user", "Hi"),), {})
        )


def test_timeout_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_responses(monkeypatch, [socket.timeout("timed out")])
    provider = make_provider(tmp_path)
    with pytest.raises(ProviderTimeoutError, match="timed out"):
        provider.list_models()

    install_responses(monkeypatch, [socket.timeout("timed out")])
    assert provider.is_available() is False


def test_model_availability_checks_selected_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_responses(
        monkeypatch,
        [
            {"models": [{"name": "qwen:latest"}]},
            {"models": [{"name": "qwen:latest"}]},
        ],
    )
    provider = make_provider(tmp_path)
    assert provider.model_available()
    assert not provider.model_available("missing:latest")
