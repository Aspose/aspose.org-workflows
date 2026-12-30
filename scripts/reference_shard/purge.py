"""Purge only what was written. A refused or failed purge stops the run: the CDN keeps pages for 30 days."""
from __future__ import annotations

import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .common import HOSTS, Stop, prefix
from .store import parallel

API = "https://api.dynabic.com/bn/purge"
WORKERS = 8


def targets(environment: str, keys: list[str], shard: str = "", langs: list[str] = ()) -> list[tuple[str, bool]]:
    """[(url, exact)] for written keys. With a shard, each language gets one prefix purge for its family instead of
    one call per page. Exact matters for URLs ending in '/', which the CDN otherwise treats as prefixes."""
    host, result = HOSTS[environment], {}
    family = shard.split("/")[0] if shard else ""
    if family:
        for lang in langs:
            result[f"{host}/{prefix(lang)}{family}/*"] = False
    for key in keys:
        if family and any(key.startswith(f"{prefix(l)}{family}/") for l in langs):
            continue
        if key == "index.html" or key.endswith("/index.html"):
            result[f"{host}/{urllib.parse.quote(key[: -len('index.html')])}"] = True
        else:
            result[f"{host}/{urllib.parse.quote(key)}"] = True
    return sorted(result.items())


def purge(urls: list[tuple[str, bool]], api_key: str | None = None, opener=urllib.request.urlopen) -> None:
    api_key = api_key or os.environ["BUNNY_KEY"]
    def one(item):
        url, exact = item
        query = {"url": url, "async": "true"}
        if exact and url.endswith("/"):
            query["exactPath"] = "true"
        request = urllib.request.Request(f"{API}?{urllib.parse.urlencode(query)}", headers={"X-Api-Key": api_key})
        for attempt in range(1, 6):
            try:
                with opener(request, timeout=60):
                    break
            except (urllib.error.URLError, OSError) as error:
                if attempt == 5:
                    raise Stop(f"CDN purge failed for {url}: {error}") from error
                time.sleep(attempt * 10)

    parallel(one, urls, WORKERS)
