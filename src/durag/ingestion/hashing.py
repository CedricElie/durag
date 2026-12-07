"""SHA-256 content hashing utilities (WBS 2.2)."""

from __future__ import annotations

import hashlib
from typing import BinaryIO

CHUNK_SIZE = 1024 * 1024  # 1 MiB


def compute_sha256_bytes(data: bytes) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def compute_sha256_stream(stream: BinaryIO, chunk_size: int = CHUNK_SIZE) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a binary stream."""
    digest = hashlib.sha256()
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        digest.update(chunk)
    return digest.hexdigest()
