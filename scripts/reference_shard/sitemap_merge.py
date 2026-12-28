"""Merge one shard into the live sitemaps and check them against the content files and storage."""
from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

from .common import HOSTS, Stop, is_unlisted, page_key, prefix

MAX_URLS, MAX_BYTES, MAX_OUTSIDE_REMOVALS = 50_000, 50 * 1024 * 1024, 50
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


def in_scope(url: str, lang: str, shard: str) -> bool:
    path, family = path_of(url), shard.split("/")[0]
    head = prefix(lang)
    return path == head + family or path == head + shard or path.startswith(f"{head}{shard}/")


def drop_dead_alternates(block: str, exists) -> str:
    return ALTERNATE.sub(lambda m: m.group(0) if exists(key_of(m.group(1))) else "", block)


def merge(live: str, fresh: str, lang: str, shard: str, exists) -> tuple[str, dict]:
    """The live sitemap of one language with this shard replaced by the fresh build. Entries outside the shard stay
    byte for byte unless their page is gone; published pages the live file lacks are added."""
    header, old, footer = parse(live, f"live {lang}/sitemap.xml")
    _, built, _ = parse(fresh, f"built {lang}/sitemap.xml")
    report = {"added": [], "removed": [], "removed_outside": [], "added_outside": [], "updated": []}
    result = {}
    for loc, block in old.items():
        scoped = in_scope(loc, lang, shard)
        if not exists(key_of(loc)) or (scoped and loc not in built):
            report["removed"].append(loc)
            if not scoped:
                report["removed_outside"].append(loc)
            continue
        result[loc] = drop_dead_alternates(built[loc], exists) if scoped else block
        if result[loc] != block:
            report["updated"].append(loc)
    order, previous, after = list(result), None, {}
    for loc, block in built.items():
        if loc in result:
            previous = loc
        elif exists(key_of(loc)):
            after.setdefault(previous, []).append(loc)
            result[loc] = drop_dead_alternates(block, exists)
            report["added"].append(loc)
            if not in_scope(loc, lang, shard):
                report["added_outside"].append(loc)
    merged = list(after.get(None, []))
    for loc in order:
        merged += [loc, *after.get(loc, [])]
    text = header + "".join(result[loc] for loc in merged) + footer
    return (live if list(old.values()) == [result[l] for l in merged] else text), report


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
           home_platforms: set[str]) -> dict:
    """Completeness and format checks on one merged sitemap. Raises with every failure."""
    _, entries, _ = parse(merged, f"merged {lang}/sitemap.xml")
    keys = {key_of(loc) for loc in entries}
    expected = expected_keys(content_root, lang)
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


def merge_index(live: str, fresh: str, changed: list[str], langs: list[str]) -> str:
    """The live sitemap index with lastmod updated only for the languages whose file changed."""
    def lang_of(url: str) -> str:
        return path_of(url).split("/")[0]

    listed = [lang_of(url) for url, _ in SITEMAP.findall(live)]
    if sorted(listed) != sorted(langs):
        raise Stop(f"the live sitemap index lists {sorted(listed)}, expected {sorted(langs)}")
    dates = {lang_of(url): date for url, date in SITEMAP.findall(fresh)}

    def update(match):
        lang = lang_of(match.group(1))
        if lang in changed and match.group(2) is not None and dates.get(lang):
            return match.group(0).replace(f"<lastmod>{match.group(2)}</lastmod>", f"<lastmod>{dates[lang]}</lastmod>")
        return match.group(0)

    return SITEMAP.sub(update, live)
