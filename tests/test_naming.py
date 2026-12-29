import pytest

from pawn_storage.naming import unique_stored_filename


ASSET_ONE = "ts-th.fu.mo.ni-bg-img-2912.0001"
ASSET_TWO = "ts-th.fu.mo.ni-bg-img-2912.0002"


def test_same_requested_name_gets_distinct_stored_names_for_distinct_assets():
    first = unique_stored_filename("same-prompt.webp", ASSET_ONE)
    second = unique_stored_filename("same-prompt.webp", ASSET_TWO)

    assert first == f"same-prompt__{ASSET_ONE}.webp"
    assert second == f"same-prompt__{ASSET_TWO}.webp"
    assert first.casefold() != second.casefold()


def test_unique_name_preserves_multi_part_stem_and_extension():
    assert unique_stored_filename("scene.final.tar.gz", ASSET_ONE) == (
        f"scene.final.tar__{ASSET_ONE}.gz"
    )


@pytest.mark.parametrize("name", ["", "../scene.webp", "folder/scene.webp", r"folder\\scene.webp", "bad\x00name"])
def test_unique_name_rejects_unsafe_filename(name):
    with pytest.raises(ValueError):
        unique_stored_filename(name, ASSET_ONE)


def test_unique_name_rejects_invalid_asset_id():
    with pytest.raises(ValueError):
        unique_stored_filename("scene.webp", "not-an-asset-id")
