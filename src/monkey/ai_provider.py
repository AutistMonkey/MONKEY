"""Provider-independent chat contracts for local MONKEY inference."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ChatMessage:
    """One role-tagged conversational message."""

    role: str
    content: str


@dataclass(frozen=True)
class ChatRequest:
    """A provider-independent chat request."""

    model: str
    messages: tuple[ChatMessage, ...]
    options: dict[str, int | float]


@dataclass(frozen=True)
class InferenceMetrics:
    """Optional provider-reported generation timing and token counts."""

    total_duration: int | None = None
    load_duration: int | None = None
    prompt_eval_count: int | None = None
    prompt_eval_duration: int | None = None
    eval_count: int | None = None
    eval_duration: int | None = None


@dataclass(frozen=True)
class ChatResponse:
    """A provider-independent generated response."""

    model: str
    content: str
    metrics: InferenceMetrics | None = None
    finish_reason: str | None = None
    length_limited: bool | None = None
    thinking_present: bool = False
    thinking_chars: int = 0


class InferenceError(Exception):
    """Base error for provider availability and inference failures."""


class ProviderUnavailableError(InferenceError):
    """The configured inference service cannot be reached."""


class ModelNotConfiguredError(InferenceError):
    """No model has been configured."""


class ModelUnavailableError(InferenceError):
    """The selected model is not present in the local inference service."""


class ProviderResponseError(InferenceError):
    """The provider returned an error or malformed response."""


class ProviderTimeoutError(InferenceError):
    """The provider did not respond before the configured timeout."""


@runtime_checkable
class ChatProvider(Protocol):
    """Small boundary that lets the Core depend on behavior, not Ollama."""

    @property
    def model(self) -> str: ...

    def is_available(self) -> bool: ...

    def list_models(self) -> list[str]: ...

    def chat(self, request: ChatRequest) -> ChatResponse: ...
