"""Merge one shard into the live LLM files. The live text is the base; only the entries for the shard (and for
platforms that are published but missing, or listed but not published) change."""
from __future__ import annotations

import json
import re

from .common import HOSTS, Stop

SEPARATOR = "\n\n---\n\n"


def _base(environment: str) -> str:
    return HOSTS[environment]


def split_full(text: str, environment: str) -> list[tuple[str, str]]:
    """llms-full.txt as [(page url, block)]. Stops unless the pieces give back the file exactly."""
    base = re.escape(_base(environment))
    starts = [(m.start(), m.group(1)) for m in re.finditer(rf"(?m)^# [^\n]*\nURL: ({base}/[^\n]*)$", text)]
    if not starts or starts[0][0] != 0:
        raise Stop("llms-full.txt does not start with a page block")
    blocks = []
    for number, (start, url) in enumerate(starts):
        last = number == len(starts) - 1
        body = text[start: len(text) if last else starts[number + 1][0]]
        if not last:
            if not body.endswith(SEPARATOR):
                raise Stop(f"llms-full.txt: unexpected text before the block after {url}")
            body = body[: -len(SEPARATOR)]
        blocks.append((url, body))
    if SEPARATOR.join(b for _, b in blocks) != text or len({u for u, _ in blocks}) != len(blocks):
        raise Stop("llms-full.txt does not split cleanly into pages")
    return blocks


def owner(url: str, environment: str) -> tuple[str | None, str | None]:
    """(family, platform) a URL belongs to."""
    path = url[len(_base(environment)):].strip("/")
    path = re.sub(r"/llms\.txt$", "", path)
    parts = path.split("/") if path else []
    return (parts[0] if parts else None), (parts[1] if len(parts) > 1 else None)


class Published:
    def __init__(self, platforms: set[str], known: set[str], shard: str, environment: str):
        """platforms: published 'family/platform'; known: every one in the repository."""
        self.platforms, self.known, self.shard, self.environment = platforms, known, shard, environment
        self.families = {p.split("/")[0] for p in platforms}
        self.known_families = {p.split("/")[0] for p in known}

    def hidden(self, url: str) -> bool:
        """A URL of a platform (or of a whole family) that is not published."""
        if not url.startswith(_base(self.environment) + "/"):
            return False
        family, platform = owner(url, self.environment)
        if family not in self.known_families:
            return False
        if platform and f"{family}/{platform}" in self.known:
            return f"{family}/{platform}" not in self.platforms
        return family not in self.families


def filter_lines(text: str, published: Published) -> str:
    """Drop list lines and inline links that point to an unpublished platform or family."""
    result, skipping = [], False
    link = re.compile(r"\[[^\]]*\]\((https://[^)]+)\)")
    for line in text.split("\n"):
        if skipping and line.startswith("  "):
            continue
        skipping = False
        if line.startswith("  - Platforms: "):
            items = [m.group(0) for m in link.finditer(line) if not published.hidden(m.group(1))]
            if items:
                result.append("  - Platforms: " + ", ".join(items))
            continue
        first = link.search(line)
        if line.startswith("- ") and first and first.start() == 2 and published.hidden(first.group(1)):
            skipping = True
            continue
        result.append(line)
    return "\n".join(result)


def merge_full(live: str, new: str, published: Published) -> str:
    environment, shard = published.environment, published.shard
    family = shard.split("/")[0]
    old = split_full(live, environment)
    built = dict(split_full(new, environment))
    order = list(built)
    home = _base(environment) + "/"
    have = {owner(u, environment) for u, _ in old}

    def replaced(url: str) -> bool:
        f, p = owner(url, environment)
        return url == home or (f == family and (p is None or f"{f}/{p}" == shard))

    def missing(url: str) -> bool:
        """A published platform the live file has no block for."""
        f, p = owner(url, environment)
        return bool(p) and f"{f}/{p}" in published.platforms and (f, p) not in have

    wanted = [u for u in order if (replaced(u) or missing(u)) and not published.hidden(u)]
    blocks = {u: b for u, b in old if not published.hidden(u) and not (replaced(u) and u not in built)}
    urls = [u for u, _ in old if u in blocks]
    for url in wanted:
        body = built[url]
        blocks[url] = filter_lines(body, published) if owner(url, environment)[1] is None else body
    fresh = [u for u in wanted if u not in set(urls)]
    for url in fresh:
        # before the first block that follows it in the new build
        following = next((u for u in order[order.index(url) + 1:] if u in urls), None)
        urls.insert(urls.index(following) if following else len(urls), url)
    return SEPARATOR.join(blocks[u] for u in urls)


BULLET = re.compile(r"^- \[[^\]]*\]\((https://[^)]+?/llms\.txt)\)")


def _bullets(text: str) -> dict[str, str]:
    return {m.group(1): line for line in text.split("\n") if (m := BULLET.match(line))}


