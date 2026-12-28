"""Which platforms are published, what the home page may link, and the checks on a new home page."""
from __future__ import annotations

import re
import shutil
import urllib.parse
from pathlib import Path

from .common import CONTENT, HOSTS, Stop, is_unlisted, marker_key, page_key
from .store import parallel, text_of


def candidates(content_root: Path, langs: list[str]) -> list[tuple[str, str, str]]:
    """Every (language, family, platform) the repository has a platform page for."""
    found = []
    for lang in langs:
        for index in sorted((content_root / lang).glob("*/*/_index.md")):
            found.append((lang, index.parent.parent.name, index.parent.name))
    return found


def links(html: str, environment: str) -> set[str]:
    """Internal page and text-file links of a page, as paths."""
    host = urllib.parse.urlparse(HOSTS[environment]).netloc
    found = set()
    for value in re.findall(r"""<a\b[^>]*?\shref=(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", html):
        url = urllib.parse.urlparse(next((v for v in value if v), ""))
        if url.scheme not in ("", "http", "https") or url.netloc not in ("", host):
            continue
        path = urllib.parse.unquote(url.path)
        if path.startswith("/") and (path.endswith("/") or path.endswith(".txt")):
            found.add(path)
    return found


def link_key(path: str) -> str:
    return path[1:] + "index.html" if path.endswith("/") else path[1:]


def published(store, content_root: Path, langs: list[str], environment: str,
              this_shard: str) -> set[tuple[str, str, str]]:
    """A platform is published in a language if its index page is in storage and it is not a half-uploaded new shard
    (an incomplete marker and no link on the live home page). The shard of this run always counts."""
    all_candidates = candidates(content_root, langs)
    home_links = {}
    for lang, text in zip(langs, parallel(lambda l: text_of(store, page_key(l, "")), langs)):
        if text is None and lang == "en":
            raise Stop("the live home page cannot be read: wrong bucket or credentials")
        home_links[lang] = links(text or "", environment)
    present = parallel(lambda c: store.head(page_key(c[0], f"{c[1]}/{c[2]}")) is not None, all_candidates)
    shards = sorted({f"{f}/{p}" for _, f, p in all_candidates})
    incomplete = {s for s, body in zip(shards, parallel(lambda s: store.get(marker_key(s)), shards))
                  if body == b"incomplete"}
    result = set()
    for (lang, family, platform), there in zip(all_candidates, present):
        shard = f"{family}/{platform}"
        linked = f"/{'' if lang == 'en' else lang + '/'}{shard}/" in home_links[lang]
        if shard == this_shard or (there and (shard not in incomplete or linked)):
            result.add((lang, family, platform))
    return result


def prune(content_root: Path, langs: list[str], keep: set[tuple[str, str, str]]) -> list[str]:
    """Remove unpublished platforms from the checked-out tree so that no page lists them. A family whose platforms
    are all unpublished goes too."""
    removed = []
    for lang in langs:
        root = content_root / lang
        for family in sorted(p for p in root.glob("*") if p.is_dir()):
            platforms = sorted(p for p in family.glob("*") if p.is_dir() and (p / "_index.md").is_file())
            gone = [p for p in platforms if (lang, family.name, p.name) not in keep]
            for folder in gone:
                shutil.rmtree(folder)
                removed.append(f"{lang}/{family.name}/{folder.name}")
            if platforms and len(gone) == len(platforms):
                shutil.rmtree(family)
                removed.append(f"{lang}/{family.name}")
    return removed


def gate_home(new: dict[str, str], old: dict[str, str | None], exists, environment: str, shard: str,
              content_root: Path = CONTENT) -> dict:
    """Check the new home pages ({language: html}) against the live ones. Raises on any failure; returns the changes."""
    report, problems = {}, []
    wanted = set()
    for lang in new:
        wanted |= links(new[lang], environment) | links(old.get(lang) or "", environment)
    wanted = sorted(wanted)
    there = dict(zip(wanted, parallel(lambda path: exists(link_key(path)), wanted)))
    for lang, live in old.items():
        if live is not None and lang not in new:
            problems.append(f"{lang}: the live home page would not be rebuilt")
    for lang, html in new.items():
        after, before = links(html, environment), links(old.get(lang) or "", environment)
        dead = sorted(path for path in after if not there[path])
        lost = sorted(path for path in before - after if there[path])
        if dead:
            problems.append(f"{lang}: links that would return 404: {dead[:10]}")
        if lost:
            problems.append(f"{lang}: live links that would disappear: {lost[:10]}")
        index = content_root / lang / shard / "_index.md"
        path = f"/{'' if lang == 'en' else lang + '/'}{shard}/"
        if index.is_file() and not is_unlisted(index) and path not in after:
            problems.append(f"{lang}: {path} is not linked")
        report[lang] = {"added": sorted(after - before), "removed": sorted(before - after)}
    if problems:
        raise Stop("home gate failed:\n" + "\n".join(problems))
    return report
