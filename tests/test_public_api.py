from pawn_storage import (
    AssetLifecycleRecordNotFoundError,
    AssetRecordNotFoundError,
)
from pawn_storage.lifecycle import AssetRecordNotFoundError as LifecycleMissingRecord
from pawn_storage.retrieval import AssetRecordNotFoundError as RetrievalMissingRecord


def test_public_api_exports_distinct_lifecycle_and_retrieval_missing_record_errors():
    assert AssetLifecycleRecordNotFoundError is LifecycleMissingRecord
    assert AssetRecordNotFoundError is RetrievalMissingRecord
    assert AssetLifecycleRecordNotFoundError is not AssetRecordNotFoundError
    from pawn_storage import __all__
    assert __all__.count("AssetLifecycleRecordNotFoundError") == 1
    assert __all__.count("AssetRecordNotFoundError") == 1
