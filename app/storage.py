import os
from typing import Optional

import boto3
from botocore.config import Config


R2_ENDPOINT = os.getenv("R2_ENDPOINT", "").strip()
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
R2_BUCKET = os.getenv("R2_BUCKET", "").strip()
R2_PUBLIC_BASE_URL = os.getenv("R2_PUBLIC_BASE_URL", "").strip()
R2_PREFIX = os.getenv("R2_PREFIX", "renders").strip().strip("/")
R2_PRESIGN_TTL = int(os.getenv("R2_PRESIGN_TTL", "604800"))


def is_r2_configured() -> bool:
    return all([R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET])


def _client():
    if not is_r2_configured():
        raise RuntimeError("R2 is not configured.")
    return boto3.client(
        "s3",
        endpoint_url=R2_ENDPOINT,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


def upload_file(local_path: str, key: Optional[str] = None, content_type: str = "video/mp4") -> str:
    client = _client()
    file_key = key or os.path.basename(local_path)
    if R2_PREFIX:
        file_key = f"{R2_PREFIX}/{file_key}"
    client.upload_file(
        local_path,
        R2_BUCKET,
        file_key,
        ExtraArgs={"ContentType": content_type},
    )

    if R2_PUBLIC_BASE_URL:
        return f"{R2_PUBLIC_BASE_URL.rstrip('/')}/{file_key}"

    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": R2_BUCKET, "Key": file_key},
        ExpiresIn=R2_PRESIGN_TTL,
    )
