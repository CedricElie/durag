"""MinIO object storage adapter (WBS 2.3, 2.7)."""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class StoredObjectInfo:
    """Metadata returned after storing or inspecting an object in MinIO."""

    bucket: str
    object_key: str
    version_id: str | None
    etag: str | None
    size_bytes: int | None = None
    content_type: str | None = None


class ObjectStore(Protocol):
    """Minimal object storage interface for ingestion and event verification."""

    def put_object(
        self,
        bucket: str,
        object_key: str,
        data: bytes,
        content_type: str,
    ) -> StoredObjectInfo: ...

    def stat_object(
        self,
        bucket: str,
        object_key: str,
        version_id: str | None = None,
    ) -> StoredObjectInfo | None: ...

    def get_object(
        self,
        bucket: str,
        object_key: str,
        version_id: str | None = None,
    ) -> bytes: ...

    def delete_object(
        self,
        bucket: str,
        object_key: str,
        version_id: str | None = None,
    ) -> bool: ...


class MinIOObjectStore:
    """Concrete MinIO S3 object store backed by the official minio SDK."""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        *,
        secure: bool = False,
    ) -> None:
        from minio import Minio

        self._client = Minio(
            endpoint=endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
        )

    def put_object(
        self,
        bucket: str,
        object_key: str,
        data: bytes,
        content_type: str,
    ) -> StoredObjectInfo:
        result = self._client.put_object(
            bucket_name=bucket,
            object_name=object_key,
            data=io.BytesIO(data),
            length=len(data),
            content_type=content_type,
        )
        return StoredObjectInfo(
            bucket=bucket,
            object_key=object_key,
            version_id=result.version_id,
            etag=result.etag,
            size_bytes=len(data),
            content_type=content_type,
        )

    def stat_object(
        self,
        bucket: str,
        object_key: str,
        version_id: str | None = None,
    ) -> StoredObjectInfo | None:
        from minio.error import S3Error

        try:
            stat = self._client.stat_object(
                bucket_name=bucket,
                object_name=object_key,
                version_id=version_id,
            )
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchObject", "NoSuchVersion", "NoSuchBucket"}:
                return None
            raise

        return StoredObjectInfo(
            bucket=bucket,
            object_key=object_key,
            version_id=stat.version_id,
            etag=stat.etag,
            size_bytes=stat.size,
            content_type=stat.content_type,
        )

    def get_object(
        self,
        bucket: str,
        object_key: str,
        version_id: str | None = None,
    ) -> bytes:
        response = self._client.get_object(
            bucket_name=bucket,
            object_name=object_key,
            version_id=version_id,
        )
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    def delete_object(
        self,
        bucket: str,
        object_key: str,
        version_id: str | None = None,
    ) -> bool:
        from minio.error import S3Error

        try:
            self._client.remove_object(
                bucket_name=bucket,
                object_name=object_key,
                version_id=version_id,
            )
            return True
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchObject", "NoSuchVersion", "NoSuchBucket"}:
                return False
            raise
