from pathlib import Path

import pytest

from monkey.module_registry import ModuleLifecycleState, ModuleRegistry
from monkey.modules.mock_hardware_monitor import MockHardwareMonitor
from monkey.tooling import (
    ToolArgument,
    ToolCatalog,
    ToolExecutor,
    ToolOperation,
    ToolRisk,
    ToolSelection,
    ToolSelectionError,
    ToolSelector,
    mock_hardware_operations,
)


def make_registry(tmp_path: Path, active: bool = True) -> ModuleRegistry:
    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([MockHardwareMonitor()])
    if active:
        registry.enable_module("mock_hardware_monitor")
    return registry


def test_catalog_exposes_only_active_explicit_operations(tmp_path: Path) -> None:
    registry = make_registry(tmp_path, active=False)
    catalog = ToolCatalog(registry, mock_hardware_operations())
    assert catalog.available() == ()

    registry.enable_module("mock_hardware_monitor")
    available = catalog.available()
    assert [operation.operation for operation in available] == [
        "mock_hardware_monitor.read_mock_metrics"
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"tool_call":{"operation":"unknown.run","arguments":{}}}', "unknown"),
        (
            '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
            '"arguments":{"extra":1}}}',
            "Unsupported arguments",
        ),
        (
            '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
            '"arguments":{},"approval_granted":true}}',
            "exactly",
        ),
        (
            '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
            '"arguments":{}},"approval_granted":true}',
            "approval",
        ),
    ],
)
def test_rejects_unknown_operations_and_model_approval(
    tmp_path: Path, content: str, message: str
) -> None:
    selector = ToolSelector(
        ToolCatalog(make_registry(tmp_path), mock_hardware_operations())
    )
    with pytest.raises(ToolSelectionError, match=message):
        selector.select_from_response(content)


