"""Keep global files before replacing them, replace only what is unchanged since it was read, and put them back.

The kept copy is made inside the bucket (private, named after the storage checksum), so nothing is downloaded."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import upload
from .common import Stop
from .ledger import ROOT
from .store import parallel, stored_form

COPIES = ROOT + "copies/"


def save(store, keys: list[str], folder: Path) -> dict:
    """Keep a copy of the live objects and note their headers and access rights in folder. Keys with no object are
    recorded as new. A key already saved keeps its first copy, so a re-run cannot replace the backup with
    half-written content."""
    folder.mkdir(parents=True, exist_ok=True)
    index = folder / "manifest.json"
    manifest = json.loads(index.read_text(encoding="utf-8")) if index.is_file() else {}

    def one(key):
        meta = store.head(key)
        if meta is None:
            return key, None
        copy = COPIES + meta["ETag"]
        kept = store.head(copy)
        if not kept or kept["Length"] != meta["Length"]:
            store.copy(key, copy)
        return key, {"copy": copy, "meta": meta, "public": store.public_read(key)}

    manifest.update(parallel(one, sorted(k for k in keys if k not in manifest)))
    index.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def restore(store, folder: Path) -> list[str]:
    """Put every saved object back byte for byte. Objects that did not exist before stay (nothing is deleted)."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))

    def one(key):
        entry = manifest[key]
        store.copy(entry["copy"], key, entry["meta"], entry["public"])
        now, was = store.head(key), entry["meta"]
        # an object uploaded in parts has a checksum of its parts, which a copy does not keep
        if not now or now["Length"] != was["Length"] or ("-" not in was["ETag"] and now["ETag"] != was["ETag"]):
            raise Stop(f"restore of {key} did not verify")
        return key

    return parallel(one, sorted(k for k, entry in manifest.items() if entry is not None))


def publish(store, files: dict[str, bytes], base: dict[str, str | None], folder: Path, rules) -> dict[str, str]:
    """Replace global files ({key: new content}). base holds the ETag each file had when the candidate was built.
    Every file must still have it before the first write; a failed write puts everything back. A file whose stored
    bytes are already what would be written is left alone. Returns {key: storage checksum} of what was written."""
    now = dict(zip(files, parallel(store.head, files)))
    for key, meta in now.items():
        if key in base and (meta["ETag"] if meta else None) != base[key]:
            raise Stop(f"{key} changed since it was read; nothing was changed")

    def form(key):
        meta = now[key]
        if not meta:            # a new object: the site's header rules
            return upload.stored(key, files[key], rules)
        if upload.is_sitemap(key):
            meta = dict(meta, ContentEncoding="gzip")
        return stored_form(files[key], meta)

    forms = dict(zip(files, parallel(form, files)))
    changed = [k for k in files if not now[k] or now[k]["ETag"] != hashlib.md5(forms[k][0]).hexdigest()]
    kept = save(store, changed, folder)
    written = {}

    def one(key):
        raw, headers = forms[key]
        # a new object gets the access rule of the home page
        public = kept[key]["public"] if kept[key] else store.public_read("index.html")
        store.put_raw(key, raw, headers, public)
        written[key] = hashlib.md5(raw).hexdigest()
        stored = store.head(key)
        if (not stored or stored["ETag"] != written[key]) and store.get(key) != raw:
            raise Stop(f"{key} did not verify after upload")

    try:
        parallel(one, changed)
    except BaseException:    # a cancel too
        restore(store, folder)
        raise
    return dict(sorted(written.items()))
