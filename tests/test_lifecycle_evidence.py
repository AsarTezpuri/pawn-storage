import pytest

from pawn_storage.lifecycle_evidence import BulkManifestBinding


def test_bulk_manifest_binding_accepts_canonical_asset_id():
    binding = BulkManifestBinding(
        manifest_id="manifest-0001",
        manifest_digest="a" * 64,
        target_count=1,
        target_asset_id="ts-th.fu.mo.ni-bg-img-2912.0001",
        target_expected_revision=1,
        transition="active_to_trash",
    )

    assert binding.target_asset_id == "ts-th.fu.mo.ni-bg-img-2912.0001"


@pytest.mark.parametrize("asset_id", ["not-an-asset-id", "../outside", None])
def test_bulk_manifest_binding_rejects_noncanonical_asset_id_generically(asset_id):
    with pytest.raises(ValueError, match="canonical Asset ID"):
        BulkManifestBinding(
            manifest_id="manifest-0001",
            manifest_digest="a" * 64,
            target_count=1,
            target_asset_id=asset_id,
            target_expected_revision=1,
            transition="active_to_trash",
        )
