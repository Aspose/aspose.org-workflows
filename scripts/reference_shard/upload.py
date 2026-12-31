"""Upload built files without listing the whole bucket: what `hugo deploy --maxDeletes 0` does for the folders that
matter. Headers come from the site's [[deployment.matchers]], so there is one place to change them. Nothing is deleted.

`hugo deploy` lists every object first (over 200,000 here, one page after another); this lists only the folders the
files are in, side by side, and sends only what differs."""
from __future__ import annotations

import gzip
import hashlib
import posixpath
import re
import tomllib
from pathlib import Path

from .common import Stop, prefix
from .store import parallel

WORKERS = 48
# What `hugo deploy` stored for each kind of file, read from the bucket. An unknown kind stops the run.
TYPES = {".html": "text/html", ".md": "text/markdown", ".txt": "text/plain", ".xml": "application/rss+xml",
         ".json": "application/json", ".css": "text/css", ".js": "text/javascript", ".png": "image/png",
         ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".svg": "image/svg+xml",
         ".ico": "image/vnd.microsoft.icon", ".woff": "font/woff", ".woff2": "font/woff2",
         ".webp": "image/webp", ".webmanifest": "application/manifest+json", ".pdf": "application/pdf"}


def matchers(config: Path) -> list[tuple[re.Pattern, str, bool]]:
    """[(pattern, cache control, gzip)] in the order the config lists them; the first that matches wins."""
    listed = tomllib.loads(config.read_text(encoding="utf-8")).get("deployment", {}).get("matchers", [])
    if not listed:
        raise Stop(f"{config} has no [[deployment.matchers]]")
    return [(re.compile(m["pattern"]), m.get("cacheControl", ""), bool(m.get("gzip"))) for m in listed]


def gzipped(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)     # no time stamp: the same content gives the same bytes


def is_sitemap(key: str) -> bool:
    """Sitemaps are stored compressed whatever the site's matchers say: about 500 MB plain, 27 times less packed."""
    return posixpath.basename(key) == "sitemap.xml"


def stored(key: str, data: bytes, rules) -> tuple[bytes, dict]:
    """(bytes to store, headers) for a built file."""
    content_type = TYPES.get(posixpath.splitext(key)[1].lower())
    if content_type is None:
        raise Stop(f"no content type is known for {key}")
    cache, compress = next(((c, z) for pattern, c, z in rules if pattern.search(key)), ("", False))
    compress = compress or is_sitemap(key)
    raw = gzipped(data) if compress else data
    meta = {"ContentType": content_type, "Metadata": {"md5chksum": hashlib.md5(raw).hexdigest()}}
    if cache:
        meta["CacheControl"] = cache
    if compress:
        meta["ContentEncoding"] = "gzip"
    return raw, meta


def folders(keys, shard: str, langs: list[str]) -> list[tuple[str, str]]:
    """[(prefix, delimiter)] that together hold every key: the shard's own folders whole, and for any other file only
    the folder it sits in."""
    roots = [f"{prefix(lang)}{shard}/" for lang in langs]
    result = set()
    for key in keys:
        root = next((r for r in roots if key.startswith(r)), None)
        if root:
            result.add((root, ""))
        else:
            parent = posixpath.dirname(key)
            result.add((parent + "/" if parent else "", "/"))
    return sorted(result)


def differing(public: Path, keys: list[str], existing: dict[str, str], rules) -> list[str]:
    """The keys whose stored bytes would change."""
    def differs(key):
        raw, _ = stored(key, (public / key).read_bytes(), rules)
        return existing.get(key) != hashlib.md5(raw).hexdigest()

    return [key for key, different in zip(keys, parallel(differs, keys)) if different]


def upload(store, public: Path, keys: list[str], existing: dict[str, str], rules,
           confirmed: list[str] | None = None) -> list[str]:
    """Send the files that differ, with public read like the rest of the site. Returns the keys sent. Those whose
    checksum storage reported back as the bytes sent are added to confirmed."""
    changed = differing(public, keys, existing, rules)
    if not changed:
        return []
    visible = store.public_read("index.html")     # the site's own access rule, copied rather than assumed

    def send(key):
        raw, meta = stored(key, (public / key).read_bytes(), rules)
        if store.put_raw(key, raw, meta, visible) == hashlib.md5(raw).hexdigest() and confirmed is not None:
            confirmed.append(key)

    parallel(send, changed, WORKERS)
    return changed
