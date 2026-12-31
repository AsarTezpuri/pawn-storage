from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

import pytest

from pawn_storage import CreatorIdentity, ProjectRegistration, ProjectStatus, QuotaPolicy


NOW = datetime(2026, 12, 29, 2, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def make_registration(**changes):
    values = dict(
        project_id="talesmith",
        project_code="ts",
        repository_owner="codistic-pawn",
        repository_name="ResourceMason-TS",
        default_branch="main",
        required_paths=("assets", "previews", "registry/records", "registry/indexes", "registry/state", "audit", "operations/envelopes", "operations/manifests", "operations/bulk-results"),
        quota_policy=QuotaPolicy(800_000_000, (700_000_000, 750_000_000)),
        timezone="Asia/Kolkata",
        allowed_purpose_codes=("bg", "ch", "ob", "pr", "tx", "ef", "ic", "un"),
        allowed_file_type_codes=("img", "vid", "aud", "sub", "doc", "prj"),
        status=ProjectStatus.ACTIVE,
        created_at=NOW,
        updated_at=NOW,
    )
    values.update(changes)
    return ProjectRegistration(**values)


def test_registration_round_trips_through_dict_and_json():
    registration = make_registration()
    assert ProjectRegistration.from_dict(registration.to_dict()) == registration
    assert ProjectRegistration.from_json(registration.to_json()) == registration
    assert registration.to_json() == registration.to_json()


def test_creator_identity_round_trips_and_is_optional_for_existing_registrations():
    identity = CreatorIdentity("https://identity.example", "creator-001")
    registration = make_registration(creator_identity=identity)
    assert ProjectRegistration.from_dict(registration.to_dict()) == registration
    assert ProjectRegistration.from_json(registration.to_json()).creator_identity == identity
    assert make_registration().creator_identity is None


@pytest.mark.parametrize("issuer,subject", [("", "creator"), ("issuer", ""), (None, "creator")])
def test_creator_identity_rejects_incomplete_fields(issuer, subject):
    with pytest.raises(ValueError):
        CreatorIdentity(issuer, subject)


def test_registration_is_immutable():
    registration = make_registration()
    with pytest.raises(FrozenInstanceError):
        registration.status = ProjectStatus.SUSPENDED


def test_serialization_preserves_timezone_and_quota_bytes():
    data = make_registration().to_dict()
    assert data["timezone"] == "Asia/Kolkata"
    assert data["quota_policy"] == {
        "hard_limit_bytes": 800_000_000,
        "warning_thresholds_bytes": [700_000_000, 750_000_000],
    }
    assert ProjectRegistration.from_dict(data).created_at.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize(
    "changes",
    [
        {"project_id": "Bad ID"},
        {"project_id": "x"},
        {"project_code": "TS"},
        {"repository_owner": "../owner"},
        {"repository_name": "bad/name"},
        {"default_branch": "../main"},
        {"default_branch": "feature//name"},
        {"required_paths": ("assets", "../escape")},
        {"required_paths": ("assets", "assets")},
        {"required_paths": ()},
        {"timezone": "Not/A_Real_Zone"},
        {"allowed_purpose_codes": ("bg", "bg")},
        {"allowed_purpose_codes": ("BG",)},
        {"allowed_file_type_codes": ("image",)},
        {"status": "active"},
        {"created_at": datetime(2026, 12, 29, 2, 0)},
        {"updated_at": NOW - timedelta(seconds=1)},
        {"quota_policy": {"hard_limit_bytes": 10}},
    ],
)
def test_rejects_invalid_registration_fields(changes):
    with pytest.raises(ValueError):
        make_registration(**changes)


def test_rejects_unknown_schema_version_and_unknown_fields():
    data = make_registration().to_dict()
    data["schema_version"] = 2
    with pytest.raises(ValueError):
        ProjectRegistration.from_dict(data)

    data = make_registration().to_dict()
    data["unexpected"] = True
    with pytest.raises(ValueError):
        ProjectRegistration.from_dict(data)


def test_rejects_non_integer_schema_versions():
    for version in (True, 1.0, "1"):
        with pytest.raises(ValueError):
            make_registration(schema_version=version)


def test_rejects_malformed_json():
    with pytest.raises(ValueError):
        ProjectRegistration.from_json("{not-json")
