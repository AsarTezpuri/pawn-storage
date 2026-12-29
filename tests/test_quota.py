import pytest

from pawn_storage import DEFAULT_QUOTA_POLICY, QuotaPolicy


def test_default_policy_uses_exact_decimal_byte_values():
    assert DEFAULT_QUOTA_POLICY.hard_limit_bytes == 800_000_000
    assert DEFAULT_QUOTA_POLICY.warning_thresholds_bytes == (700_000_000, 750_000_000)


def test_measured_usage_includes_active_trash_and_previews():
    assert DEFAULT_QUOTA_POLICY.measured_usage_bytes(
        active_asset_bytes=400_000_000,
        trash_asset_bytes=100_000_000,
        preview_bytes=25_000_000,
    ) == 525_000_000


@pytest.mark.parametrize("usage,expected", [
    (699_999_999, "normal"),
    (700_000_000, "warning"),
    (749_999_999, "warning"),
    (750_000_000, "critical"),
    (799_999_999, "critical"),
    (800_000_000, "full"),
    (850_000_000, "full"),
])
def test_status_threshold_boundaries(usage, expected):
    assert DEFAULT_QUOTA_POLICY.status(usage) == expected


def test_upload_can_fill_but_not_exceed_quota():
    policy = DEFAULT_QUOTA_POLICY
    assert policy.can_accept_upload(100, measured_bytes=799_999_900)
    assert not policy.can_accept_upload(101, measured_bytes=799_999_900)


def test_reservations_reduce_available_capacity():
    policy = DEFAULT_QUOTA_POLICY
    assert policy.remaining_bytes(700_000_000, reserved_bytes=50_000_000) == 50_000_000
    assert not policy.can_accept_upload(1, measured_bytes=700_000_000, reserved_bytes=100_000_000)


def test_new_work_is_blocked_at_limit_including_reservations():
    policy = DEFAULT_QUOTA_POLICY
    assert policy.work_is_allowed(measured_bytes=799_999_999)
    assert not policy.work_is_allowed(measured_bytes=799_999_999, reserved_bytes=1)


@pytest.mark.parametrize("value", [-1, 1.5, True, "10"])
def test_rejects_non_integer_or_negative_byte_values(value):
    with pytest.raises(ValueError):
        DEFAULT_QUOTA_POLICY.remaining_bytes(value)


def test_custom_policy_requires_ordered_thresholds_below_limit():
    with pytest.raises(ValueError):
        QuotaPolicy(100, (80, 70))
