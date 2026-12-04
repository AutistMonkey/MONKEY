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
from monkey.modules.jobhunter_jobs import JobRecord, JobRepository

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

    def to_json_schema(self) -> dict[str, object]:
        """Return this argument's JSON Schema representation."""
        value_type: str | list[str]
        if self.value_type == "string|null":
            value_type = ["string", "null"]
        else:
            value_type = self.value_type
        return {
            "type": value_type,
            "description": self.description,
        }


@dataclass(frozen=True)
class ToolOperation:
    """An explicitly allowed operation; never inferred from object methods."""

    operation: str
    module_id: str
    description: str
    arguments: tuple[ToolArgument, ...]
    risk: ToolRisk | str
    invoke: Callable[[object, dict[str, object]], object]

    def to_model_schema(self) -> dict[str, object]:
        """Describe this explicit operation and its complete argument schema."""
        properties = {
            argument.name: argument.to_json_schema()
            for argument in self.arguments
        }
        return {
            "operation": self.operation,
            "description": self.description,
            "arguments": {
                "type": "object",
                "properties": properties,
                "required": [
                    argument.name
                    for argument in self.arguments
                    if argument.required
                ],
                "additionalProperties": False,
            },
        }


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
                or argument.value_type
                not in {
                    "string",
                    "string|null",
                    "integer",
                    "number",
                    "boolean",
                }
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
        if value_type == "string|null":
            return value is None or isinstance(value, str)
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


def jobhunter_operations() -> tuple[ToolOperation, ...]:
    """Return JobHunter CRUD operations backed only by its repository."""

    def repository(module: object) -> JobRepository:
        value = getattr(module, "job_repository", None)
        if not isinstance(value, JobRepository):
            raise RuntimeError("JobHunter repository is unavailable.")
        return value

    def record_result(record: JobRecord | None) -> dict[str, object] | None:
        if record is None:
            return None
        return {
            "job_id": record.job_id,
            "source": record.source,
            "source_job_id": record.source_job_id,
            "title": record.title,
            "employer": record.employer,
            "location": record.location,
            "country": record.country,
            "url": record.url,
            "description": record.description,
            "posted_at": record.posted_at,
            "deadline": record.deadline,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
        }

    def add_job(module: object, arguments: dict[str, object]) -> object:
        result = repository(module).add_job(**arguments)
        return {
            "created": result.created,
            "duplicate_by": list(result.duplicate_by),
            "job": record_result(result.job),
        }

    def list_jobs(module: object, arguments: dict[str, object]) -> object:
        job_repository = repository(module)
        filters = {
            name: value
            for name, value in arguments.items()
            if name != "query"
        }
        query = arguments.get("query")
        if query is None:
            records = job_repository.list_jobs(**filters)
        else:
            if not isinstance(query, str):
                raise TypeError("query must be a string or null.")
            records = job_repository.search_jobs(query, **filters)
        return [record_result(record) for record in records]

    def get_job(module: object, arguments: dict[str, object]) -> object:
        job_id = arguments["job_id"]
        if isinstance(job_id, bool) or not isinstance(job_id, int):
            raise TypeError("job_id must be an integer.")
        record = repository(module).get_job(job_id)
        return record_result(record)

    def update_job(module: object, arguments: dict[str, object]) -> object:
        changes = {
            name: value
            for name, value in arguments.items()
            if name != "job_id"
        }
        if not changes:
            raise ValueError("At least one job field must be supplied.")
        job_id = arguments["job_id"]
        if isinstance(job_id, bool) or not isinstance(job_id, int):
            raise TypeError("job_id must be an integer.")
        record = repository(module).update_job(
            job_id,
            **changes,
        )
        return record_result(record)

    return (
        ToolOperation(
            operation="jobhunter.add_job",
            module_id="jobhunter",
            description="Add a job posting to the local JobHunter repository.",
            arguments=(
                ToolArgument("title", "string", description="Required job title."),
                ToolArgument("employer", "string", description="Required employer name."),
                ToolArgument("source", "string", required=False, description="Source identifier; defaults to manual."),
                ToolArgument("source_job_id", "string|null", required=False, description="External posting ID, if available."),
                ToolArgument("location", "string|null", required=False, description="Job location, if known."),
                ToolArgument("country", "string|null", required=False, description="Country, if known."),
                ToolArgument("url", "string|null", required=False, description="Original posting URL, if available."),
                ToolArgument("description", "string|null", required=False, description="Original job description."),
                ToolArgument("posted_at", "string|null", required=False, description="ISO 8601 posting date or date-time."),
                ToolArgument("deadline", "string|null", required=False, description="ISO 8601 application deadline."),
            ),
            risk=ToolRisk.SENSITIVE,
            invoke=add_job,
        ),
        ToolOperation(
            operation="jobhunter.list_jobs",
            module_id="jobhunter",
            description="List or search saved JobHunter postings.",
            arguments=(
                ToolArgument("query", "string|null", required=False, description="Optional search text."),
                ToolArgument("source", "string|null", required=False, description="Optional source identifier filter."),
                ToolArgument("country", "string|null", required=False, description="Optional country filter."),
                ToolArgument("limit", "integer", required=False, description="Maximum results, from 1 to 100; defaults to 50."),
                ToolArgument("offset", "integer", required=False, description="Non-negative result offset; defaults to 0."),
            ),
            risk=ToolRisk.SAFE_READ_ONLY,
            invoke=list_jobs,
        ),
        ToolOperation(
            operation="jobhunter.get_job",
            module_id="jobhunter",
            description="Get one saved JobHunter posting by its database ID.",
            arguments=(
                ToolArgument("job_id", "integer", description="Positive database job ID."),
            ),
            risk=ToolRisk.SAFE_READ_ONLY,
            invoke=get_job,
        ),
        ToolOperation(
            operation="jobhunter.update_job",
            module_id="jobhunter",
            description="Update one saved posting; provide at least one editable field. Use null to clear an optional field.",
            arguments=(
                ToolArgument("job_id", "integer", description="Positive database job ID."),
                ToolArgument("title", "string", required=False, description="Replacement job title."),
                ToolArgument("employer", "string", required=False, description="Replacement employer name."),
                ToolArgument("location", "string|null", required=False, description="Replacement location, or null to clear."),
                ToolArgument("country", "string|null", required=False, description="Replacement country, or null to clear."),
                ToolArgument("url", "string|null", required=False, description="Replacement original URL, or null to clear."),
                ToolArgument("description", "string|null", required=False, description="Replacement original description, or null to clear."),
                ToolArgument("posted_at", "string|null", required=False, description="ISO 8601 posting date or null to clear."),
                ToolArgument("deadline", "string|null", required=False, description="ISO 8601 deadline or null to clear."),
            ),
            risk=ToolRisk.SENSITIVE,
            invoke=update_job,
        ),
    )
