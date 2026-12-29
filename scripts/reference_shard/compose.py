"""Build the sitemaps and LLM files from records. A pure function: no clock, no storage, no live files.

    compose(site, {shard: record}, environment, {shard: content commit}) -> {key: text}

The published platforms are exactly the shards passed in."""
from __future__ import annotations

import datetime
import json
import re

from .common import HOSTS, LLM_ENVIRONMENT, Stop
from .fragments import LINE, is_bullet, url_path
from .llms_merge import SEPARATOR, Published, filter_lines
from .sitemap_merge import ALTERNATE, SITEMAP, path_of

LOC = re.compile(r"<loc>([^<]+)</loc>")
LASTMOD = re.compile(r"<lastmod>([^<]+)</lastmod>")


def _visible_entry(loc: str, lang: str, published: Published) -> bool:
    """A site page is listed unless it is a family with nothing published."""
    path = path_of(loc)
    if lang != "en":
        path = path.partition("/")[2]
    parts = path.split("/") if path else []
    if not parts or parts[0] not in published.known_families:
        return True
    return parts[0] in published.families


def sitemaps(site: dict, shards: dict, published: Published) -> dict[str, str]:
    languages = sorted(site["frames"], key=lambda l: (l != "en", l))
    entries = {}
    for lang in languages:
        chosen = {loc: block for loc, block in site["sitemap"].get(lang, {}).items()
                  if _visible_entry(loc, lang, published)}
        for shard in sorted(shards):
            chosen.update(shards[shard]["sitemap"].get(lang, {}))
        entries[lang] = chosen
    listed = {loc for chosen in entries.values() for loc in chosen}
    result, newest = {}, {}
    for lang in languages:
        if not entries[lang]:
            continue
        header, footer = site["frames"][lang]
        blocks = [ALTERNATE.sub(lambda m: m.group(0) if m.group(1) in listed else "", entries[lang][loc])
                  for loc in sorted(entries[lang])]
        result[f"{lang}/sitemap.xml"] = header + "".join(blocks) + footer
        dates = [m.group(1) for block in blocks if (m := LASTMOD.search(block))]
        if dates:
            newest[lang] = max(dates, key=datetime.datetime.fromisoformat)

    def entry(match):
        lang = path_of(match.group(1)).split("/")[0]
        if f"{lang}/sitemap.xml" not in result:
            return ""
        if match.group(2) is None or lang not in newest:
            return match.group(0)
        return match.group(0).replace(f"<lastmod>{match.group(2)}</lastmod>", f"<lastmod>{newest[lang]}</lastmod>")

    indexed = {path_of(url).split("/")[0] for url, _ in SITEMAP.findall(site["index"])}
    missing = sorted(l for l in languages if entries[l] and l not in indexed)
    if missing:
        raise Stop(f"the sitemap index does not list {missing}")
    result["sitemap.xml"] = SITEMAP.sub(entry, site["index"])
    return result


def full_text(site: dict, shards: dict, published: Published) -> str:
    environment = published.environment
    blocks = {url: filter_lines(block, published) for url, block in site["full"].items()
              if not published.hidden(url)}
    for shard in sorted(shards):
        blocks.update(shards[shard]["full"])
    order = sorted(blocks, key=lambda url: url_path(url, environment).strip("/").split("/"))
    return SEPARATOR.join(blocks[url] for url in order)


def listing_text(name: str, template: str, shards: dict, published: Published) -> str:
    """A template with each shard's own line put in, unpublished ones taken out, and empty family sections dropped."""
    own = {}
    for shard in sorted(shards):
        own.update(shards[shard]["lines"].get(name, {}))
    lines = [own.get(m.group(1), line) if (m := LINE.match(line)) else line for line in template.split("\n")]
    text = filter_lines("\n".join(lines), published)
    if name != "llms.txt":
        return text
    chunks = text.split("\n\n## ")
    original = {c.split("\n", 1)[0]: c for c in template.split("\n\n## ")[1:]}

    def has_product(chunk: str) -> bool:
        for line in chunk.split("\n"):
            if is_bullet(line):
                url = LINE.match(line).group(1)
                if url_path(url, published.environment).count("/") >= 2:
                    return True
        return False

    kept = [chunks[0]]
    for chunk in chunks[1:]:
        # A family section whose products are all unpublished goes; sections that never listed products stay.
        if has_product(original.get(chunk.split("\n", 1)[0], "")) and not has_product(chunk):
            continue
        kept.append(chunk)
    joined = "\n\n## ".join(kept)
    if kept[-1] != chunks[-1]:
        # the last section went: end the file the way the template ends
        joined = joined.rstrip("\n") + text[len(text.rstrip("\n")):]
    return joined


def manifest_text(site: dict, shards: dict, published: Published, commits: dict[str, str]) -> str:
    files = {f for f in site["files"]
             if not published.hidden(f"{HOSTS[published.environment]}/{re.sub(r'[.](md|txt)$', '', f)}")}
    for shard in shards:
        files |= set(shards[shard]["files"])
    value = dict(site["manifest"], files=sorted(files), shards={s: commits.get(s, "unknown") for s in sorted(shards)})
    return json.dumps(value, indent=0)


def compose(site: dict, shards: dict, environment: str, commits: dict[str, str] | None = None) -> dict[str, str]:
    # `environment` only matters to the sitemap records, which already carry their host
    published = Published(set(shards), set(site["known"]), LLM_ENVIRONMENT)
    unknown = sorted(set(shards) - published.known)
    if unknown:
        raise Stop(f"records for shards the site record does not know: {unknown}")
    result = sitemaps(site, shards, published)
    result["llms-full.txt"] = full_text(site, shards, published)
    result["llms-manifest.json"] = manifest_text(site, shards, published, commits or {})
    for name, template in sorted(site["templates"].items()):
        family = re.sub(r"(/llms\.txt|\.(md|txt))$", "", name)
        if family in published.known_families and family not in published.families:
            continue
        result[name] = listing_text(name, template, shards, published)
    return result
