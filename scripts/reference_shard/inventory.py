"""What storage already holds, so that a run does not have to ask for it.

    _deploy-state/stored/<family>/<platform>.json.gz   {"epoch", "rules", "keys": {key: hash of the content}}
    _deploy-state/stored/_shared.json.gz               {"epoch", "keys": {key: storage checksum}} of shared files
    _deploy-state/stored/_epoch.json.gz                {"epoch"}: a full run changes it, so every inventory is void

A shard's inventory is marked dirty before its upload and written again only after the upload was checked, so a run
that stops in between makes the next one compare with storage. Nothing is ever deleted from the bucket, so a key that
is known to exist stays existing. Writers that bypass these scripts are found by the deep verify."""
from __future__ import annotations

import gzip
import hashlib
import json

from . import upload
from .ledger import ROOT, encode
from .store import parallel, plain

WORKERS = 48


def content_hash(data: bytes) -> str:
    return hashlib.sha256(plain(data)).hexdigest()[:20]


def rules_hash(rules) -> str:
    """Changes when the headers or compression an upload would set change: then everything is sent again."""
    described = [[pattern.pattern, cache, compress] for pattern, cache, compress in rules]
    return hashlib.sha256(encode([described, upload.TYPES])).hexdigest()[:20]


def _key(name: str) -> str:
    return f"{ROOT}stored/{name}.json.gz"


def _read(store, name: str) -> dict | None:
    data = store.get(_key(name))
    return None if data is None else json.loads(gzip.decompress(data))


def _write(store, name: str, value: dict) -> None:
    store.put_raw(_key(name), gzip.compress(encode(value), mtime=0), {"ContentType": "application/gzip"}, False)


def epoch(store) -> str:
    return (_read(store, "_epoch") or {}).get("epoch", "")


def invalidate(store, value: str) -> None:
    _write(store, "_epoch", {"epoch": value})


def shard_keys(store, shard: str, rules) -> dict[str, str] | None:
    """{key: content hash} of a shard in storage, or None if only storage itself can say."""
    value = _read(store, shard)
    if not value or value.get("dirty") or value.get("epoch") != epoch(store) or value.get("rules") != rules_hash(rules):
        return None
    return value["keys"]


def mark_dirty(store, shard: str) -> None:
    _write(store, shard, {"dirty": True})


def save_shard(store, shard: str, rules, keys: dict[str, str]) -> None:
    _write(store, shard, {"epoch": epoch(store), "rules": rules_hash(rules), "keys": keys})


def shared(store) -> dict[str, str]:
    value = _read(store, "_shared")
    return value["keys"] if value and value.get("epoch") == epoch(store) else {}


def existing(store, keys: list[str], known: dict[str, str]) -> dict[str, str]:
    """{key: storage checksum} of those keys that exist. Only keys not in `known` are asked for."""
    unknown = sorted(k for k in keys if k not in known)
    found = {k: known[k] for k in keys if k in known}
    for key, meta in zip(unknown, parallel(store.head, unknown, WORKERS)):
        if meta:
            found[key] = meta["ETag"]
    return found


def save_shared(store, found: dict[str, str]) -> None:
    before = shared(store)
    after = before | found
    if after != before:
        _write(store, "_shared", {"epoch": epoch(store), "keys": after})
