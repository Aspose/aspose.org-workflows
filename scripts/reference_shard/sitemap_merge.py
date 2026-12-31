"""Read sitemaps, and check them against the content files and storage."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.parse
from pathlib import Path

from .common import HOSTS, Stop, is_unlisted, page_key, prefix

MAX_URLS, MAX_BYTES, MAX_OUTSIDE_REMOVALS = 50_000, 50 * 1024 * 1024, 50
SITEMAP = re.compile(r"<sitemap>\s*<loc>([^<]+)</loc>(?:\s*<lastmod>([^<]*)</lastmod>)?\s*</sitemap>")
ENTRY = re.compile(r"<url>.*?</url>", re.S)
ALTERNATE = re.compile(r"""<xhtml:link\b[^>]*?\bhref="([^"]+)"[^>]*?/>""")


def parse(text: str, name: str) -> tuple[str, dict[str, str], str]:
    """(header, {loc: entry}, footer). Stops unless the pieces give back the file exactly."""
    matches = list(ENTRY.finditer(text))
    if "<urlset" not in text or "</urlset>" not in text or not matches:
        raise Stop(f"{name} cannot be read as a sitemap")
    header, footer = text[: matches[0].start()], text[matches[-1].end():]
    blocks = [m.group(0) for m in matches]
    if header + "".join(blocks) + footer != text:
        raise Stop(f"{name} does not split cleanly into entries")
    entries = {}
    for block in blocks:
        loc = re.search(r"<loc>([^<]+)</loc>", block).group(1)
        if loc in entries:
            raise Stop(f"{name} lists {loc} twice")
        entries[loc] = block
    return header, entries, footer


def path_of(url: str) -> str:
    return urllib.parse.unquote(urllib.parse.urlparse(url).path).strip("/")


def key_of(url: str) -> str:
    path = path_of(url)
    return f"{path}/index.html" if path else "index.html"


def in_scope(url: str, lang: str, shard) -> bool:
    """Is this address the shard's (or, for a list of shards, one of theirs)?"""
    if not isinstance(shard, str):
        return any(in_scope(url, lang, one) for one in shard)
    path, family = path_of(url), shard.split("/")[0]
    head = prefix(lang)
    return path == head + family or path == head + shard or path.startswith(f"{head}{shard}/")


def cached_keys(content_root: Path, lang: str, cache: Path) -> set[str]:
    """expected_keys, kept by what it depends on: the committed tree of the language's folder and this file."""
    found = subprocess.run(["git", "-C", str(content_root / lang), "rev-parse", "HEAD:./"], capture_output=True,
                           text=True)
    if found.returncode:        # not a git checkout: nothing to key on
        return expected_keys(content_root, lang)
    code = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    saved = cache / f"{lang}-{found.stdout.strip()}-{code}.json"
    if saved.is_file():
        return set(json.loads(saved.read_text(encoding="utf-8")))
    keys = expected_keys(content_root, lang)
    cache.mkdir(parents=True, exist_ok=True)
    partial = saved.with_suffix(f".{os.getpid()}")
    partial.write_text(json.dumps(sorted(keys)), encoding="utf-8")
    partial.replace(saved)      # complete or absent, also with two runs at once
    return keys


def expected_keys(content_root: Path, lang: str) -> set[str]:
    """The page keys the content files say this language has, worked out without Hugo: every listable page, plus the
    family and platform folders Hugo lists even without an index page."""
    root = content_root / lang
    paths, indexed = set(), set()
    for source in root.rglob("*.md"):
        relative = source.relative_to(root).as_posix()[:-3].lower().replace(" ", "-")
        path = re.sub(r"(^|/)_?index$", "", relative)
        if path != relative:
            indexed.add(path)
        if not is_unlisted(source):
            paths.add(path)
    implied = set()
    for path in paths:
        parts = path.split("/")
        implied |= {"/".join(parts[:n]) for n in (1, 2) if len(parts) > n}
    paths |= implied - indexed
    return {page_key(lang, path) for path in paths}


def verify(lang: str, environment: str, merged: str, content_root: Path, shard: str, exists, report: dict,
           home_platforms: set[str], expected: set[str] | None = None) -> dict:
    """Completeness and format checks on one merged sitemap. Raises with every failure."""
    _, entries, _ = parse(merged, f"merged {lang}/sitemap.xml")
    keys = {key_of(loc) for loc in entries}
    expected = expected_keys(content_root, lang) if expected is None else expected
    problems = []
    missing = sorted(k for k in expected - keys if exists(k))
    if missing:
        problems.append(f"{len(missing)} published pages are not listed: {missing[:10]}")
    dead = sorted(k for k in keys if not exists(k))
    if dead:
        problems.append(f"{len(dead)} listed pages do not exist: {dead[:10]}")
    stale_in_shard = sorted(l for l in entries if in_scope(l, lang, shard) and key_of(l) not in expected)
    if stale_in_shard:
        problems.append(f"listed for this shard but not in the content: {stale_in_shard[:10]}")
    if len(report["removed_outside"]) > MAX_OUTSIDE_REMOVALS:
        problems.append(f"{len(report['removed_outside'])} entries outside the shard would be removed")
    if len(entries) > MAX_URLS or len(merged.encode("utf-8")) > MAX_BYTES:
        problems.append("over the sitemap size limits")
    wrong_host = [l for l in entries if not l.startswith(HOSTS[environment] + "/")]
    if wrong_host:
        problems.append(f"wrong host: {wrong_host[:3]}")
    for loc, block in entries.items():
        if loc in report["added"] or loc in report["updated"]:
            unlisted = [u for u in ALTERNATE.findall(block) if not exists(key_of(u))]
            if unlisted:
                problems.append(f"{loc} points to missing translations: {unlisted[:3]}")
                break
    absent = sorted(p for p in home_platforms if page_key(lang, p) not in keys)
    if absent:
        problems.append(f"linked on the home page but not listed: {absent[:10]}")
    if problems:
        raise Stop(f"{lang}: sitemap check failed:\n" + "\n".join(problems))
    return {"listed": len(keys), "in_content_not_deployed": sum(1 for k in expected - keys),
            "listed_without_source": len(keys - expected)}


SITEMAP = re.compile(r"<sitemap>\s*<loc>([^<]+)</loc>(?:\s*<lastmod>([^<]*)</lastmod>)?\s*</sitemap>")
