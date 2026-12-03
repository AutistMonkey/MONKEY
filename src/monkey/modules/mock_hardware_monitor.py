"""A deterministic hardware-monitor fixture that reads no real sensors."""

from monkey.module_registry import ModuleHealth


class MockHardwareMonitor:
    """Provide simulated readings for registry integration and CLI testing."""

    module_id = "mock_hardware_monitor"
    name = "Mock Hardware Monitor"
    version = "1.0.0"
    description = "Provides simulated hardware readings; accesses no sensors."
    capabilities = ("hardware_monitor.read_mock_metrics",)

    def __init__(self) -> None:
        self._active = False

    def initialize(self) -> None:
        """Mark the mock monitor ready."""
        self._active = True

    def shutdown(self) -> None:
        """Stop the mock monitor."""
        self._active = False

    def health_check(self) -> ModuleHealth:
        """Report fixture health without inspecting actual hardware."""
        return ModuleHealth(
            healthy=self._active,
            message="Mock monitor is active." if self._active else "Mock monitor is stopped.",
            details={"sensor_access": False},
        )

    def read_mock_metrics(self) -> dict[str, float]:
        """Return fixed simulated readings when the module is active."""
        if not self._active:
            raise RuntimeError("Mock Hardware Monitor is not active.")
        return {"cpu_usage_percent": 24.0, "gpu_temperature_celsius": 42.0}
