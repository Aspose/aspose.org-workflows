"""Cut sitemaps and LLM files into one record per shard and one for the site as a whole.

The same function reads the live files (bootstrap, once) and freshly built ones (every run), so both paths agree on
who owns what. A shard record holds only what belongs to family/platform. The site record holds the rest (home,
family pages, ai-agents) and the templates the composer fills in."""
from __future__ import annotations

import json
import re
import urllib.parse

from .common import HOSTS, LLM_ENVIRONMENT, Stop, prefix
from .llms_merge import BULLET, split_full
from .sitemap_merge import SITEMAP, parse

# A list line that names one page or product index: "- [Title](https://...): description"
LINE = re.compile(r"^- \[[^\]]*\]\((https://[^)]+)\)")
PART = re.compile(r"(?:[^/]+/llms\.txt|[^/]+\.(?:md|txt))")


def shard_of(path: str, known: set[str]) -> str | None:
    """The shard a language-less path or file name belongs to; None means the site."""
    parts = path.strip("/").split("/")
    if len(parts) < 2:
        return None
    platform = parts[1]
    if len(parts) == 2:
        platform = re.sub(r"\.(md|txt)$", "", platform)
    shard = f"{parts[0]}/{platform}"
    return shard if shard in known else None


def url_path(url: str, environment: str) -> str:
    base = HOSTS[environment] + "/"
    if not url.startswith(base):
        raise Stop(f"{url} is not on {HOSTS[environment]}")
    return urllib.parse.unquote(url[len(base):])


def lines_of(text: str, environment: str) -> dict[str, str]:
    """{url: line} for every list line of a template that points at this site."""
    base = HOSTS[environment] + "/"
    return {m.group(1): line for line in text.split("\n") if (m := LINE.match(line)) and m.group(1).startswith(base)}


def site_record(known: set[str]) -> dict:
    return {"known": sorted(known), "frames": {}, "index": "", "sitemap": {}, "full": {}, "templates": {},
            "manifest": {}, "files": []}


def shard_record() -> dict:
    return {"sitemap": {}, "full": {}, "lines": {}, "files": []}


def extract(sitemaps: dict[str, str], llms: dict[str, str], known: set[str], environment: str) -> tuple[dict, dict]:
    """(site record, {shard: shard record}).

    sitemaps: {language: sitemap text}, plus the index under "". llms: {name: text} for llms-full.txt, llms.txt,
    llms-manifest.json, index.md, index.txt and each family's llms.txt, .md and .txt."""
    site, shards = site_record(known), {}

    def record(shard):
        return shards.setdefault(shard, shard_record())

    for lang, text in sitemaps.items():
        if not lang:
            if not SITEMAP.search(text):
                raise Stop("the sitemap index cannot be read")
            site["index"] = text
            continue
        header, entries, footer = parse(text, f"{lang}/sitemap.xml")
        site["frames"][lang] = [header, footer]
        for loc, block in entries.items():
            path = url_path(loc, environment)
            if prefix(lang) and not path.startswith(prefix(lang)):
                raise Stop(f"{loc} is listed in the {lang} sitemap")
            shard = shard_of(path[len(prefix(lang)):], known)
            owner = record(shard) if shard else site
            owner["sitemap"].setdefault(lang, {})[loc] = block

    for name, text in llms.items():
        if name == "llms-full.txt":
            for url, block in split_full(text, LLM_ENVIRONMENT):
                shard = shard_of(url_path(url, LLM_ENVIRONMENT), known)
                (record(shard) if shard else site)["full"][url] = block
        elif name == "llms-manifest.json":
            manifest = json.loads(text)
            for file in manifest.pop("files"):
                shard = shard_of(file, known)
                (record(shard) if shard else site)["files"].append(file)
            manifest.pop("shards", None)
            site["manifest"] = manifest
        else:
            if name != "llms.txt" and not PART.fullmatch(name):
                raise Stop(f"unexpected LLM file {name}")
            site["templates"][name] = text
            for url, line in lines_of(text, LLM_ENVIRONMENT).items():
                shard = shard_of(re.sub(r"/llms\.txt$", "", url_path(url, LLM_ENVIRONMENT)), known)
                if shard:
                    record(shard)["lines"].setdefault(name, {})[url] = line
    return site, shards


def is_bullet(line: str) -> bool:
    return bool(BULLET.match(line))
