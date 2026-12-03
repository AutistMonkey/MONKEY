"""Explicit registration and lifecycle management for trusted MONKEY modules."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Protocol, runtime_checkable

_MODULE_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_VERSION = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_CAPABILITY = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")


class ModuleLifecycleState(str, Enum):
    """Runtime lifecycle states; transient states are never persisted."""

    DISCOVERED = "DISCOVERED"
    DISABLED = "DISABLED"
    INITIALIZING = "INITIALIZING"
    ACTIVE = "ACTIVE"
    STOPPING = "STOPPING"
    ERROR = "ERROR"


@dataclass(frozen=True)
class ModuleHealth:
    """A module-provided health response."""

    healthy: bool
    message: str
    details: dict[str, str | int | float | bool] | None = None


@runtime_checkable
class Module(Protocol):
    """Structural interface implemented by trusted in-process modules."""

    module_id: str
    name: str
    version: str
    description: str
    capabilities: tuple[str, ...]

    def initialize(self) -> None: ...

    def shutdown(self) -> None: ...

    def health_check(self) -> ModuleHealth: ...


@dataclass(frozen=True)
class ModuleMetadata:
    """Validated, immutable module metadata."""

    module_id: str
    name: str
    version: str
    description: str
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class ModuleStatus:
    """Public registry snapshot for one module."""

    metadata: ModuleMetadata
    state: ModuleLifecycleState
    enabled: bool
    health: ModuleHealth | None = None
    error: str | None = None


@dataclass(frozen=True)
class ModuleDiscoveryIssue:
    """A candidate module that could not be registered."""

    module: str
    message: str


class ModuleRegistryError(Exception):
    """Base class for expected module registry errors."""


class ModuleValidationError(ModuleRegistryError):
    """Module metadata or its interface is invalid."""


class DuplicateModuleError(ModuleRegistryError):
    """A module ID is already registered."""


class ModuleNotFoundError(ModuleRegistryError):
    """A requested module ID is not registered."""


class ModuleLifecycleError(ModuleRegistryError):
    """A module operation is not valid in its current lifecycle state."""


@dataclass
class _ModuleEntry:
    module: Module
    metadata: ModuleMetadata
    state: ModuleLifecycleState
    enabled: bool
    error: str | None = None
    cleanup_required: bool = False


class ModuleRegistry:
    """Manage explicitly supplied module instances and persist enable intent.

    Discovery does not import Python files. Callers pass trusted, already
    constructed application modules; registration validates their interface
    without initializing them.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self._state_file = self.data_dir / "module_state.json"
        self._enabled_state = self._read_state()
        self._modules: dict[str, _ModuleEntry] = {}
        self._issues: tuple[ModuleDiscoveryIssue, ...] = ()
        self._logger = logging.getLogger("monkey.modules")

    @property
    def discovery_issues(self) -> tuple[ModuleDiscoveryIssue, ...]:
        """Return issues from the latest discovery call."""
        return self._issues

    def register(self, module: Module) -> ModuleStatus:
        """Validate and register a module without initializing it."""
        try:
            metadata = self._validate_module(module)
        except ModuleValidationError:
            raise
        except Exception as error:
            raise ModuleValidationError(
                f"Could not inspect module interface: {error}"
            ) from error
        if metadata.module_id in self._modules:
            raise DuplicateModuleError(
                f"Module ID '{metadata.module_id}' is already registered."
            )

        enabled = self._enabled_state.get(metadata.module_id, False)
        state = (
            ModuleLifecycleState.DISCOVERED
            if metadata.module_id not in self._enabled_state
            else ModuleLifecycleState.DISABLED
        )
        entry = _ModuleEntry(
            module=module,
            metadata=metadata,
            state=state,
            enabled=enabled,
        )
        self._modules[metadata.module_id] = entry
        self._logger.info("Module registered: %s", metadata.module_id)
        return self._snapshot(entry)

    def discover(self, modules: Iterable[Module]) -> list[ModuleStatus]:
        """Register explicitly supplied trusted modules, isolating bad entries.

        This intentionally does not scan directories or import arbitrary code.
        """
        registered: list[ModuleStatus] = []
        issues: list[ModuleDiscoveryIssue] = []
        try:
            iterator = iter(modules)
        except Exception as error:
            self._issues = (
                ModuleDiscoveryIssue("<collection>", f"Could not enumerate modules: {error}"),
            )
            return []

        while True:
            try:
                module = next(iterator)
            except StopIteration:
                break
            except Exception as error:
                issues.append(
                    ModuleDiscoveryIssue(
                        "<collection>", f"Module enumeration failed: {error}"
                    )
                )
                break
            label = getattr(module, "module_id", type(module).__name__)
            try:
                registered.append(self.register(module))
            except ModuleRegistryError as error:
                issues.append(ModuleDiscoveryIssue(str(label), str(error)))
                self._logger.warning("Module discovery rejected %s: %s", label, error)
            except Exception as error:
                issues.append(
                    ModuleDiscoveryIssue(
                        str(label), f"Unexpected registration failure: {error}"
                    )
                )
                self._logger.exception("Unexpected module registration failure: %s", label)

        self._issues = tuple(issues)
        return registered

    def list_modules(self) -> list[ModuleStatus]:
        """Return module snapshots in stable ID order without activating them."""
        return [
            self._snapshot(self._modules[module_id])
            for module_id in sorted(self._modules)
        ]

    def get_module(self, module_id: str) -> Module:
        """Retrieve the registered functional module by its unique ID."""
        return self._entry(module_id).module

    def get_status(self, module_id: str, check_health: bool = True) -> ModuleStatus:
        """Return lifecycle and, when active, module health information."""
        entry = self._entry(module_id)
        if entry.state is not ModuleLifecycleState.ACTIVE or not check_health:
            return self._snapshot(entry)
        try:
            health = self._call_sync(entry.module.health_check, "health_check")
            if not isinstance(health, ModuleHealth):
                raise TypeError("health_check() must return ModuleHealth.")
            if not health.healthy:
                entry.state = ModuleLifecycleState.ERROR
                entry.error = health.message or "Module health check reported unhealthy."
                entry.enabled = False
                entry.cleanup_required = True
                self._persist_enabled(module_id, False)
                self._logger.error("Module health check failed: %s: %s", module_id, entry.error)
                return self._snapshot(entry, health=health)
            return self._snapshot(entry, health=health)
        except Exception as error:
            entry.state = ModuleLifecycleState.ERROR
            entry.error = f"Health check failed: {error}"
            entry.enabled = False
            entry.cleanup_required = True
            try:
                self._persist_enabled(module_id, False)
            except ModuleRegistryError as persist_error:
                entry.error += f"; could not persist disabled state: {persist_error}"
            self._logger.exception("Module health check raised: %s", module_id)
            return self._snapshot(
                entry,
                health=ModuleHealth(healthy=False, message=entry.error),
            )

    def enable_module(self, module_id: str) -> ModuleStatus:
        """Initialize and enable one module; failures are isolated and recorded."""
        entry = self._entry(module_id)
        if entry.state is ModuleLifecycleState.ACTIVE:
            return self._snapshot(entry)
        if entry.state in {
            ModuleLifecycleState.INITIALIZING,
            ModuleLifecycleState.STOPPING,
        }:
            raise ModuleLifecycleError(
                f"Cannot enable '{module_id}' while it is {entry.state.value}."
            )
        if entry.cleanup_required:
            raise ModuleLifecycleError(
                f"Cannot enable '{module_id}' until its failed shutdown is resolved."
            )

        entry.state = ModuleLifecycleState.INITIALIZING
        entry.error = None
        self._logger.info("Initializing module: %s", module_id)
        try:
            self._call_sync(entry.module.initialize, "initialize")
        except Exception as error:
            entry.state = ModuleLifecycleState.ERROR
            entry.error = f"Initialization failed: {error}"
            try:
                self._call_sync(entry.module.shutdown, "shutdown")
            except Exception as cleanup_error:
                entry.cleanup_required = True
                entry.error += f"; cleanup failed: {cleanup_error}"
            try:
                self._persist_enabled(module_id, False)
            except ModuleRegistryError as state_error:
                entry.error += f"; could not persist disabled state: {state_error}"
            entry.enabled = False
            self._logger.exception("Module initialization failed: %s", module_id)
            return self._snapshot(entry)

        try:
            self._persist_enabled(module_id, True)
        except ModuleRegistryError as error:
            entry.state = ModuleLifecycleState.ERROR
            entry.error = f"Could not persist enabled state: {error}"
            entry.enabled = False
            try:
                self._call_sync(entry.module.shutdown, "shutdown")
            except Exception as shutdown_error:
                entry.cleanup_required = True
                entry.error += f"; rollback shutdown failed: {shutdown_error}"
            self._logger.error("Could not persist module enablement: %s", module_id)
            return self._snapshot(entry)

        entry.enabled = True
        entry.state = ModuleLifecycleState.ACTIVE
        self._logger.info("Module active: %s", module_id)
        return self._snapshot(entry)

    def disable_module(self, module_id: str) -> ModuleStatus:
        """Disable a module, invoking shutdown when cleanup may be required."""
        entry = self._entry(module_id)
        if entry.state in {
            ModuleLifecycleState.DISCOVERED,
            ModuleLifecycleState.DISABLED,
        }:
            self._persist_enabled(module_id, False)
            entry.enabled = False
            entry.state = ModuleLifecycleState.DISABLED
            return self._snapshot(entry)
        if entry.state in {
            ModuleLifecycleState.INITIALIZING,
            ModuleLifecycleState.STOPPING,
        }:
            raise ModuleLifecycleError(
                f"Cannot disable '{module_id}' while it is {entry.state.value}."
            )
        if entry.state is ModuleLifecycleState.ERROR and not entry.cleanup_required:
            self._persist_enabled(module_id, False)
            entry.enabled = False
            entry.state = ModuleLifecycleState.DISABLED
            entry.error = None
            return self._snapshot(entry)

        self._persist_enabled(module_id, False)
        entry.enabled = False
        entry.state = ModuleLifecycleState.STOPPING
        self._logger.info("Stopping module: %s", module_id)
        try:
            self._call_sync(entry.module.shutdown, "shutdown")
        except Exception as error:
            entry.state = ModuleLifecycleState.ERROR
            entry.error = f"Shutdown failed: {error}"
            entry.cleanup_required = True
            self._logger.exception("Module shutdown failed: %s", module_id)
            return self._snapshot(entry)

        entry.state = ModuleLifecycleState.DISABLED
        entry.error = None
        entry.cleanup_required = False
        self._logger.info("Module disabled: %s", module_id)
        return self._snapshot(entry)

    def restore_enabled_modules(self) -> list[ModuleStatus]:
        """Activate only modules explicitly enabled in a previous run."""
        restored: list[ModuleStatus] = []
        for module_id, entry in sorted(self._modules.items()):
            if entry.enabled:
                restored.append(self.enable_module(module_id))
        return restored

    def _entry(self, module_id: str) -> _ModuleEntry:
        if module_id not in self._modules:
            raise ModuleNotFoundError(f"Module '{module_id}' is not registered.")
        return self._modules[module_id]

    @staticmethod
    def _validate_module(module: object) -> ModuleMetadata:
        required_attributes = (
            "module_id",
            "name",
            "version",
            "description",
            "capabilities",
        )
        missing = [
            name for name in required_attributes if not hasattr(module, name)
        ]
        missing.extend(
            name
            for name in ("initialize", "shutdown", "health_check")
            if not callable(getattr(module, name, None))
        )
        if missing:
            raise ModuleValidationError(
                "Module does not implement the required interface: "
                + ", ".join(sorted(set(missing)))
            )
        for method_name in ("initialize", "shutdown", "health_check"):
            method = getattr(module, method_name)
            if inspect.iscoroutinefunction(method):
                raise ModuleValidationError(
                    f"{method_name} must be synchronous for this registry."
                )

        module_id = module.module_id
        if not isinstance(module_id, str) or not _MODULE_ID.fullmatch(module_id):
            raise ModuleValidationError(
                "module_id must start with a lowercase letter and contain only "
                "lowercase letters, digits, or underscores (max 64 characters)."
            )
        for field in ("name", "description"):
            value = getattr(module, field)
            if not isinstance(value, str) or not value.strip():
                raise ModuleValidationError(f"{field} must be a non-empty string.")
        version = module.version
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ModuleValidationError(
                "version must use semantic versioning, for example 1.0.0."
            )
        capabilities = module.capabilities
        if (
            not isinstance(capabilities, (list, tuple))
            or any(
                not isinstance(capability, str)
                or not _CAPABILITY.fullmatch(capability)
                for capability in capabilities
            )
        ):
            raise ModuleValidationError(
                "capabilities must be a list or tuple of valid capability IDs."
            )
        if len(set(capabilities)) != len(capabilities):
            raise ModuleValidationError("capabilities must not contain duplicates.")
        return ModuleMetadata(
            module_id=module_id,
            name=module.name,
            version=version,
            description=module.description,
            capabilities=tuple(capabilities),
        )

    @staticmethod
    def _call_sync(method: Callable[[], object], method_name: str) -> object:
        """Call a synchronous module method and reject accidental awaitables."""
        result = method()
        if inspect.isawaitable(result):
            close = getattr(result, "close", None)
            if callable(close):
                close()
            raise TypeError(
                f"{method_name} must complete synchronously and must not return "
                "an awaitable."
            )
        return result

    def _read_state(self) -> dict[str, bool]:
        if self._is_link(self._state_file):
            raise ModuleRegistryError(
                f"Module state file must not be a symlink: {self._state_file}"
            )
        if not self._state_file.exists():
            return {}
        try:
            value = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ModuleRegistryError(
                f"Could not read module state {self._state_file}: {error}"
            ) from error
        if (
            not isinstance(value, dict)
            or set(value) != {"enabled"}
            or not isinstance(value["enabled"], dict)
            or any(
                not isinstance(module_id, str)
                or not _MODULE_ID.fullmatch(module_id)
                or not isinstance(enabled, bool)
                for module_id, enabled in value["enabled"].items()
            )
        ):
            raise ModuleRegistryError(
                f"Invalid module state format in {self._state_file}."
            )
        return value["enabled"]

    def _persist_enabled(self, module_id: str, enabled: bool) -> None:
        updated_state = {**self._enabled_state, module_id: enabled}
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if self._is_link(self._state_file):
            raise ModuleRegistryError(
                f"Module state file must not be a symlink: {self._state_file}"
            )
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self.data_dir,
                prefix=".module-state-",
                delete=False,
            ) as file:
                temporary_path = Path(file.name)
                json.dump({"enabled": updated_state}, file, indent=2, sort_keys=True)
                file.write("\n")
            os.replace(temporary_path, self._state_file)
        except OSError as error:
            raise ModuleRegistryError(
                f"Could not persist module state: {error}"
            ) from error
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        self._enabled_state = updated_state

    @staticmethod
    def _snapshot(
        entry: _ModuleEntry, health: ModuleHealth | None = None
    ) -> ModuleStatus:
        return ModuleStatus(
            metadata=entry.metadata,
            state=entry.state,
            enabled=entry.enabled,
            health=health,
            error=entry.error,
        )

    @staticmethod
    def _is_link(path: Path) -> bool:
        is_junction = getattr(path, "is_junction", None)
        return path.is_symlink() or (is_junction is not None and is_junction())
