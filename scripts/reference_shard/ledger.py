"""What is published, kept in the bucket under _deploy-state/ (private objects).

    releases/<shard or _site>/<hash>.json.gz   one record, named after its content, never rewritten
    history/<number>.json                      every earlier state
    current.json                               {"number", "site": record id, "shards": {shard: {"release", "commit"}}}

Writing current.json is the commit point: a release counts only once it is named there."""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from .common import Stop
from .store import parallel

ROOT = "_deploy-state/"
CURRENT = ROOT + "current.json"
PUBLISHED = ROOT + "published.json"
SITE = "_site"
JSON = {"ContentType": "application/json"}


def encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def release_key(name: str, identifier: str) -> str:
    return f"{ROOT}releases/{name}/{identifier}.json.gz"


class Ledger:
    def __init__(self, store, cache: Path | None = None):
        """cache: a folder to keep records in. A record is named after its content, so a kept copy never goes stale."""
        self.store, self.cache = store, cache

    def state(self) -> dict | None:
        data = self.store.get(CURRENT)
        return None if data is None else json.loads(data)

    def put(self, name: str, record: dict) -> str:
        """Store a record and return its id. The same content gives the same id, so a re-run writes nothing new."""
        data = encode(record)
        identifier = hashlib.sha256(data).hexdigest()[:20]
        key = release_key(name, identifier)
        if self.store.head(key) is None:
            self.store.put_raw(key, gzip.compress(data, mtime=0), {"ContentType": "application/gzip"}, False)
        self.get(name, identifier, cached=False)        # what is in storage, not what is kept here
        return identifier

    def get(self, name: str, identifier: str, cached: bool = True) -> dict:
        kept = self.cache / name.replace("/", "--") / f"{identifier}.json" if self.cache else None
        if cached and kept and kept.is_file():
            plain = kept.read_bytes()
            if hashlib.sha256(plain).hexdigest()[:20] == identifier:
                return json.loads(plain)
        data = self.store.get(release_key(name, identifier))
        if data is None:
            raise Stop(f"the ledger names a record that is not there: {name} {identifier}")
        plain = gzip.decompress(data)
        if hashlib.sha256(plain).hexdigest()[:20] != identifier:
            raise Stop(f"the record {name} {identifier} is damaged")
        if kept:
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(plain)
        return json.loads(plain)

    def get_many(self, wanted: dict[str, str]) -> dict[str, dict]:
        """{name: record} for {name: id}, fetched side by side."""
        names = sorted(wanted)
        return dict(zip(names, parallel(lambda name: self.get(name, wanted[name]), names)))

    def published(self) -> dict[str, dict]:
        """{key: {"plain": hash of the content, "etag": storage checksum}} of the global files as last published."""
        data = self.store.get(PUBLISHED)
        return {} if data is None else json.loads(data)

    def note_published(self, files: dict[str, dict]) -> None:
        self.store.put_raw(PUBLISHED, encode(files), JSON, False)

    def records(self, state: dict) -> tuple[dict, dict, dict]:
        """(site record, {shard: record}, {shard: content commit}) of a state."""
        shards = state["shards"]
        return (self.get(SITE, state["site"]),
                self.get_many({shard: entry["release"] for shard, entry in shards.items()}),
                {shard: entry["commit"] for shard, entry in shards.items()})

    def _write(self, state: dict) -> None:
        data = encode(state)
        self.store.put_raw(f"{ROOT}history/{state['number']:06d}.json", data, JSON, False)
        self.store.put_raw(CURRENT, data, JSON, False)

    def commit(self, base: dict | None, site: str | None = None, shards: dict | None = None) -> dict:
        """Name new releases on top of `base`, the state the run was built from. Returns the new state; `base`
        itself if nothing differs. Refuses if the ledger moved in the meantime."""
        live = self.state()
        if (live or {}).get("number") != (base or {}).get("number"):
            raise Stop("the ledger changed while this run was working; nothing was committed. Run it again")
        new = {"number": (live or {}).get("number", 0) + 1,
               "site": site or (live or {}).get("site"),
               "shards": {**(live or {}).get("shards", {}), **(shards or {})}}
        if not new["site"]:
            raise Stop("the ledger has no site record: run bootstrap first")
        if live and (live["site"], live["shards"]) == (new["site"], new["shards"]):
            return live
        self._write(new)
        return new

    def earlier(self, number: int) -> dict:
        data = self.store.get(f"{ROOT}history/{number:06d}.json")
        if data is None:
            raise Stop(f"there is no ledger version {number}")
        return json.loads(data)

    def rollback(self, number: int) -> tuple[dict, list[str]]:
        """Make an earlier version current again, as a new version. Returns it and every shard that differs."""
        live, old = self.state(), self.earlier(number)
        names = sorted(set(live["shards"]) | set(old["shards"]))
        changed = [n for n in names if live["shards"].get(n) != old["shards"].get(n)]
        new = dict(old, number=live["number"] + 1)
        self._write(new)
        return new, changed
