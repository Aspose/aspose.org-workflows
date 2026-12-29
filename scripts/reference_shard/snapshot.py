"""Save global files before replacing them, replace only what is unchanged since it was read, and put them back."""
from __future__ import annotations

import hashlib
import json
import posixpath
from pathlib import Path

from .common import Stop
from .store import parallel, plain, stored_form


def save(store, keys: list[str], folder: Path) -> dict:
    """Copy the live objects, with headers and access rights, into folder. Keys with no object are recorded as new.
    A key already saved keeps its first copy, so a re-run cannot replace the backup with half-written content."""
    folder.mkdir(parents=True, exist_ok=True)
    index = folder / "manifest.json"
    manifest = json.loads(index.read_text(encoding="utf-8")) if index.is_file() else {}

    def one(key):
        meta = store.head(key)
        if meta is None:
            return key, None
        name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        (folder / name).write_bytes(store.get(key))
        return key, {"file": name, "meta": meta, "public": store.public_read(key)}

    manifest.update(parallel(one, sorted(k for k in keys if k not in manifest)))
    index.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def restore(store, folder: Path) -> list[str]:
    """Put every saved object back byte for byte. Objects that did not exist before stay (nothing is deleted)."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    restored = []
    for key, entry in sorted(manifest.items()):
        if entry is None:
            continue
        data = (folder / entry["file"]).read_bytes()
        store.put_raw(key, data, entry["meta"], entry["public"])
        if store.get(key) != data:
            raise Stop(f"restore of {key} did not verify")
        restored.append(key)
    return restored


def template_for(store, key: str, listing: dict[str, str]) -> tuple[dict, bool]:
    """Headers and access rights for a new object: those of an existing one of the same kind."""
    extension = posixpath.splitext(key)[1]
    preferred = {".html": "index.html", ".txt": "llms.txt", ".xml": "sitemap.xml", ".md": "ai-agents.md",
                 ".json": "llms-manifest.json"}.get(extension)
    other = preferred if preferred in listing else next(
        (k for k in sorted(listing) if k.endswith(extension) and extension), None)
    if other is None:
        raise Stop(f"no existing object to copy headers from for {key}")
    return store.head(other), store.public_read(other)


def publish(store, files: dict[str, bytes], listing: dict[str, str], base: dict[str, str | None],
            folder: Path) -> list[str]:
    """Replace global files ({key: new content}). base holds the ETag each file had when the candidate was built.
    Every file must still have it before the first write; a failed write puts everything back."""
    for key, meta in zip(files, parallel(store.head, files)):
        now = meta["ETag"] if meta else None
        if key in base and now != base[key]:
            raise Stop(f"{key} changed since it was read; nothing was changed")
    changed = {}
    for key, data in files.items():
        live = store.get(key)
        if live is None or plain(live) != data:
            changed[key] = data
    save(store, list(changed), folder)

    def one(key):
        meta = store.head(key)
        template, public = (meta, store.public_read(key)) if meta else template_for(store, key, listing)
        raw, headers = stored_form(changed[key], template)
        store.put_raw(key, raw, headers, public)
        if store.get(key) != raw:
            raise Stop(f"{key} did not verify after upload")

    try:
        parallel(one, changed)
    except BaseException:    # a cancel too
        restore(store, folder)
        raise
    return sorted(changed)
