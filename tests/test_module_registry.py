import json
from pathlib import Path

import pytest

from monkey.module_registry import (
    DuplicateModuleError,
    Module,
    ModuleDiscoveryIssue,
    ModuleHealth,
    ModuleLifecycleError,
    ModuleLifecycleState,
    ModuleNotFoundError,
    ModuleRegistry,
    ModuleValidationError,
)
from monkey.modules.mock_hardware_monitor import MockHardwareMonitor


class SampleModule:
    module_id = "sample_module"
    name = "Sample Module"
    version = "1.2.3"
    description = "A module used in tests."
    capabilities = ("sample.read_status",)

    def __init__(
        self,
        *,
        initialize_error: Exception | None = None,
        shutdown_error: Exception | None = None,
        health_error: Exception | None = None,
    ) -> None:
        self.initialize_error = initialize_error
        self.shutdown_error = shutdown_error
        self.health_error = health_error
        self.initialize_calls = 0
        self.shutdown_calls = 0
        self.active = False

    def initialize(self) -> None:
        self.initialize_calls += 1
        if self.initialize_error:
            raise self.initialize_error
        self.active = True

    def shutdown(self) -> None:
        self.shutdown_calls += 1
        if self.shutdown_error:
            raise self.shutdown_error
        self.active = False

    def health_check(self) -> ModuleHealth:
        if self.health_error:
            raise self.health_error
        return ModuleHealth(self.active, "Sample health.")


def test_registers_and_retrieves_valid_module(tmp_path: Path) -> None:
    module = SampleModule()
    registry = ModuleRegistry(tmp_path / "data")

    registered = registry.register(module)

    assert registered.metadata.module_id == "sample_module"
    assert registered.state is ModuleLifecycleState.DISCOVERED
    assert not registered.enabled
    assert registry.get_module("sample_module") is module
    assert registry.get_status("sample_module", check_health=False) == registered


def test_rejects_duplicate_module_ids(tmp_path: Path) -> None:
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(SampleModule())

    with pytest.raises(DuplicateModuleError, match="already registered"):
        registry.register(SampleModule())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("module_id", "../outside"),
        ("name", ""),
        ("version", "1.0"),
        ("description", ""),
        ("capabilities", ("valid.capability", "not valid")),
        ("capabilities", ("same.capability", "same.capability")),
    ],
)
def test_rejects_invalid_module_metadata(
    tmp_path: Path, field: str, value: object
) -> None:
    module = SampleModule()
    setattr(module, field, value)
    registry = ModuleRegistry(tmp_path / "data")

    with pytest.raises(ModuleValidationError):
        registry.register(module)


def test_rejects_incompatible_module_interface(tmp_path: Path) -> None:
    class IncompleteModule:
        module_id = "incomplete"
        name = "Incomplete"
        version = "1.0.0"
        description = "Missing lifecycle methods."
        capabilities = ()

    registry = ModuleRegistry(tmp_path / "data")

    with pytest.raises(ModuleValidationError, match="required interface"):
        registry.register(IncompleteModule())  # type: ignore[arg-type]


def test_rejects_async_lifecycle_methods(tmp_path: Path) -> None:
    class AsyncModule(SampleModule):
        async def initialize(self) -> None:
            self.active = True

    registry = ModuleRegistry(tmp_path / "data")

    with pytest.raises(ModuleValidationError, match="must be synchronous"):
        registry.register(AsyncModule())


def test_protocol_describes_module_contract() -> None:
    assert isinstance(SampleModule(), Module)


def test_discovery_registers_valid_modules_and_reports_invalid_ones(
    tmp_path: Path,
) -> None:
    class InvalidModule:
        module_id = "invalid"

    registry = ModuleRegistry(tmp_path / "data")

    registered = registry.discover([SampleModule(), InvalidModule()])  # type: ignore[list-item]

    assert [item.metadata.module_id for item in registered] == ["sample_module"]
    assert len(registry.discovery_issues) == 1
    assert isinstance(registry.discovery_issues[0], ModuleDiscoveryIssue)


