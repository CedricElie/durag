"""File validation, content signature detection, and object key generation (WBS 2.1, 2.3)."""

from __future__ import annotations

import io
import os
import re
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone

DEFAULT_MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MiB

ALLOWED_EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".xlsx": "xlsx",
}

MIME_BY_TYPE = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

PDF_MAGIC = b"%PDF-"
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ValidationResult:
    """Result of validating an uploaded document."""

    accepted: bool
    document_type: str | None = None
    detected_mime: str | None = None
    size_bytes: int = 0
    reason: str | None = None


def sanitize_filename(filename: str, max_length: int = 120) -> str:
    """Normalize an untrusted filename into a safe object key suffix."""
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    if not base:
        base = "document"
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = "document"
    if len(cleaned) > max_length:
        root, ext = os.path.splitext(cleaned)
        keep = max(1, max_length - len(ext))
        cleaned = f"{root[:keep]}{ext}"
    return cleaned


def build_object_key(
    document_type: str,
    original_filename: str,
    *,
    now: datetime | None = None,
    doc_uuid: str | None = None,
) -> str:
    """Build canonical MinIO object key: originals/<type>/YYYY/MM/DD/<uuid>_<safe-name>."""
    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    safe_name = sanitize_filename(original_filename)
    uid = doc_uuid or str(uuid.uuid4())
    return (
        f"originals/{document_type}/"
        f"{utc_now.year:04d}/{utc_now.month:02d}/{utc_now.day:02d}/"
        f"{uid}_{safe_name}"
    )


def detect_document_type(data: bytes) -> tuple[str | None, str | None]:
    """Detect document type from content magic bytes and internal OOXML structure."""
    if data.startswith(PDF_MAGIC):
        return "pdf", MIME_BY_TYPE["pdf"]

    if any(data.startswith(sig) for sig in ZIP_MAGICS):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
        except (zipfile.BadZipFile, OSError):
            return None, None

        if "word/document.xml" in names:
            return "docx", MIME_BY_TYPE["docx"]
        if "xl/workbook.xml" in names:
            return "xlsx", MIME_BY_TYPE["xlsx"]

    return None, None


def validate_document(
    filename: str,
    data: bytes,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> ValidationResult:
    """Validate file size, extension allowlist, and actual binary content signature."""
    size_bytes = len(data)
    if size_bytes == 0:
        return ValidationResult(
            accepted=False,
            size_bytes=0,
            reason="File is empty (0 bytes).",
        )

    if size_bytes > max_file_size_bytes:
        return ValidationResult(
            accepted=False,
            size_bytes=size_bytes,
            reason=(
                f"File size ({size_bytes} bytes) exceeds maximum allowed limit "
                f"({max_file_size_bytes} bytes)."
            ),
        )

    ext = os.path.splitext(os.path.basename((filename or "").replace("\\", "/")))[1].lower()
    expected_type = ALLOWED_EXTENSIONS.get(ext)
    if expected_type is None:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS.keys()))
        return ValidationResult(
            accepted=False,
            size_bytes=size_bytes,
            reason=f"Unsupported file extension '{ext or '<none>'}'. Allowed: {allowed}.",
        )

    detected_type, detected_mime = detect_document_type(data)
    if detected_type is None or detected_mime is None:
        return ValidationResult(
            accepted=False,
            size_bytes=size_bytes,
            reason=(
                f"Content signature does not match a supported document format "
                f"(expected {expected_type.upper()})."
            ),
        )

    if detected_type != expected_type:
        return ValidationResult(
            accepted=False,
            document_type=detected_type,
            detected_mime=detected_mime,
            size_bytes=size_bytes,
            reason=(
                f"File extension '{ext}' does not match detected content type "
                f"'{detected_type}'."
            ),
        )

    return ValidationResult(
        accepted=True,
        document_type=detected_type,
        detected_mime=detected_mime,
        size_bytes=size_bytes,
    )