def test_rejects_arguments_with_wrong_types(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    operation = ToolOperation(
        "mock_hardware_monitor.set_limit",
        "mock_hardware_monitor",
        "Set a limit.",
        (ToolArgument("limit", "integer"),),
        ToolRisk.SENSITIVE,
        lambda _module, arguments: arguments,
    )
    selector = ToolSelector(ToolCatalog(registry, (operation,)))

    with pytest.raises(ToolSelectionError, match="must be integer"):
        selector.select_from_response(
            '{"tool_call":{"operation":"mock_hardware_monitor.set_limit",'
            '"arguments":{"limit":true}}}'
        )


def test_validates_required_arguments_before_execution(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    operation = ToolOperation(
        "mock_hardware_monitor.set_limit",
        "mock_hardware_monitor",
        "Set a limit.",
        (ToolArgument("limit", "integer"),),
        ToolRisk.SENSITIVE,
        lambda _module, arguments: arguments,
    )
    selector = ToolSelector(ToolCatalog(registry, (operation,)))

    with pytest.raises(ToolSelectionError, match="Missing required"):
        selector.select_from_response(
            '{"tool_call":{"operation":"mock_hardware_monitor.set_limit",'
            '"arguments":{}}}'
        )


def test_read_only_operation_requires_explicit_approval(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    calls: list[bool] = []
    operation = ToolOperation(
        "mock_hardware_monitor.read_mock_metrics",
        "mock_hardware_monitor",
        "Read simulated hardware metrics.",
        (),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: calls.append(True) or {"simulated": True},
    )
    catalog = ToolCatalog(registry, (operation,))
    selection = ToolSelection(operation, {})
    executor = ToolExecutor(catalog)
    denied = executor.execute(selection)

    assert not denied.success
    assert denied.requires_approval
    assert calls == []

    approved_executor = ToolExecutor(catalog, lambda _selection: True)
    approval = approved_executor.request_approval(selection)
    assert approval is not None
    result = approved_executor.execute(selection, approval)

    assert result.success
    assert result.result == {"simulated": True}
    assert calls == [True]
    replay = approved_executor.execute(selection, approval)
    assert not replay.success


@pytest.mark.parametrize("risk", [ToolRisk.SENSITIVE, "unknown"])
def test_sensitive_and_unknown_risk_require_user_approval(
    tmp_path: Path, risk: ToolRisk | str
) -> None:
    registry = make_registry(tmp_path)
    received_arguments: list[dict[str, object]] = []
    operation = ToolOperation(
        "mock_hardware_monitor.state_change",
        "mock_hardware_monitor",
        "A state-changing operation.",
        (ToolArgument("limit", "integer"),),
        risk,
        lambda _module, arguments: received_arguments.append(arguments.copy())
        or "changed",
    )
    catalog = ToolCatalog(registry, (operation,))
    selection = ToolSelector(catalog).select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.state_change",'
        '"arguments":{"limit":37}}}'
    )
    assert selection is not None

    denied_executor = ToolExecutor(catalog, lambda _selection: False)
    denied_approval = denied_executor.request_approval(selection)
    denied = denied_executor.execute(selection, denied_approval)

    assert not denied.success
    assert denied.requires_approval
    assert received_arguments == []

    approved: list[ToolSelection] = []
    allowed_executor = ToolExecutor(
        catalog, lambda selected: approved.append(selected) or True
    )
    allowed = allowed_executor.execute(
        selection, allowed_executor.request_approval(selection)
    )
    assert allowed.success
    assert received_arguments == [{"limit": 37}]
    assert approved[0].operation is operation
    assert approved[0].arguments == {"limit": 37}


def test_inactive_module_operation_is_not_selectable(tmp_path: Path) -> None:
    registry = make_registry(tmp_path, active=False)
    selector = ToolSelector(ToolCatalog(registry, mock_hardware_operations()))

    with pytest.raises(ToolSelectionError, match="not active"):
        selector.select_from_response(
            '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
            '"arguments":{}}}'
        )


def test_module_failure_is_caught_and_reported(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    operation = ToolOperation(
        "mock_hardware_monitor.fail",
        "mock_hardware_monitor",
        "A test failure.",
        (),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: (_ for _ in ()).throw(RuntimeError("module broke")),
    )
    selection = ToolSelector(ToolCatalog(registry, (operation,))).select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.fail","arguments":{}}}'
    )
    assert selection is not None

    executor = ToolExecutor(
        ToolCatalog(registry, (operation,)), lambda _selection: True
    )
    result = executor.execute(selection, executor.request_approval(selection))

    assert not result.success
    assert "module broke" not in result.message
    assert "Details are recorded" in result.message


def test_executor_rejects_unregistered_operation_objects(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    called: list[bool] = []
    catalog = ToolCatalog(registry, mock_hardware_operations())
    forged = ToolOperation(
        "mock_hardware_monitor.fake_method",
        "mock_hardware_monitor",
        "Not in the catalog.",
        (),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: called.append(True),
    )

    executor = ToolExecutor(catalog, lambda _selection: True)
    forged_selection = ToolSelection(forged, {})
    result = executor.execute(
        forged_selection, executor.request_approval(forged_selection)
    )

    assert not result.success
    assert called == []


def test_executor_rejects_module_disabled_after_selection(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    catalog = ToolCatalog(registry, mock_hardware_operations())
    selection = ToolSelector(catalog).select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
        '"arguments":{}}}'
    )
    assert selection is not None

    executor = ToolExecutor(catalog, lambda _selection: True)
    approval = executor.request_approval(selection)
    registry.disable_module("mock_hardware_monitor")
    result = executor.execute(selection, approval)

    assert not result.success
    assert "no longer available" in result.message


def test_executor_rejects_failed_module(tmp_path: Path) -> None:
    class FailedMonitor(MockHardwareMonitor):
        def initialize(self) -> None:
            raise RuntimeError("initialization failed")

    registry = ModuleRegistry(tmp_path / "data")
    registry.discover([FailedMonitor()])
    status = registry.enable_module("mock_hardware_monitor")
    assert status.state is ModuleLifecycleState.ERROR
    catalog = ToolCatalog(registry, mock_hardware_operations())

    assert catalog.available() == ()


def test_executor_rejects_direct_invalid_arguments(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    calls: list[bool] = []
    operation = ToolOperation(
        "mock_hardware_monitor.set_limit",
        "mock_hardware_monitor",
        "Set a limit.",
        (ToolArgument("limit", "integer"),),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: calls.append(True),
    )
    catalog = ToolCatalog(registry, (operation,))

    executor = ToolExecutor(catalog, lambda _selection: True)
    invalid = ToolSelection(operation, {"limit": True})
    result = executor.execute(invalid, executor.request_approval(invalid))

    assert not result.success
    assert calls == []


def test_approval_is_bound_to_exact_operation_and_arguments(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    calls: list[dict[str, object]] = []
    first = ToolOperation(
        "mock_hardware_monitor.set_limit",
        "mock_hardware_monitor",
        "Set a limit.",
        (ToolArgument("limit", "integer"),),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, arguments: calls.append(arguments.copy()) or "ok",
    )
    second = ToolOperation(
        "mock_hardware_monitor.set_target",
        "mock_hardware_monitor",
        "Set a target.",
        (ToolArgument("limit", "integer"),),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, arguments: calls.append(arguments.copy()) or "ok",
    )
    catalog = ToolCatalog(registry, (first, second))
    selector = ToolSelector(catalog)
    first_selection = selector.select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.set_limit",'
        '"arguments":{"limit":5}}}'
    )
    other_operation = selector.select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.set_target",'
        '"arguments":{"limit":5}}}'
    )
    changed_arguments = ToolSelection(first, {"limit": 6})
    assert first_selection is not None
    assert other_operation is not None
    executor = ToolExecutor(catalog, lambda _selection: True)
    approval = executor.request_approval(first_selection)
    assert approval is not None

    for selection in (other_operation, changed_arguments):
        result = executor.execute(selection, approval)
        assert not result.success
        assert result.requires_approval
    assert calls == []


def test_unrelated_model_operation_is_not_run_without_user_approval(
    tmp_path: Path,
) -> None:
    registry = make_registry(tmp_path)
    calls: list[bool] = []
    operation = ToolOperation(
        "mock_hardware_monitor.read_mock_metrics",
        "mock_hardware_monitor",
        "Read simulated hardware metrics.",
        (),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: calls.append(True),
    )
    catalog = ToolCatalog(registry, (operation,))
    selection = ToolSelector(catalog).select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
        '"arguments":{}}}'
    )
    assert selection is not None
    result = ToolExecutor(catalog, lambda _selection: False).execute(
        selection, None
    )

    assert not result.success
    assert calls == []


def test_invalid_approval_result_fails_closed(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    calls: list[bool] = []
    operation = ToolOperation(
        "mock_hardware_monitor.write",
        "mock_hardware_monitor",
        "Write data.",
        (),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: calls.append(True),
    )
    catalog = ToolCatalog(registry, (operation,))
    selection = ToolSelection(operation, {})
    executor = ToolExecutor(catalog, lambda _selection: True)

    result = executor.execute(selection, object())  # type: ignore[arg-type]

    assert not result.success
    assert calls == []


def test_selector_logs_privacy_safe_outcomes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    selector = ToolSelector(
        ToolCatalog(make_registry(tmp_path), mock_hardware_operations())
    )
    caplog.set_level("INFO", logger="monkey.ai.tools")
    selector.select_from_response("", length_limited=True)
    selector.select_from_response("{not json", length_limited=False)
    selector.select_from_response("A normal answer")
    selector.select_from_response(
        '{"tool_call":{"operation":"mock_hardware_monitor.read_mock_metrics",'
        '"arguments":{}}}'
    )
    with pytest.raises(ToolSelectionError):
        selector.select_from_response('{"tool_call":{}}')

    assert "outcome=EMPTY_RESPONSE length_limited=yes" in caplog.text
    assert "outcome=MALFORMED_JSON length_limited=no" in caplog.text
    assert "outcome=NO_TOOL" in caplog.text
    assert "outcome=VALID_TOOL_CALL" in caplog.text
    assert "outcome=INVALID_CALL" in caplog.text
    assert "not json" not in caplog.text


def test_tool_catalog_does_not_expose_unregistered_methods(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    catalog = ToolCatalog(registry, mock_hardware_operations())
    assert all(
        operation.operation != "mock_hardware_monitor.shutdown"
        for operation in catalog.available()
    )


def test_rejects_invalid_operation_definition(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    invalid = ToolOperation(
        "other_module.do_anything",
        "mock_hardware_monitor",
        "Mismatch ID",
        (),
        ToolRisk.SAFE_READ_ONLY,
        lambda _module, _arguments: None,
    )
    with pytest.raises(ValueError, match="prefix"):
        ToolCatalog(registry, (invalid,))
