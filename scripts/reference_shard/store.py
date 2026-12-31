"""The storage bucket. Only a clear "not found" means an object is absent; every other failure stops the run."""
from __future__ import annotations

import concurrent.futures as futures
import gzip
import hashlib
import time

from .common import BUCKETS, ENDPOINTS, Stop

WORKERS = 24
KEPT = ("ContentType", "ContentEncoding", "CacheControl", "ContentDisposition", "ContentLanguage")


def plain(data: bytes) -> bytes:
    """The deploy stores pages, styles and text files compressed (Content-Encoding: gzip)."""
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def parallel(function, items, workers: int = WORKERS) -> list:
    items = list(items)
    with futures.ThreadPoolExecutor(workers) as pool:
        return list(pool.map(function, items))


class S3Store:
    def __init__(self, environment: str, client=None):
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3", endpoint_url=ENDPOINTS[environment], region_name="us-east-1",
                config=Config(max_pool_connections=WORKERS * 2, retries={"max_attempts": 5, "mode": "standard"},
                              request_checksum_calculation="when_required",
                              response_checksum_validation="when_required"))
        self.client, self.bucket = client, BUCKETS[environment]
        self.allowed = None     # keys that may be written besides _deploy-state/; None: no restriction

    def allow(self, keys) -> None:
        """The write list from here on. Anything else is refused before it reaches storage."""
        self.allowed = set(keys)

    def _call(self, name: str, missing_ok: bool = False, then=None, **arguments):
        for attempt in range(1, 6):
            try:
                reply = getattr(self.client, name)(Bucket=self.bucket, **arguments)
                # reading a body is part of the attempt: a connection that breaks halfway is retried too
                return then(reply) if then else reply
            except Exception as error:
                # a broken stream carries response=None, a connection error has no response at all
                response = getattr(error, "response", None) or {}
                code = str(response.get("Error", {}).get("Code", ""))
                if missing_ok and code in ("404", "NoSuchKey", "NotFound"):
                    return None
                if attempt == 5:
                    hint = (". Storage answers only from internal networks: is the VPN connected on the runner?"
                            if code in ("403", "AccessDenied", "Forbidden") else "")
                    raise Stop(f"storage {name} failed for {arguments.get('Key', '')!r}: {error}{hint}") from error
                time.sleep(attempt * 3)

    def _pages(self, folder: str, delimiter: str = "") -> tuple[dict[str, str], list[str]]:
        token, found, folders = None, {}, []
        while True:
            extra = {"Delimiter": delimiter} if delimiter else {}
            if token:
                extra["ContinuationToken"] = token
            reply = self._call("list_objects_v2", Prefix=folder, **extra)
            found.update({o["Key"]: o["ETag"].strip('"') for o in reply.get("Contents", [])})
            folders += [p["Prefix"] for p in reply.get("CommonPrefixes", [])]
            if not reply.get("IsTruncated"):
                return found, folders
            token = reply["NextContinuationToken"]

    def listing_in(self, folders: list[tuple[str, str]]) -> dict[str, str]:
        """Keys and ETags of the named (prefix, delimiter) folders only."""
        result = {}
        for found, _ in parallel(lambda f: self._pages(*f), folders):
            result.update(found)
        return result

    def listing(self) -> dict[str, str]:
        """Every key in the bucket with its ETag. Folders two levels down are listed side by side."""
        result, top = self._pages("", "/")
        deeper = []
        for found, folders in parallel(lambda folder: self._pages(folder, "/"), top):
            result.update(found)
            deeper += folders
        for found, _ in parallel(self._pages, deeper):
            result.update(found)
        return result

    def head(self, key: str) -> dict | None:
        reply = self._call("head_object", missing_ok=True, Key=key)
        if reply is None:
            return None
        meta = {name: reply[name] for name in KEPT if reply.get(name)}
        meta["Metadata"] = dict(reply.get("Metadata", {}))
        meta["ETag"] = reply["ETag"].strip('"')
        meta["Length"] = reply.get("ContentLength")
        return meta

    def get(self, key: str) -> bytes | None:
        """The stored bytes (still compressed where stored so), or None if there is no such object."""
        return self._call("get_object", missing_ok=True, Key=key, then=lambda reply: reply["Body"].read())

    def public_read(self, key: str) -> bool:
        grants = self._call("get_object_acl", Key=key).get("Grants", [])
        return any(g.get("Grantee", {}).get("URI", "").endswith("/AllUsers") and g.get("Permission") == "READ"
                   for g in grants)

    def _check(self, key: str) -> None:
        if self.allowed is not None and key not in self.allowed and not key.startswith("_deploy-state/"):
            raise Stop(f"{key} is not on this run's write list; nothing was written to it")

    def _headers(self, meta: dict, public: bool) -> dict:
        arguments = {name: meta[name] for name in KEPT if meta.get(name)}
        arguments["Metadata"] = meta.get("Metadata", {})
        if public:
            arguments["ACL"] = "public-read"
        return arguments

    def put_raw(self, key: str, data: bytes, meta: dict, public: bool) -> str:
        """The checksum storage reports for what it received ("" when it reports none)."""
        self._check(key)
        reply = self._call("put_object", Key=key, Body=data, **self._headers(meta, public))
        return ((reply or {}).get("ETag") or "").strip('"')

    def copy(self, source: str, key: str, meta: dict | None = None, public: bool = False) -> None:
        """Copy inside the bucket: no bytes travel. With meta, the copy gets those headers; without, the source's.
        Access is never copied: the copy is private unless public."""
        self._check(key)
        arguments = {} if meta is None else dict(self._headers(meta, public), MetadataDirective="REPLACE")
        self._call("copy_object", Key=key, CopySource={"Bucket": self.bucket, "Key": source}, **arguments)


def text_of(store, key: str) -> str | None:
    data = store.get(key)
    return None if data is None else plain(data).decode("utf-8")


def stored_form(data: bytes, template: dict) -> tuple[bytes, dict]:
    """Encode new content the way the object it replaces (or one of its kind) is stored."""
    raw = gzip.compress(data, mtime=0) if template.get("ContentEncoding") == "gzip" else data
    meta = {name: value for name, value in template.items() if name != "ETag"}
    meta["Metadata"] = dict(template.get("Metadata", {}), md5chksum=hashlib.md5(raw).hexdigest())
    return raw, meta
