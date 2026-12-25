"""Encrypted blob storage for uploaded files (local disk, AES-256-GCM envelope encryption)."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from . import security
from .config import settings
from .models import FileVersion


class SourceUnavailable(Exception):
    """The stored bytes are missing or fail authentication (tampered / wrong key)."""


def _blob_dir() -> Path:
    d = settings.storage_dir / "blobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_new_version(fv: FileVersion, data: bytes, paragraphs: list[dict]) -> None:
    """Encrypts `data` and the extracted paragraphs, writes the blob, fills crypto fields on `fv`.
    `fv.id` must already be set (it is the associated data)."""
    aad = fv.id.encode()
    dek = security.new_dek()
    fv.storage_key = uuid.uuid4().hex
    fv.wrapped_dek = security.wrap_dek(dek, aad)
    path = _blob_dir() / f"{fv.storage_key}.bin"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(security.encrypt(dek, data, b"file:" + aad))
    tmp.replace(path)  # atomic on POSIX
    fv.paragraphs_enc = security.encrypt(dek, json.dumps(paragraphs, ensure_ascii=False).encode(), b"para:" + aad)


def _dek(fv: FileVersion) -> bytes:
    try:
        return security.unwrap_dek(fv.wrapped_dek, fv.id.encode())
    except Exception as exc:  # cryptography.exceptions.InvalidTag
        raise SourceUnavailable("key unwrap failed") from exc


def read_bytes(fv: FileVersion) -> bytes:
    path = _blob_dir() / f"{fv.storage_key}.bin"
    if not path.exists():
        raise SourceUnavailable("blob missing")
    try:
        return security.decrypt(_dek(fv), path.read_bytes(), b"file:" + fv.id.encode())
    except SourceUnavailable:
        raise
    except Exception as exc:
        raise SourceUnavailable("decryption failed") from exc


def read_paragraphs(fv: FileVersion) -> list[dict]:
    if not fv.paragraphs_enc:
        return []
    try:
        return json.loads(security.decrypt(_dek(fv), fv.paragraphs_enc, b"para:" + fv.id.encode()))
    except SourceUnavailable:
        raise
    except Exception as exc:
        raise SourceUnavailable("decryption failed") from exc


def blob_exists(fv: FileVersion) -> bool:
    return (_blob_dir() / f"{fv.storage_key}.bin").exists()
