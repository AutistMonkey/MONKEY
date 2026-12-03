"""Standard-library HTTP adapter for a locally running Ollama server."""

from __future__ import annotations

import json
import logging
import socket
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from monkey.ai_provider import (
    ChatRequest,
    ChatResponse,
    InferenceMetrics,
    ModelNotConfiguredError,
    ModelUnavailableError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from monkey.config import AppConfig, validate_ollama_base_url

_LOGGER = logging.getLogger("monkey.ai.ollama")
_OLLAMA_DEFAULT_NUM_PREDICT = 256
_MAX_METRIC_VALUE = (1 << 63) - 1
_METRIC_FIELDS = (
    "total_duration",
    "load_duration",
    "prompt_eval_count",
    "prompt_eval_duration",
    "eval_count",
    "eval_duration",
)


class _LoopbackRedirectHandler(HTTPRedirectHandler):
    """Allow redirects only when their destination remains loopback-local."""

    def redirect_request(
        self,
        request: Request,
        response: object,
        code: int,
        message: str,
        headers: object,
        new_url: str,
    ) -> Request | None:
        try:
            validate_ollama_base_url(new_url)
        except ValueError as error:
            raise HTTPError(
                new_url,
                code,
                "Refusing redirect to a non-loopback Ollama endpoint.",
                headers,
                response,
            ) from error
        return super().redirect_request(
            request, response, code, message, headers, new_url
        )


class OllamaProvider:
    """Communicate with Ollama's local tags and non-streaming chat endpoints."""

    def __init__(self, config: AppConfig) -> None:
        self._base_url = validate_ollama_base_url(config.ollama_base_url)
        self._model = config.ollama_model.strip()
        self._timeout = config.ollama_timeout
        self._options = dict(config.generation_options)
        self._think = config.ollama_think

    @property
    def model(self) -> str:
        """Return the configured model identifier."""
        return self._model

    def is_available(self) -> bool:
        """Return whether the Ollama tags endpoint responds successfully."""
        try:
            self.list_models()
        except (ProviderUnavailableError, ProviderTimeoutError):
            return False
        return True

    def list_models(self) -> list[str]:
        """Return model names currently installed in Ollama."""
        data = self._request("GET", "/api/tags")
        models = data.get("models")
        if not isinstance(models, list):
            raise ProviderResponseError("Ollama returned an invalid model list.")
        names: list[str] = []
        for item in models:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ProviderResponseError("Ollama returned a malformed model entry.")
            names.append(item["name"])
        return names

    def model_available(self, model: str | None = None) -> bool:
        """Check whether the selected or explicitly supplied model is installed."""
        selected = (model or self._model).strip()
        if not selected:
            raise ModelNotConfiguredError(
                "No Ollama model is configured. Set one with 'model set <name>'."
            )
        return selected in self.list_models()

    def chat(self, request: ChatRequest) -> ChatResponse:
        """Send a non-streaming chat request and validate Ollama's response."""
        model = request.model.strip()
        if not model:
            raise ModelNotConfiguredError(
                "No Ollama model is configured. Set one with 'model set <name>'."
            )
        try:
            installed_models = self.list_models()
        except ProviderUnavailableError:
            raise
        if model not in installed_models:
            raise ModelUnavailableError(
                f"Ollama model '{model}' is not installed. Use 'ollama models' "
                "to list local models; MONKEY will not download models automatically."
            )
        payload = {
            "model": model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "stream": False,
            "think": self._think,
            "options": {
                "num_predict": _OLLAMA_DEFAULT_NUM_PREDICT,
                **self._options,
                **request.options,
            },
        }
        data = self._request("POST", "/api/chat", payload)
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        thinking_present = isinstance(message, dict) and "thinking" in message
        thinking = message.get("thinking") if isinstance(message, dict) else None
        thinking_chars = len(thinking) if isinstance(thinking, str) else 0
        returned_model = data.get("model", model)
        if not isinstance(content, str) or not isinstance(returned_model, str):
            raise ProviderResponseError("Ollama returned a malformed chat response.")
        metrics = self._parse_metrics(data)
        finish_reason, length_limited = self._parse_finish_reason(data)
        self._log_metrics(
            metrics,
            finish_reason,
            length_limited,
            thinking_present,
            thinking_chars,
        )
        return ChatResponse(
            model=returned_model,
            content=content,
            metrics=metrics,
            finish_reason=finish_reason,
            length_limited=length_limited,
            thinking_present=thinking_present,
            thinking_chars=thinking_chars,
        )

    @staticmethod
    def _parse_finish_reason(data: dict[str, object]) -> tuple[str | None, bool | None]:
        """Parse Ollama's optional done_reason without inferring from token counts."""
        reason = data.get("done_reason")
        if not isinstance(reason, str) or not reason or len(reason) > 64:
            return None, None
        if not reason.isascii() or not all(
            char.isalnum() or char in "_-" for char in reason
        ):
            return None, None
        normalized = reason.casefold()
        if normalized in {"length", "max_tokens", "max_token"}:
            return reason, True
        if normalized in {"stop", "eos", "end_turn", "completed"}:
            return reason, False
        return reason, None

    @staticmethod
    def _parse_metrics(data: dict[str, object]) -> InferenceMetrics:
        """Parse optional non-negative integer Ollama metrics independently."""
        values: dict[str, int | None] = {}
        for field in _METRIC_FIELDS:
            value = data.get(field)
            values[field] = (
                value
                if isinstance(value, int)
                and not isinstance(value, bool)
                and 0 <= value <= _MAX_METRIC_VALUE
                else None
            )
        return InferenceMetrics(**values)

    @staticmethod
    def _log_metrics(
        metrics: InferenceMetrics,
        finish_reason: str | None,
        length_limited: bool | None,
        thinking_present: bool,
        thinking_chars: int,
    ) -> None:
        """Log timing/count diagnostics only; never log inference content."""
        def duration_ms(value: int | None) -> str:
            return "n/a" if value is None else f"{value / 1_000_000:.1f} ms"

        def count(value: int | None) -> str:
            return "n/a" if value is None else str(value)

        rate = (
            "n/a"
            if not metrics.eval_duration
            or metrics.eval_count is None
            else f"{metrics.eval_count * 1_000_000_000 / metrics.eval_duration:.2f} tokens/s"
        )
        completion = (
            "length_limited"
            if length_limited is True
            else "completed"
            if length_limited is False
            else "unknown"
        )
        _LOGGER.info(
            "Ollama inference metrics: total=%s load=%s prompt_eval=%s (%s tokens) "
            "generation=%s (%s tokens, %s) finish_reason=%s completion=%s "
            "thinking_present=%s thinking_chars=%s",
            duration_ms(metrics.total_duration),
            duration_ms(metrics.load_duration),
            duration_ms(metrics.prompt_eval_duration),
            count(metrics.prompt_eval_count),
            duration_ms(metrics.eval_duration),
            count(metrics.eval_count),
            rate,
            finish_reason or "n/a",
            completion,
            thinking_present,
            thinking_chars,
        )

    def _request(
        self, method: str, endpoint: str, payload: dict[str, object] | None = None
    ) -> dict[str, object]:
        body = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        request = Request(
            self._base_url + endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            opener = build_opener(ProxyHandler({}), _LoopbackRedirectHandler())
            with opener.open(request, timeout=self._timeout) as response:
                try:
                    decoded = json.loads(response.read().decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError) as error:
                    raise ProviderResponseError(
                        "Ollama returned invalid JSON."
                    ) from error
        except HTTPError as error:
            if error.code == 404 and endpoint == "/api/chat":
                raise ModelUnavailableError(
                    f"Ollama does not have the selected model '{self._model}'."
                ) from error
            _LOGGER.warning("Ollama returned HTTP %s for %s", error.code, endpoint)
            raise ProviderResponseError(
                f"Ollama returned HTTP {error.code} for {endpoint}."
            ) from error
        except (TimeoutError, socket.timeout) as error:
            _LOGGER.warning("Ollama request timed out for %s", endpoint)
            raise ProviderTimeoutError(
                f"Ollama request timed out after {self._timeout:g} seconds."
            ) from error
        except (URLError, ConnectionError, OSError) as error:
            _LOGGER.warning("Ollama is unavailable at %s", self._base_url)
            raise ProviderUnavailableError(
                f"Cannot connect to Ollama at {self._base_url}: {error}"
            ) from error

        if not isinstance(decoded, dict):
            raise ProviderResponseError("Ollama returned an invalid response structure.")
        return decoded
