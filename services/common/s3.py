"""Object storage on S3. Credentials come from the task role, never from settings."""

import asyncio

from services.common.config import settings


class S3Store:
    name = "s3"

    def __init__(self, bucket: str | None = None, client=None) -> None:
        self._bucket = bucket or settings.s3_bucket
        if not self._bucket:
            raise ValueError("OBJECT_STORE=s3 needs S3_BUCKET")
        if client is None:
            import boto3

            client = boto3.client("s3", region_name=settings.aws_region)
        self._client = client

    async def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> str:
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            ServerSideEncryption="aws:kms",
        )
        return key

    async def get(self, key: str) -> bytes:
        def _read() -> bytes:
            return self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()

        return await asyncio.to_thread(_read)

    async def exists(self, key: str) -> bool:
        def _head() -> bool:
            try:
                self._client.head_object(Bucket=self._bucket, Key=key)
            except Exception as exc:  # botocore ClientError: only "missing" means False
                code = getattr(exc, "response", {}).get("Error", {}).get("Code")
                if code in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise
            return True

        return await asyncio.to_thread(_head)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
