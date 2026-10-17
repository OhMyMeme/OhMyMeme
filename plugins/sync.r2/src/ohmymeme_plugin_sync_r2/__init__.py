import logging

from ohmymeme.core.plugins.network_config import SyncError, validate_sync_config

logger = logging.getLogger(__name__)


class R2Backend:
    provider_id = "sync.r2"

    def __init__(self, config, secrets):
        # Keep only R2 session configuration and operation-owned credentials.
        self.config = validate_sync_config(self.provider_id, config)
        self.secrets = secrets
        self.client = None
        self.bucket = config.bucket
        prefix = config.path.strip("/")
        self.prefix = prefix + "/" if prefix else ""
        self.multipart_threshold = max(5242880, config.multipart_threshold)
        self.multipart_part_size = max(5242880, config.multipart_part_size)

    def connect(self):
        # R2 owns its credentials, endpoint and SigV4/auto-region construction.
        import boto3
        from botocore.config import Config

        self.close()
        access = self.secrets.get("access_key_id")
        secret = self.secrets.get("secret_access_key")
        if not access or not secret:
            raise SyncError("R2 credentials not configured")
        endpoint = self.config.endpoint or (
            "https://%s.r2.cloudflarestorage.com" % self.config.account_id
        )
        try:
            self.client = boto3.client(
                "s3",
                endpoint_url=endpoint,
                region_name=self.config.region,
                aws_access_key_id=access,
                aws_secret_access_key=secret,
                config=Config(
                    signature_version="s3v4",
                    s3={
                        "payload_signing_enabled": False,
                        "addressing_style": self.config.addressing_style,
                    },
                ),
            )
        except Exception as error:
            raise SyncError("R2 connect failed: %s" % error) from error

    def _key(self, path):
        # Prefix each object key exactly once.
        return self.prefix + path.lstrip("/")

    def ensure_remote_dir(self, path):
        # Object storage requires no directory creation.
        pass

    def upload_file(self, local_path, remote_path):
        # Bound memory to one part for multipart uploads and abort on failure.
        try:
            key = self._key(remote_path)
            if local_path.stat().st_size < self.multipart_threshold:
                self.client.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=local_path.read_bytes(),
                    ContentType="application/octet-stream",
                )
                return True
            upload_id = self.client.create_multipart_upload(
                Bucket=self.bucket, Key=key, ContentType="application/octet-stream"
            )["UploadId"]
            parts = []
            try:
                with open(local_path, "rb") as stream:
                    while data := stream.read(self.multipart_part_size):
                        number = len(parts) + 1
                        response = self.client.upload_part(
                            Bucket=self.bucket,
                            Key=key,
                            PartNumber=number,
                            UploadId=upload_id,
                            Body=data,
                        )
                        parts.append({"ETag": response["ETag"], "PartNumber": number})
                self.client.complete_multipart_upload(
                    Bucket=self.bucket,
                    Key=key,
                    UploadId=upload_id,
                    MultipartUpload={"Parts": parts},
                )
            except Exception:
                self.client.abort_multipart_upload(
                    Bucket=self.bucket, Key=key, UploadId=upload_id
                )
                raise
            return True
        except Exception:
            logger.warning("upload failed %s", remote_path)
            return False

    def download_file(self, remote_path, local_path):
        # Always release the response body, including failed reads.
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            body = self.client.get_object(
                Bucket=self.bucket, Key=self._key(remote_path)
            )["Body"]
            try:
                raw = body.read()
            finally:
                body.close()
            local_path.write_bytes(raw)
            return True
        except Exception:
            logger.warning("download failed %s", remote_path)
            return False

    def file_exists(self, path):
        # Preserve GET fallback for endpoints that reject HEAD.
        key = self._key(path)
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:
            try:
                self.client.get_object(Bucket=self.bucket, Key=key)["Body"].close()
                return True
            except Exception:
                return False

    def delete_file(self, path):
        # Preserve idempotent deletion and the boolean failure sentinel.
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(path))
            return True
        except Exception:
            logger.warning("delete failed %s", path)
            return False

    def list_files(self, path):
        # Reject truncated listings with missing or repeated pagination tokens.
        prefix = self._key(path)
        if prefix and not prefix.endswith("/"):
            prefix += "/"
        keys, tokens = [], set()
        kwargs = {"Bucket": self.bucket, "Prefix": prefix}
        while True:
            response = self.client.list_objects_v2(**kwargs)
            keys.extend(
                obj["Key"][len(prefix) :]
                for obj in response.get("Contents", [])
                if not obj["Key"].endswith("/")
            )
            if not response.get("IsTruncated"):
                return keys
            token = response.get("NextContinuationToken")
            if not isinstance(token, str) or not token or token in tokens:
                raise SyncError("S3 listing: invalid continuation token")
            tokens.add(token)
            kwargs["ContinuationToken"] = token

    def test_connection(self):
        # Preserve the client-construction-only connection probe.
        pass

    def close(self):
        # Release the SDK HTTP pool once.
        client, self.client = self.client, None
        if client is not None:
            client.close()


class Plugin:
    provider_id = "sync.r2"
    api_version = 1

    def start(self, context):
        # Activation never opens an ambient or shared S3 connection.
        pass

    def stop(self):
        # Host operation adapters own independent backend lifetimes.
        pass

    def create_backend(self, config, secrets):
        # The R2 distribution owns every backend operation.
        return R2Backend(config, secrets)


def create_plugin():
    # Every invocation returns a distinct provider instance.
    return Plugin()
