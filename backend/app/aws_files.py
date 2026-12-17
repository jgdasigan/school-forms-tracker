import os
import re
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import quote
from uuid import uuid4

from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import HTTPException

TRANSFER_LIFETIME = 300
OBJECT_KEY = r"[0-9a-f]{32}"
DOWNLOADABLE_PREFIXES = frozenset({"downloads", "files"})


@lru_cache(maxsize=1)
def file_store():
    import boto3

    client = boto3.client("s3", config=Config(signature_version="s3v4"))
    return S3Files(client, os.environ["SMART_FILES_BUCKET"])


@dataclass(frozen=True)
class PendingUpload:
    # Keep this with the owning record so a caller cannot finalize someone else's upload.
    key: str
    content_type: str
    maximum_bytes: int


@dataclass(frozen=True)
class CheckedUpload:
    data: bytes
    etag: str


def require_key(key: str, prefix: str):
    if not re.fullmatch(fr"{prefix}/{OBJECT_KEY}", key):
        raise ValueError(f"Expected an object key under {prefix}/")


class S3Files:
    def __init__(self, client, bucket: str):
        self.client = client
        self.bucket = bucket

    def start_upload(self, content_type: str, maximum_bytes: int):
        if maximum_bytes < 1:
            raise ValueError("An upload must allow at least one byte")
        upload = PendingUpload(f"uploads/{uuid4().hex}", content_type, maximum_bytes)
        post = self.client.generate_presigned_post(
            Bucket=self.bucket,
            Key=upload.key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", 1, maximum_bytes]],
            ExpiresIn=TRANSFER_LIFETIME,
        )
        return upload, post

    def read_upload(self, upload: PendingUpload):
        require_key(upload.key, "uploads")
        try:
            result = self.client.get_object(Bucket=self.bucket, Key=upload.key)
        except ClientError as error:
            if error.response["Error"]["Code"] in {"NoSuchKey", "NotFound", "404", "AccessDenied", "403"}:
                # S3 returns 403 for a missing object when the runtime cannot list the bucket.
                raise HTTPException(409, "The uploaded file is not available. Upload it and try again.") from error
            raise
        stream = result["Body"]
        try:
            if result["ContentLength"] > upload.maximum_bytes:
                raise HTTPException(413, "The uploaded file exceeds the allowed size.")
            if result["ContentType"] != upload.content_type:
                raise HTTPException(422, "The uploaded file type does not match the requested type.")
            data = stream.read(upload.maximum_bytes + 1)
        finally:
            stream.close()
        if not data:
            raise HTTPException(422, "The uploaded file is empty.")
        if len(data) > upload.maximum_bytes:
            raise HTTPException(413, "The uploaded file exceeds the allowed size.")
        return CheckedUpload(data=data, etag=result["ETag"])

    def promote_upload(self, upload: PendingUpload, checked: CheckedUpload):
        require_key(upload.key, "uploads")
        key = f"files/{uuid4().hex}"
        # A presigned POST can be reused until it expires. Copy only the bytes the caller validated.
        try:
            self.client.copy_object(
                Bucket=self.bucket,
                Key=key,
                CopySource={"Bucket": self.bucket, "Key": upload.key},
                CopySourceIfMatch=checked.etag,
                MetadataDirective="REPLACE",
                ContentType=upload.content_type,
                CacheControl="no-store",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] in {"PreconditionFailed", "412"}:
                raise HTTPException(409, "The upload changed during validation. Upload the file again.") from error
            raise
        return key

    def store_generated(self, data: bytes, content_type: str, *, temporary: bool = False):
        prefix = "downloads" if temporary else "files"
        key = f"{prefix}/{uuid4().hex}"
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type, CacheControl="no-store")
        return key

    def download_url(self, key: str, filename: str, *, inline: bool = False):
        prefix = key.partition("/")[0]
        if prefix not in DOWNLOADABLE_PREFIXES:
            raise ValueError("Expected a saved file or a generated download.")
        require_key(key, prefix)
        return self.client.generate_presigned_url(
            ClientMethod="get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseCacheControl": "no-store",
                "ResponseContentDisposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(filename, safe='')}",
            },
            ExpiresIn=TRANSFER_LIFETIME,
        )
