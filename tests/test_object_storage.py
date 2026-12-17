"""Fail-closed tests for optional Neon object storage configuration."""
from __future__ import annotations

import pytest

from app.services.object_storage import (
    NeonObjectStorage,
    ObjectStorageNotConfigured,
)


def test_neon_object_storage_is_disabled_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = NeonObjectStorage()
    monkeypatch.setattr(storage, "bucket", None)
    monkeypatch.setattr(storage, "endpoint", None)
    monkeypatch.setattr(storage, "region", None)
    monkeypatch.setattr(storage, "access_key", None)
    monkeypatch.setattr(storage, "secret_key", None)

    assert storage.configured is False
    with pytest.raises(ObjectStorageNotConfigured):
        storage._client()


def test_neon_object_storage_requires_every_s3_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = NeonObjectStorage()
    monkeypatch.setattr(storage, "bucket", "case-uploads")
    monkeypatch.setattr(storage, "endpoint", "https://storage.example.invalid")
    monkeypatch.setattr(storage, "region", "us-east-1")
    monkeypatch.setattr(storage, "access_key", "test-access")
    monkeypatch.setattr(storage, "secret_key", None)

    assert storage.configured is False
    with pytest.raises(ObjectStorageNotConfigured):
        storage._client()
