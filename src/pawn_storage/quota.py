"""Pure integer-byte quota calculations."""

from __future__ import annotations

from dataclasses import dataclass


def _require_non_negative_integer(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer number of bytes")


@dataclass(frozen=True, slots=True)
class QuotaPolicy:
    """Logical quota policy; all values are integer bytes."""

    hard_limit_bytes: int = 800_000_000
    warning_thresholds_bytes: tuple[int, int] = (700_000_000, 750_000_000)

    def __post_init__(self) -> None:
        _require_non_negative_integer("hard_limit_bytes", self.hard_limit_bytes)
        if self.hard_limit_bytes == 0:
            raise ValueError("hard_limit_bytes must be greater than zero")
        if not isinstance(self.warning_thresholds_bytes, tuple) or len(self.warning_thresholds_bytes) != 2:
            raise ValueError("exactly two warning thresholds are required")
        first, second = self.warning_thresholds_bytes
        _require_non_negative_integer("first warning threshold", first)
        _require_non_negative_integer("second warning threshold", second)
        if not 0 < first < second < self.hard_limit_bytes:
            raise ValueError("warning thresholds must be ordered below the hard limit")

    def measured_usage_bytes(
        self, *, active_asset_bytes: int = 0, trash_asset_bytes: int = 0, preview_bytes: int = 0
    ) -> int:
        """Sum active, Trash and stored preview bytes."""
        values = {
            "active_asset_bytes": active_asset_bytes,
            "trash_asset_bytes": trash_asset_bytes,
            "preview_bytes": preview_bytes,
        }
        for name, value in values.items():
            _require_non_negative_integer(name, value)
        return sum(values.values())

    def remaining_bytes(self, measured_bytes: int, reserved_bytes: int = 0) -> int:
        _require_non_negative_integer("measured_bytes", measured_bytes)
        _require_non_negative_integer("reserved_bytes", reserved_bytes)
        return max(0, self.hard_limit_bytes - measured_bytes - reserved_bytes)

    def can_accept_upload(
        self, incoming_bytes: int, *, measured_bytes: int, reserved_bytes: int = 0
    ) -> bool:
        """Return whether an upload fits without exceeding the hard limit."""
        for name, value in (
            ("incoming_bytes", incoming_bytes),
            ("measured_bytes", measured_bytes),
            ("reserved_bytes", reserved_bytes),
        ):
            _require_non_negative_integer(name, value)
        return measured_bytes + reserved_bytes + incoming_bytes <= self.hard_limit_bytes

    def work_is_allowed(self, *, measured_bytes: int, reserved_bytes: int = 0) -> bool:
        """Return false once usage plus reservations reaches the hard limit."""
        _require_non_negative_integer("measured_bytes", measured_bytes)
        _require_non_negative_integer("reserved_bytes", reserved_bytes)
        return measured_bytes + reserved_bytes < self.hard_limit_bytes

    def status(self, measured_bytes: int, reserved_bytes: int = 0) -> str:
        """Return normal, warning, critical or full."""
        _require_non_negative_integer("measured_bytes", measured_bytes)
        _require_non_negative_integer("reserved_bytes", reserved_bytes)
        usage = measured_bytes + reserved_bytes
        if usage >= self.hard_limit_bytes:
            return "full"
        if usage >= self.warning_thresholds_bytes[1]:
            return "critical"
        if usage >= self.warning_thresholds_bytes[0]:
            return "warning"
        return "normal"


DEFAULT_QUOTA_POLICY = QuotaPolicy()
