"""Explicitly catalogued operations with executor-enforced user approval."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from monkey.module_registry import (
    ModuleLifecycleState,
    ModuleRegistry,
    ModuleRegistryError,
)

_OPERATION_ID = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
_ARGUMENT_ID = re.compile(r"^[a-z][a-z0-9_]*$")
_LOGGER = logging.getLogger("monkey.ai.tools")
_MAX_RESULT_CHARS = 4_000


class ToolRisk(str, Enum):
    SAFE_READ_ONLY = "safe_read_only"
    SENSITIVE = "sensitive"


@dataclass(frozen=True)
class ToolArgument:
    """A supported primitive argument in an explicitly declared operation."""

    name: str
    value_type: str
    required: bool = True
    description: str = ""


@dataclass(frozen=True)
class ToolOperation:
    """An explicitly allowed operation; never inferred from object methods."""

    operation: str
    module_id: str
    description: str
    arguments: tuple[ToolArgument, ...]
    risk: ToolRisk | str
    invoke: Callable[[object, dict[str, object]], object]


@dataclass(frozen=True)
class ToolSelection:
    """A validated model selection, not an authorization to execute."""

    operation: ToolOperation
    arguments: dict[str, object]


@dataclass(frozen=True)
class ToolApproval:
    """Executor-issued, single-executor approval bound to one exact request."""

    operation_id: str
    arguments_json: str
    _issuer: object = field(repr=False, compare=False)
    _nonce: object = field(repr=False, compare=False)


@dataclass(frozen=True)
class ToolExecutionResult:
    """Outcome of an operation after authorization and invocation."""

    operation: str
    success: bool
    message: str
    result: object | None = None
    requires_approval: bool = False


class ToolSelectionError(Exception):
    """The model proposed an operation or arguments outside the schema."""


class ToolCatalog:
    """Store explicit operation schemas and filter them by active modules."""

    def __init__(
        self,
        module_registry: ModuleRegistry | None,
        operations: tuple[ToolOperation, ...],
    ) -> None:
        self._module_registry = module_registry
        self._operations: dict[str, ToolOperation] = {}
        for operation in operations:
            self._validate_operation(operation)
            if operation.operation in self._operations:
                raise ValueError(f"Duplicate operation '{operation.operation}'.")
            self._operations[operation.operation] = operation

    def available(self) -> tuple[ToolOperation, ...]:
        """Return only explicit operations belonging to currently active modules."""
        if self._module_registry is None:
            return ()
        active = {
            status.metadata.module_id
            for status in self._module_registry.list_modules()
            if status.state is ModuleLifecycleState.ACTIVE
        }
        return tuple(
            operation
            for operation in self._operations.values()
            if operation.module_id in active
        )

    def get_available(self, operation_id: str) -> ToolOperation | None:
        """Return a registered operation only while its module is active."""
        operation = self._operations.get(operation_id)
        if operation is None or operation not in self.available():
            return None
        return operation

    def validate_selection(self, selection: ToolSelection) -> None:
        """Revalidate catalog membership, module state, and arguments at execution."""
        registered = self._operations.get(selection.operation.operation)
        if registered is not selection.operation:
            raise ToolSelectionError("Operation is not explicitly registered.")
        if self.get_available(selection.operation.operation) is not registered:
            raise ToolSelectionError("Operation's module is not active.")
        self.validate_arguments(registered, selection.arguments)

    def get_active_module(self, module_id: str) -> object:
        """Return the module only if it is registered and currently active."""
        if self._module_registry is None:
            raise ModuleRegistryError("Module registry is unavailable.")
        status = self._module_registry.get_status(module_id, check_health=False)
        if status.state is not ModuleLifecycleState.ACTIVE:
            raise ModuleRegistryError(f"Module '{module_id}' is not active.")
        return self._module_registry.get_module(module_id)

    @staticmethod
    def validate_arguments(
        operation: ToolOperation, arguments: dict[str, object]
    ) -> None:
        schema = {argument.name: argument for argument in operation.arguments}
        if any(not isinstance(name, str) for name in arguments):
            raise ToolSelectionError("Argument names must be strings.")
        unknown = set(arguments) - schema.keys()
        if unknown:
            raise ToolSelectionError(
                "Unsupported arguments: " + ", ".join(sorted(unknown))
            )
        missing = {
            name for name, argument in schema.items()
            if argument.required and name not in arguments
        }
        if missing:
            raise ToolSelectionError(
                "Missing required arguments: " + ", ".join(sorted(missing))
            )
        for name, value in arguments.items():
            if not ToolSelector._matches_type(value, schema[name].value_type):
                raise ToolSelectionError(
                    f"Argument '{name}' must be {schema[name].value_type}."
                )

    @staticmethod
    def _validate_operation(operation: ToolOperation) -> None:
        if not isinstance(operation, ToolOperation):
            raise TypeError("Tool catalog entries must be ToolOperation values.")
        if not _OPERATION_ID.fullmatch(operation.operation):
            raise ValueError(f"Invalid operation identifier: {operation.operation!r}")
        if operation.operation.split(".", maxsplit=1)[0] != operation.module_id:
            raise ValueError("Operation identifier prefix must match module_id.")
        if not operation.description.strip() or not callable(operation.invoke):
            raise ValueError("Operation needs a description and callable handler.")
        seen: set[str] = set()
        for argument in operation.arguments:
            if (
                not _ARGUMENT_ID.fullmatch(argument.name)
                or argument.value_type not in {"string", "integer", "number", "boolean"}
            ):
                raise ValueError(f"Invalid argument schema for '{argument.name}'.")
            if argument.name in seen:
                raise ValueError(f"Duplicate argument '{argument.name}'.")
            seen.add(argument.name)


class ToolSelector:
    """Parse and validate a model-proposed tool call without executing it."""

    def __init__(self, catalog: ToolCatalog) -> None:
        self._catalog = catalog

    def select_from_response(
        self, content: str, length_limited: bool | None = None
    ) -> ToolSelection | None:
        """Return a validated selection and log a content-free outcome category."""
        if not content.strip():
            self._log_outcome("EMPTY_RESPONSE", length_limited)
            return None
        try:
            value = json.loads(content)
        except json.JSONDecodeError:
            outcome = (
                "MALFORMED_JSON"
                if content.lstrip().startswith(("{", "["))
                else "NO_TOOL"
            )
            self._log_outcome(outcome, length_limited)
            return None
        if not isinstance(value, dict) or "tool_call" not in value:
            self._log_outcome("NO_TOOL", length_limited)
            return None
        try:
            selection = self._validate_call(value)
        except ToolSelectionError:
            self._log_outcome("INVALID_CALL", length_limited)
            raise
        self._log_outcome("VALID_TOOL_CALL", length_limited)
        return selection

    def _validate_call(self, value: dict[str, object]) -> ToolSelection:
        if set(value) != {"tool_call"} or not isinstance(value["tool_call"], dict):
            raise ToolSelectionError(
                "Tool request must contain only a 'tool_call' object; "
                "model-supplied approval is not accepted."
            )
        call = value["tool_call"]
        if set(call) != {"operation", "arguments"}:
            raise ToolSelectionError(
                "Tool request must specify exactly 'operation' and 'arguments'."
            )
        operation_id = call["operation"]
        arguments = call["arguments"]
        if not isinstance(operation_id, str) or not isinstance(arguments, dict):
            raise ToolSelectionError("Tool operation and arguments have invalid types.")
        try:
            operation = self._catalog.get_available(operation_id)
        except ModuleRegistryError as error:
            raise ToolSelectionError(
                "Module registry is unavailable; no operation can be selected."
            ) from error
        if operation is None:
            raise ToolSelectionError(
                f"Operation '{operation_id}' is unknown or its module is not active."
            )
        self._catalog.validate_arguments(operation, arguments)
        return ToolSelection(operation=operation, arguments=arguments)

    @staticmethod
    def _log_outcome(outcome: str, length_limited: bool | None) -> None:
        limit_status = "unknown"
        if length_limited is True:
            limit_status = "yes"
        elif length_limited is False:
            limit_status = "no"
        _LOGGER.info(
            "Tool selection outcome=%s length_limited=%s",
            outcome,
            limit_status,
        )

    @staticmethod
    def _matches_type(value: object, value_type: str) -> bool:
        if value_type == "string":
            return isinstance(value, str)
        if value_type == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if value_type == "number":
            return (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
            )
        if value_type == "boolean":
            return isinstance(value, bool)
        return False


class ToolExecutor:
    """Execute only explicitly approved, validated operations."""

    def __init__(
        self,
        catalog: ToolCatalog,
        approval_callback: Callable[[ToolSelection], bool] | None = None,
    ) -> None:
        self._catalog = catalog
        self._approval_callback = approval_callback
        self._approval_issuer = object()
        self._used_approvals: set[object] = set()

    def request_approval(self, selection: ToolSelection) -> ToolApproval | None:
        """Ask the user-facing callback and issue a grant bound to this request."""
        try:
            self._catalog.validate_selection(selection)
            arguments_json = self._serialize_arguments(selection.arguments)
        except (ModuleRegistryError, ToolSelectionError, TypeError, ValueError):
            _LOGGER.warning("Approval denied for invalid tool selection")
            return None
        if self._approval_callback is None:
            _LOGGER.warning("Approval unavailable; no operation was authorized")
            return None
        approval_selection = ToolSelection(
            selection.operation, dict(selection.arguments)
        )
        try:
            approved = self._approval_callback(approval_selection)
        except Exception:
            _LOGGER.exception(
                "Tool approval callback failed: %s", selection.operation.operation
            )
            return None
        if approved is not True or approval_selection.arguments != selection.arguments:
            _LOGGER.info(
                "Tool execution denied: %s", selection.operation.operation
            )
            return None
        return ToolApproval(
            operation_id=selection.operation.operation,
            arguments_json=arguments_json,
            _issuer=self._approval_issuer,
            _nonce=object(),
        )

    def execute(
        self, selection: ToolSelection, approval: ToolApproval | None = None
    ) -> ToolExecutionResult:
        operation = selection.operation
        _LOGGER.info("Tool execution requested: %s", operation.operation)
        execution_selection = ToolSelection(
            operation=operation,
            arguments=dict(selection.arguments),
        )
        try:
            self._catalog.validate_selection(execution_selection)
        except (ModuleRegistryError, ToolSelectionError):
            _LOGGER.warning(
                "Rejected unregistered, inactive, or invalid operation: %s",
                operation.operation,
            )
            return ToolExecutionResult(
                operation.operation,
                False,
                "Operation is not registered, is no longer available, or has invalid arguments.",
                requires_approval=True,
            )
        requires_approval = True
        try:
            expected_arguments = self._serialize_arguments(
                execution_selection.arguments
            )
        except (TypeError, ValueError):
            expected_arguments = None
        if (
            not isinstance(approval, ToolApproval)
            or approval._issuer is not self._approval_issuer
            or approval.operation_id != operation.operation
            or approval.arguments_json != expected_arguments
            or type(approval._nonce) is not object
            or approval._nonce in self._used_approvals
        ):
            _LOGGER.warning(
                "Rejected execution without matching approval: %s",
                operation.operation,
            )
            return ToolExecutionResult(
                operation.operation,
                False,
                "Operation was not approved for these exact arguments and was not executed.",
                requires_approval=True,
            )
        self._used_approvals.add(approval._nonce)
        try:
            module = self._catalog.get_active_module(operation.module_id)
            result = operation.invoke(module, dict(execution_selection.arguments))
            serialized = json.dumps(result, ensure_ascii=False)
            if len(serialized) > _MAX_RESULT_CHARS:
                raise ValueError("Operation result exceeds the allowed size.")
        except Exception:
            _LOGGER.exception("Tool execution failed: %s", operation.operation)
            return ToolExecutionResult(
                operation.operation,
                False,
                "Operation failed. Details are recorded in the MONKEY log.",
                requires_approval=requires_approval,
            )
        _LOGGER.info("Tool execution succeeded: %s", operation.operation)
        return ToolExecutionResult(
            operation.operation,
            True,
            "Operation completed.",
            result=result,
            requires_approval=requires_approval,
        )

    @staticmethod
    def _serialize_arguments(arguments: dict[str, object]) -> str:
        return json.dumps(
            arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )


def mock_hardware_operations() -> tuple[ToolOperation, ...]:
    """Return the sole explicitly approved mock Hardware Monitor operation."""

    def read_metrics(module: object, arguments: dict[str, object]) -> object:
        if arguments:
            raise ValueError("read_mock_metrics does not accept arguments.")
        method = getattr(module, "read_mock_metrics", None)
        if not callable(method):
            raise RuntimeError("Mock Hardware Monitor operation is unavailable.")
        return method()

    return (
        ToolOperation(
            operation="mock_hardware_monitor.read_mock_metrics",
            module_id="mock_hardware_monitor",
            description="Read simulated CPU/GPU metrics; does not access sensors.",
            arguments=(),
            risk=ToolRisk.SAFE_READ_ONLY,
            invoke=read_metrics,
        ),
    )