def merge_root(live: str, new: str, published: Published) -> str:
    """llms.txt: one '## Family' section per family with a bullet per product index."""
    environment, shard = published.environment, published.shard
    family = shard.split("/")[0]
    built = _bullets(new)
    present = _bullets(live)
    chunks = live.split("\n\n## ")
    if "\n\n## ".join(chunks) != live:
        raise Stop("llms.txt does not split cleanly")

    def family_of(chunk: str) -> str | None:
        found = _bullets(chunk)
        return owner(next(iter(found)), environment)[0] if found else None

    want = {}  # url -> line, to set
    for url, line in built.items():
        f, p = owner(url, environment)
        ours = f == family and (p is None or f"{f}/{p}" == shard)
        absent = url not in present and bool(p) and f"{f}/{p}" in published.platforms
        if (ours or absent) and not published.hidden(url):
            want[url] = line
    result = []
    for chunk in chunks:
        name = family_of(chunk)
        if name is None:
            result.append(chunk)
            continue
        lines = chunk.rstrip("\n").split("\n")
        heading, bullets = lines[0], _bullets(chunk)
        others = [l for l in lines[1:] if l and not BULLET.match(l)]
        if others:
            raise Stop(f"llms.txt: unexpected text under {heading}")
        bullets.update({u: l for u, l in want.items() if owner(u, environment)[0] == name})
        kept = [u for u in bullets if not published.hidden(u)]
        if not any(owner(u, environment)[1] for u in kept):
            continue
        kept.sort(key=lambda u: owner(u, environment)[1] or "")
        result.append("\n".join([heading, *(bullets[u] for u in kept)]) + ("\n" if chunk.endswith("\n") else ""))
    listed = {family_of(c) for c in result}
    for chunk in new.split("\n\n## "):
        name = family_of(chunk)
        if name is None or name in listed or not any(owner(u, environment)[0] == name for u in want):
            continue
        body = "\n".join(l for l in chunk.rstrip("\n").split("\n")
                         if not (m := BULLET.match(l)) or m.group(1) in want)
        at = next((i for i, c in enumerate(result) if (family_of(c) or "") > name), len(result))
        result.insert(at, body)
    return "\n\n## ".join(c.rstrip("\n") if i == len(result) - 1 else c for i, c in enumerate(result))


def merge_family(live: str, new: str, published: Published) -> str:
    """{family}/llms.txt: the '## Products' list gets this platform's line; unpublished ones are dropped."""
    environment, shard = published.environment, published.shard
    built = _bullets(new)
    chunks = live.split("\n\n## ")
    for number, chunk in enumerate(chunks):
        if not chunk.startswith("Products\n"):
            continue
        bullets = _bullets(chunk)
        for url, line in built.items():
            f, p = owner(url, environment)
            if f"{f}/{p}" == shard or (url not in bullets and f"{f}/{p}" in published.platforms):
                bullets[url] = line
        kept = sorted((u for u in bullets if not published.hidden(u)), key=lambda u: owner(u, environment)[1] or "")
        chunks[number] = "\n".join(["Products", *(bullets[u] for u in kept)])
        return "\n\n## ".join(chunks)
    raise Stop("the live family llms.txt has no Products list")


def merge_manifest(live: str, new: str, published: Published, commit: str) -> str:
    old, built = json.loads(live), json.loads(new)
    shard, family = published.shard, published.shard.split("/")[0]

    def ours(name: str) -> bool:
        return (name.startswith(shard + "/") or name in (f"{shard}.md", f"{shard}.txt", f"{family}.md",
                                                         f"{family}.txt", f"{family}/llms.txt"))

    def hidden(name: str) -> bool:
        stem = re.sub(r"\.(md|txt)$", "", name)
        return published.hidden(f"{_base(published.environment)}/{stem}")

    files = {n for n in old["files"] if not ours(n) and not hidden(n)}
    files |= {n for n in built["files"] if ours(n)}
    old["files"] = sorted(files)
    old.setdefault("shards", {})[shard] = commit
    return json.dumps(old, indent=0)


def check(before: str, after: str, published: Published) -> None:
    """Every block outside the shard is unchanged, and no unpublished platform is listed."""
    environment, shard = published.environment, published.shard
    family = shard.split("/")[0]
    old, new = dict(split_full(before, environment)), dict(split_full(after, environment))
    home = _base(environment) + "/"
    for url, body in old.items():
        f, p = owner(url, environment)
        if url == home or (f == family and (p is None or f"{f}/{p}" == shard)) or published.hidden(url):
            continue
        if new.get(url) != body:
            raise Stop(f"llms-full.txt: the block for {url} outside the shard would change")
    listed = [u for u in new if published.hidden(u)]
    if listed:
        raise Stop(f"llms-full.txt still lists unpublished pages: {listed[:5]}")
