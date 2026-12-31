"""Read-only acceptance check of a live reference site. Exit code 1 when a check fails.

    python scripts/reference_shard/acceptance.py --environment production [--state FILE] [--report FILE]

Checks: every link on every home page answers 200; every sitemap address has a page in storage; llms.txt names every
platform in the English sitemap; with --state, no home link listed by the previous run of this check is gone.
Public reads only: no credentials, nothing is written to the site.
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import gzip
import http.client
import json
import re
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

HOSTS = {"production": "https://reference.aspose.org", "staging": "https://reference-qa.aspose.org"}
LISTINGS = {"production": "https://s3.dynabic.com/reference-aspose-org",
            "staging": "https://s3-qa.dynabic.com/reference-qa-aspose-org"}
local = threading.local()
LINK = re.compile(rb"""href=["']?(?:https://reference(?:-qa)?\.aspose\.org)?(/[a-z0-9/-]*/)["'\s>]""")


def fetch(url: str, method: str = "GET") -> tuple[int, bytes]:
    """One request over a connection that each thread keeps open: a new TLS connection costs seconds on a slow link."""
    parts = urllib.parse.urlsplit(url)
    target = parts.path + ("?" + parts.query if parts.query else "")
    connections = local.__dict__.setdefault("connections", {})
    for attempt in range(6):
        try:
            if parts.netloc not in connections:
                connections[parts.netloc] = http.client.HTTPSConnection(parts.netloc, timeout=120)
            connections[parts.netloc].request(method, target, headers={"User-Agent": "aspose-shard-check",
                                                                       "Accept-Encoding": "gzip"})
            response = connections[parts.netloc].getresponse()
            body = response.read()
            if response.status < 500 and response.status != 429:
                return response.status, gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body
        except (OSError, http.client.HTTPException):
            broken = connections.pop(parts.netloc, None)
            if broken:
                broken.close()
        time.sleep(3 * (attempt + 1))
    return 0, b""


def get(url: str) -> bytes:
    status, body = fetch(url)
    if status != 200:
        raise SystemExit(f"acceptance: {url} answers {status}")
    return body


def locs(body: bytes) -> list[str]:
    return [match.decode() for match in re.findall(rb"<loc>([^<]+)</loc>", body)]


def list_keys(environment: str) -> set[str]:
    """Every object name of the bucket. Two folder levels are walked so that requests can run side by side; below
    them a folder is listed whole (every page is a folder, so walking further would cost a request per page)."""
    def page(prefix: str, delimiter: str):
        keys, folders, token = [], [], None
        while True:
            query = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
            if delimiter:
                query["delimiter"] = delimiter
            if token:
                query["continuation-token"] = token
            root = ET.fromstring(get(f"{LISTINGS[environment]}?{urllib.parse.urlencode(query)}"))
            space = root.tag[:root.tag.index("}") + 1]
            keys += [item.findtext(f"{space}Key") for item in root.findall(f"{space}Contents")]
            folders += [item.findtext(f"{space}Prefix") for item in root.findall(f"{space}CommonPrefixes")]
            token = root.findtext(f"{space}NextContinuationToken")
            if root.findtext(f"{space}IsTruncated") != "true" or not token:
                return keys, folders

    found, level = set(), [""]
    with futures.ThreadPoolExecutor(32) as pool:
        for _ in range(2):
            below = []
            for keys, folders in pool.map(lambda prefix: page(prefix, "/"), level):
                found.update(keys)
                below += [folder for folder in folders if not folder.startswith("_deploy-state/")]
            level = below
        for keys, _ in pool.map(lambda prefix: page(prefix, ""), level):
            found.update(keys)
    return found


def judge(homes: dict[str, set[str]], status: dict[str, int], sitemaps: dict[str, list[str]], keys: set[str],
          llms: str, previous: dict[str, list[str]]) -> tuple[list[str], dict]:
    """(failures, report) from what was read."""
    dead = sorted(path for path, code in status.items() if code != 200)
    orphans, platforms = [], {}
    for lang, addresses in sitemaps.items():
        for address in addresses:
            path = urllib.parse.unquote(urllib.parse.urlsplit(address).path).lstrip("/")
            if path + "index.html" not in keys:
                orphans.append(path)
            parts = path.split("/")
            if parts[0] == lang:
                parts = parts[1:]
            if len(parts) >= 3:
                platforms.setdefault(lang, set()).add("/".join(parts[:2]))
    unnamed = sorted(s for s in platforms.get("en", set()) if f"/{s}/" not in llms and f"/{s}.md" not in llms)
    lost = sorted(path for lang, before in previous.items() for path in set(before) - homes.get(lang, set()))
    unlinked = {}
    for lang, shards in platforms.items():
        prefix = "" if lang == "en" else lang + "/"
        missing = sorted(s for s in shards if f"/{prefix}{s}/" not in homes.get(lang, set()))
        if missing:
            unlinked[lang] = len(missing)
    failures = []
    if not homes or not sitemaps.get("en"):
        failures.append("no home page or no English sitemap was read")
    if dead:
        failures.append(f"{len(dead)} home links do not answer 200: {dead[:10]}")
    if orphans:
        failures.append(f"{len(orphans)} sitemap addresses have no page: {orphans[:10]}")
    if unnamed:
        failures.append(f"llms.txt does not name {len(unnamed)} platforms: {unnamed[:10]}")
    if lost:
        failures.append(f"{len(lost)} home links disappeared since the previous check: {lost[:10]}")
    report = {"home_links": len(status), "sitemap_addresses": sum(map(len, sitemaps.values())),
              "platforms": len(platforms.get("en", set())), "unlinked_platforms_by_language": unlinked}
    return failures, report


def read(environment: str):
    host = HOSTS[environment]
    index = get(f"{host}/sitemap.xml")
    if b"<sitemapindex" not in index[:600]:
        raise SystemExit("acceptance: /sitemap.xml is not a sitemap index")
    sitemaps = {}
    for address in locs(index):
        lang = urllib.parse.urlsplit(address).path.strip("/").split("/")[0]
        sitemaps[lang] = locs(get(host + urllib.parse.urlsplit(address).path))
    homes = {lang: {m.decode() for m in LINK.findall(get(f"{host}/" + ("" if lang == "en" else f"{lang}/")))}
             for lang in sitemaps}
    links = sorted(set().union(*homes.values()))
    with futures.ThreadPoolExecutor(32) as pool:
        status = dict(zip(links, pool.map(lambda path: fetch(host + path, "HEAD")[0], links)))
    return homes, status, sitemaps


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=sorted(HOSTS), required=True)
    parser.add_argument("--state", type=Path, help="home links of the last passing check; read, then rewritten")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    homes, status, sitemaps = read(args.environment)
    keys = list_keys(args.environment)
    llms = get(f"{HOSTS[args.environment]}/llms.txt").decode("utf-8", "replace")
    previous = json.loads(args.state.read_text(encoding="utf-8")) if args.state and args.state.is_file() else {}
    failures, report = judge(homes, status, sitemaps, keys, llms, previous)
    report["failures"] = failures
    print(json.dumps(report))
    if args.report:
        args.report.write_text(json.dumps(report, indent=1), encoding="utf-8")
    if failures:
        return 1
    if args.state:
        args.state.write_text(json.dumps({k: sorted(v) for k, v in homes.items()}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
