import pytest

from pawn_storage import AssetId


def test_parses_and_round_trips_approved_example():
    value = "ts-th.fu.mo.ni-bg-img-2912.0001"
    parsed = AssetId.parse(value)
    assert parsed.project_code == "ts"
    assert parsed.story_code == "th.fu.mo.ni"
    assert parsed.purpose_code == "bg"
    assert parsed.file_type_code == "img"
    assert parsed.day == 29 and parsed.month == 12
    assert parsed.serial == 1
    assert str(parsed) == value


@pytest.mark.parametrize("value", [
    "ts-sh-bg-img-0101.0001",
    "coc-ab.cd-ob-vid-2902.10000",
    "ts-عس.من-bg-img-2912.0001",
])
def test_accepts_shared_scope_long_serials_and_unicode_story_codes(value):
    assert str(AssetId.parse(value)) == value


@pytest.mark.parametrize("value", [
    "",
    "TS-th.fu-bg-img-2912.0001",
    "ts-th.fu-bg-img-2912.001",
    "ts-t-bg-img-2912.0001",
    "ts-th.fu-bg-img-2912.0000",
    "ts-th.fu-bg-img-3212.0001",
    "ts-th.fu-bg-img-0113.0001",
    "ts-th.fu-bgg-img-2912.0001",
    "ts-th.fu-bg-image-2912.0001",
    "ts-t.fu-bg-img-2912.0001",
])
def test_rejects_malformed_ids(value):
    with pytest.raises(ValueError):
        AssetId.parse(value)


def test_rejects_non_string_input():
    with pytest.raises(ValueError):
        AssetId.parse(None)


def test_accepts_leap_day_without_inventing_a_year():
    assert AssetId.parse("ts-th.fu-bg-img-2902.0001").day == 29