def test_duplicate_ids_during_discovery_do_not_abort_other_modules(
    tmp_path: Path,
) -> None:
    other = SampleModule()
    other.module_id = "other_module"
    registry = ModuleRegistry(tmp_path / "data")

    registered = registry.discover([SampleModule(), SampleModule(), other])

    assert {item.metadata.module_id for item in registered} == {
        "sample_module",
        "other_module",
    }
    assert isinstance(registry.discovery_issues[0], ModuleDiscoveryIssue)
    assert len(registry.discovery_issues) == 1


def test_enable_and_disable_lifecycle(tmp_path: Path) -> None:
    module = SampleModule()
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)

    active = registry.enable_module(module.module_id)
    disabled = registry.disable_module(module.module_id)

    assert active.state is ModuleLifecycleState.ACTIVE
    assert active.enabled is True
    assert module.initialize_calls == 1
    assert disabled.state is ModuleLifecycleState.DISABLED
    assert disabled.enabled is False
    assert module.shutdown_calls == 1


def test_enable_and_disable_repeatedly_are_idempotent(tmp_path: Path) -> None:
    module = SampleModule()
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)

    registry.enable_module(module.module_id)
    registry.enable_module(module.module_id)
    registry.disable_module(module.module_id)
    registry.disable_module(module.module_id)

    assert module.initialize_calls == 1
    assert module.shutdown_calls == 1


def test_state_persists_but_discovery_does_not_activate_module(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    first = ModuleRegistry(data_dir)
    first.register(SampleModule())
    first.enable_module("sample_module")

    restarted = ModuleRegistry(data_dir)
    module = SampleModule()
    discovered = restarted.discover([module])[0]

    assert discovered.enabled is True
    assert discovered.state is ModuleLifecycleState.DISABLED
    assert module.initialize_calls == 0
    assert restarted.restore_enabled_modules()[0].state is ModuleLifecycleState.ACTIVE
    assert module.initialize_calls == 1

    restarted.disable_module("sample_module")
    state = json.loads((data_dir / "module_state.json").read_text(encoding="utf-8"))
    assert state == {"enabled": {"sample_module": False}}


def test_initialization_failure_is_recorded_and_module_never_active(
    tmp_path: Path,
) -> None:
    module = SampleModule(initialize_error=RuntimeError("init broke"))
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)

    result = registry.enable_module(module.module_id)

    assert result.state is ModuleLifecycleState.ERROR
    assert result.enabled is False
    assert "Initialization failed: init broke" in (result.error or "")
    assert module.shutdown_calls == 1
    assert not module.active


def test_failed_module_does_not_block_another_module(tmp_path: Path) -> None:
    failing = SampleModule(initialize_error=RuntimeError("bad init"))
    healthy = SampleModule()
    healthy.module_id = "healthy_module"
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([failing, healthy])

    failed_result = registry.enable_module("sample_module")
    healthy_result = registry.enable_module("healthy_module")

    assert failed_result.state is ModuleLifecycleState.ERROR
    assert healthy_result.state is ModuleLifecycleState.ACTIVE


def test_shutdown_failure_records_error_and_can_retry_cleanup(
    tmp_path: Path,
) -> None:
    module = SampleModule(shutdown_error=RuntimeError("stop broke"))
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)
    registry.enable_module(module.module_id)

    failed = registry.disable_module(module.module_id)

    assert failed.state is ModuleLifecycleState.ERROR
    assert failed.enabled is False
    assert "Shutdown failed: stop broke" in (failed.error or "")
    assert registry.get_status(module.module_id, check_health=False).state is ModuleLifecycleState.ERROR

    module.shutdown_error = None
    retried = registry.disable_module(module.module_id)
    assert retried.state is ModuleLifecycleState.DISABLED


