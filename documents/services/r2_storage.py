import os
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings


CONTENT_TYPES = {
    "original": "image/jpeg",
    "webp": "image/webp",
    "thumbnail": "image/webp",
}


def _client():
    endpoint = getattr(settings, "R2_ENDPOINT_URL", None) or os.getenv("R2_ENDPOINT_URL")
    access_key = getattr(settings, "R2_ACCESS_KEY_ID", None) or os.getenv("R2_ACCESS_KEY_ID")
    secret_key = getattr(settings, "R2_SECRET_ACCESS_KEY", None) or os.getenv("R2_SECRET_ACCESS_KEY")
    if not all([endpoint, access_key, secret_key]):
        raise RuntimeError("Cloudflare R2 credentials are not configured.")
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


def bucket_name():
    value = getattr(settings, "R2_BUCKET_NAME", None) or os.getenv("R2_BUCKET_NAME")
    if not value:
        raise RuntimeError("R2_BUCKET_NAME is not configured.")
    return value


def create_upload_urls(document_id, page_number, variants):
    client = _client()
    bucket = bucket_name()
    token = uuid.uuid4().hex
    # New uploads store one optimized WebP object per page. Legacy object
    # keys remain readable through the model's original/thumbnail fields.
    keys = {
        "original": f"documents/{document_id}/{page_number}/{token}/original.jpg",
        "webp": f"documents/{document_id}/{page_number}/{token}/page.webp",
        "thumbnail": f"documents/{document_id}/{page_number}/{token}/thumbnail.webp",
    }
    result = {}
    for variant in variants:
        if variant not in CONTENT_TYPES:
            raise ValueError("Unsupported upload variant.")
        content_type = CONTENT_TYPES[variant]
        key = keys[variant]
        result[variant] = {
            "key": key,
            "url": client.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": bucket,
                    "Key": key,
                    "ContentType": content_type,
                },
                ExpiresIn=600,
                HttpMethod="PUT",
            ),
            "content_type": content_type,
        }
    return result


def object_metadata(key):
    try:
        response = _client().head_object(Bucket=bucket_name(), Key=key)
        return {
            "content_length": int(response.get("ContentLength") or 0),
            "content_type": response.get("ContentType") or "",
        }
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in {"404", "NoSuchKey", "NotFound"}:
            return None
        raise


def object_exists(key):
    return object_metadata(key) is not None


def create_view_url(key, expires=300):
    return _client().generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket_name(), "Key": key},
        ExpiresIn=expires,
    )


def delete_objects(keys):
    """Delete a batch of known object keys from the configured R2 bucket."""
    keys = list(dict.fromkeys(key for key in keys if key))
    if not keys:
        return
    client = _client()
    bucket = bucket_name()
    for offset in range(0, len(keys), 1000):
        batch = keys[offset:offset + 1000]
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
        )
        if response.get("Errors"):
            raise RuntimeError("One or more R2 objects could not be deleted.")