def test_initialization_and_cleanup_failures_are_both_recorded(
    tmp_path: Path,
) -> None:
    module = SampleModule(
        initialize_error=RuntimeError("init broke"),
        shutdown_error=RuntimeError("cleanup broke"),
    )
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)

    failed = registry.enable_module(module.module_id)

    assert failed.state is ModuleLifecycleState.ERROR
    assert failed.error is not None
    assert "Initialization failed: init broke" in failed.error
    assert "cleanup failed: cleanup broke" in failed.error
    with pytest.raises(ModuleLifecycleError, match="failed shutdown"):
        registry.enable_module(module.module_id)


def test_invalid_transition_during_initialization_is_rejected(
    tmp_path: Path,
) -> None:
    registry = ModuleRegistry(tmp_path / "data")

    class ReentrantModule(SampleModule):
        transition_error: Exception | None = None

        def initialize(self) -> None:
            try:
                registry.disable_module(self.module_id)
            except ModuleLifecycleError as error:
                self.transition_error = error
            self.active = True

    module = ReentrantModule()
    registry.register(module)

    result = registry.enable_module(module.module_id)

    assert isinstance(module.transition_error, ModuleLifecycleError)
    assert result.state is ModuleLifecycleState.ACTIVE


def test_health_failure_is_reported_without_escaping_registry(
    tmp_path: Path,
) -> None:
    module = SampleModule(health_error=RuntimeError("health broke"))
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)
    registry.enable_module(module.module_id)

    status = registry.get_status(module.module_id)

    assert status.state is ModuleLifecycleState.ERROR
    assert status.health is not None
    assert not status.health.healthy
    assert "Health check failed: health broke" in (status.error or "")


def test_unhealthy_response_requires_shutdown_before_reenable(
    tmp_path: Path,
) -> None:
    module = SampleModule()

    def unhealthy() -> ModuleHealth:
        return ModuleHealth(False, "Module reported unhealthy.")

    module.health_check = unhealthy  # type: ignore[method-assign]
    registry = ModuleRegistry(tmp_path / "data")
    registry.register(module)
    registry.enable_module(module.module_id)

    status = registry.get_status(module.module_id)

    assert status.state is ModuleLifecycleState.ERROR
    with pytest.raises(ModuleLifecycleError, match="failed shutdown"):
        registry.enable_module(module.module_id)
    assert registry.disable_module(module.module_id).state is ModuleLifecycleState.DISABLED


def test_unknown_module_operations_return_clear_error(tmp_path: Path) -> None:
    registry = ModuleRegistry(tmp_path / "data")

    with pytest.raises(ModuleNotFoundError, match="not registered"):
        registry.enable_module("missing_module")


def test_registry_does_not_import_python_files_from_directories(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "import-marker"
    candidate_dir = tmp_path / "untrusted"
    candidate_dir.mkdir()
    (candidate_dir / "payload.py").write_text(
        f"from pathlib import Path; Path({str(marker)!r}).touch()\n",
        encoding="utf-8",
    )
    registry = ModuleRegistry(tmp_path / "data")

    assert registry.discover([]) == []
    assert registry.list_modules() == []
    assert not marker.exists()


def test_mock_hardware_monitor_integration(tmp_path: Path) -> None:
    monitor = MockHardwareMonitor()
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([monitor])

    assert monitor.module_id == "mock_hardware_monitor"
    assert registry.get_status(monitor.module_id).state is ModuleLifecycleState.DISCOVERED
    with pytest.raises(RuntimeError, match="not active"):
        monitor.read_mock_metrics()

    active = registry.enable_module(monitor.module_id)
    assert active.state is ModuleLifecycleState.ACTIVE
    assert registry.get_status(monitor.module_id).health == ModuleHealth(
        healthy=True,
        message="Mock monitor is active.",
        details={"sensor_access": False},
    )
    metrics = monitor.read_mock_metrics()
    assert metrics == {
        "cpu_usage_percent": 24.0,
        "gpu_temperature_celsius": 42.0,
    }
    assert registry.disable_module(monitor.module_id).state is ModuleLifecycleState.DISABLED
