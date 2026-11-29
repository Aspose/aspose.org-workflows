"""Remove old published copies that still show a package name which does not exist, and send their readers to the
current page. One-off, owner-approved 2026-11-29.

Which objects are looked at, and nothing else:
  * on docs, kb, products and blog: everything under the 11 languages the site builds no longer produce
    (bg ca da fi hr lt lv ms no sk sr), and those languages' search data files in the bucket root;
  * on blog: the Markdown and text copies of two retired posts.
An object is acted on only when it shows a wrong name (pip `aspose-font`; NuGet id `Aspose.Cells_FOSS`; the C#
namespace of that spelling is correct and ignored).

What happens to such an object:
  redirect    a page (index.html) is replaced by a redirect to the same page in English (or its nearest live parent)
  moved-note  a retired post's .md/.txt copy is replaced by a short note naming the replacement
  delete      anything else (feeds, search data): it has no page to send a reader to

Two commands:
  scan  --environment E --out DIR              read only: writes DIR/plan.json (with a digest), DIR/backup/ (every
                                               object to be changed, with its headers and access rights)
  apply --environment E --out DIR --expect D   changes exactly the plan in DIR, only if its digest is D, each object
                                               only if it is still the one that was scanned; then verifies each one
"""
from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SITES = ("docs", "kb", "products", "blog")
LANGUAGES = ("bg", "ca", "da", "fi", "hr", "lt", "lv", "ms", "no", "sk", "sr")
RETIRED_SITE = "blog"
RETIRED_POSTS = ("cells/net/introducing-cells-foss-net", "cells/net/spreadsheet-management-in-net")
SUFFIXES = (".html", ".xml", ".json", ".js", ".md", ".txt")
ENDPOINTS = {"production": "https://s3.dynabic.com", "staging": "https://s3-qa.dynabic.com"}
MAX_ACTIONS = 800
CACHE = "public, max-age=3600"
NAMESPACE = re.compile(
    r"(?:\b(?:using\s+(?:static\s+)?(?:\w+\s*=\s*)?|namespace\s+|Imports\s+))Aspose\.Cells_FOSS[A-Za-z0-9_.]*"
    r"|<RootNamespace>\s*Aspose\.Cells_FOSS[A-Za-z0-9_.]*\s*</RootNamespace>"
    r"|Aspose\.Cells_FOSS`?\s+namespace\b"
    r"|Aspose\.Cells_FOSS\.[A-Za-z_][A-Za-z0-9_]*")      # ASCII only: translated prose may follow a full stop
WRONG = {"cells": re.compile(r"Aspose\.Cells_FOSS"), "font": re.compile(r"(?<![\w/.-])aspose-font(?![-\w/])")}
WRONG_LINK = re.compile(r"(?:packages|project)/(?:Aspose\.Cells_FOSS|aspose-font)(?![-\w.])")


class Refused(RuntimeError):
    """The run stops before (or instead of) changing anything further."""


def bucket_name(site: str, environment: str) -> str:
    return f"{site}-qa-aspose-org" if environment == "staging" else f"{site}-aspose-org"


def public_base(site: str, environment: str) -> str:
    return f"https://{site}-qa.aspose.org/" if environment == "staging" else f"https://{site}.aspose.org/"


# --- what counts as wrong ---------------------------------------------------------------------------------------

def json_strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (k, *json_strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in json_strings(v)]
    return []


def data_text(body: str) -> str:
    """The strings inside JSON, with their escapes resolved; text that is not JSON has its line escapes resolved."""
    try:
        return "\n".join(json_strings(json.loads(body)))
    except ValueError:
        return body.replace("\\r", "\n").replace("\\n", "\n").replace("\\t", " ")


def visible_text(key: str, body: str) -> str:
    """The text a reader (or a search engine) sees in this object."""
    if key.endswith(".json"):
        return data_text(body)
    if key.endswith(".js"):
        return data_text(body)
    if not key.endswith((".html", ".xml")):
        return body
    if key.endswith(".xml"):
        body = html.unescape(body)              # feeds carry escaped HTML, once
    hidden = []
    if key.endswith(".html"):                   # search engines read these too
        hidden = [html.unescape(m.group(2)) for m in
                  re.finditer(r"(?is)<meta\b[^>]*?\bcontent=([\"'])(.*?)\1", body)]
        hidden += [data_text(m.group(1).strip()) for m in
                   re.finditer(r"(?is)<script\b[^>]*ld\+json[^>]*>(.*?)</script>", body)]
    body = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", body)
    body = re.sub(r"(?i)</(p|li|tr|h\d|div|pre|td|th|code|title|description)>|<br\s*/?>", "\n", body)
    body = re.sub(r"<[^>]+>", "", body)
    return "\n".join([html.unescape(body), *hidden])


def plain(data: bytes) -> bytes:
    """The deploy stores pages, feeds and data compressed (Content-Encoding: gzip)."""
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def wrong_names(key: str, data: bytes) -> list[str]:
    """Which wrong names this object shows. A page under /cells/ or /font/ is checked for that family's name only."""
    body = plain(data).decode("utf-8", "replace")
    families = [f for f in WRONG if f"/{f}/" in f"/{key}"] or list(WRONG)
    text = NAMESPACE.sub(" ", visible_text(key, body))
    found = [family for family in families if WRONG[family].search(text)]
    if WRONG_LINK.search(body):
        found.append("package link")
    return found


# --- storage ----------------------------------------------------------------------------------------------------

class AwsStore:
    """One environment's buckets through the AWS command line, as the deploy jobs reach them."""

    def __init__(self, environment: str):
        self.endpoint = ENDPOINTS[environment]

    def _run(self, *args: str) -> str:
        command = ["aws", "--endpoint-url", self.endpoint, *args]
        for attempt in (1, 2, 3):
            done = subprocess.run(command, capture_output=True, text=True, timeout=1800)
            if done.returncode == 0:
                return done.stdout
            if attempt < 3:
                time.sleep(attempt * 15)
        raise Refused(f"aws {' '.join(args[:2])} failed three times: {done.stderr.strip()[-300:]}")

    def list(self, bucket: str, prefix: str) -> dict[str, str]:
        out = self._run("s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix, "--output", "json")
        listed = json.loads(out) if out.strip() else {}
        return {o["Key"]: o["ETag"].strip('"') for o in listed.get("Contents", []) or []}

    def download_prefix(self, bucket: str, prefix: str, folder: Path) -> None:
        includes = [part for suffix in SUFFIXES for part in ("--include", f"*{suffix}")]
        self._run("s3", "cp", f"s3://{bucket}/{prefix}", str(folder / prefix), "--recursive", "--exclude", "*",
                  *includes, "--only-show-errors")

    def get(self, bucket: str, key: str) -> bytes:
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "object"
            self._run("s3api", "get-object", "--bucket", bucket, "--key", key, str(target))
            return target.read_bytes()

    def head(self, bucket: str, key: str) -> dict:
        return json.loads(self._run("s3api", "head-object", "--bucket", bucket, "--key", key, "--output", "json"))

    def public_read(self, bucket: str, key: str) -> bool:
        acl = json.loads(self._run("s3api", "get-object-acl", "--bucket", bucket, "--key", key, "--output", "json"))
        return any(g.get("Grantee", {}).get("URI", "").endswith("/AllUsers") and g.get("Permission") == "READ"
                   for g in acl.get("Grants", []))

    def put(self, bucket: str, key: str, data: bytes, content_type: str, public: bool) -> None:
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "object"
            source.write_bytes(data)
            access = ["--acl", "public-read"] if public else []
            self._run("s3api", "put-object", "--bucket", bucket, "--key", key, "--body", str(source),
                      "--content-type", content_type, "--cache-control", CACHE, *access)

    def delete(self, bucket: str, key: str) -> None:
        self._run("s3api", "delete-object", "--bucket", bucket, "--key", key)


# --- where a reader should go -----------------------------------------------------------------------------------

def fetch(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "aspose-retire-stale", "Cache-Control": "no-cache"})
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                if response.geturl() != url:        # an HTTP redirect: judged like a page redirect, by the caller
                    return 200, f'<meta http-equiv="refresh" content="0; url={html.escape(response.geturl(), quote=True)}">'
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code in (404, 410):            # anything else, 403 included, does not prove a page is missing
                return error.code, ""
        except OSError:
            pass
        time.sleep(attempt * 5)
    raise Refused(f"cannot tell whether {url} is live")


def refresh_target(url: str, body: str) -> str | None:
    found = re.search(r"http-equiv=[\"']?refresh[\"']?[^>]*?url=([^\"'> ]+)", body, re.I)
    return urllib.parse.urljoin(url, html.unescape(found.group(1))) if found else None


def live_page(base: str, path: str, get=fetch) -> str:
    """The live page at base+path, following redirects; if there is none, the nearest live parent."""
    parts = [p for p in path.split("/") if p]
    while True:
        url = base + "".join(urllib.parse.quote(p) + "/" for p in parts)
        for _ in range(4):
            status, body = get(url)
            onward = refresh_target(url, body) if status == 200 else None
            if not onward:
                break
            url = onward
        if (status == 200 and not refresh_target(url, body) and url.startswith(base)
                and url[len(base):].split("/")[0] not in LANGUAGES):
            return url
        if not parts:
            raise Refused(f"no live page to redirect to under {base}")
        parts.pop()


def redirect_page(target: str) -> bytes:
    safe = html.escape(target, quote=True)
    return (f'<!DOCTYPE html><html lang="en-us"><head><title>{safe}</title><link rel="canonical" href="{safe}">'
            f'<meta name="robots" content="noindex"><meta charset="utf-8">'
            f'<meta http-equiv="refresh" content="0; url={safe}"></head></html>\n').encode("utf-8")


def moved_note(key: str, target: str) -> bytes:
    if key.endswith(".md"):
        return f"# This page has moved\n\nThis post was replaced. Read it here: [{target}]({target})\n".encode("utf-8")
    return f"This page has moved. This post was replaced. Read it here: {target}\n".encode("utf-8")


def replacement(entry: dict) -> tuple[bytes, str] | None:
    """The bytes and content type that replace this object, or None for a deletion."""
    if entry["action"] == "redirect":
        return redirect_page(entry["target"]), "text/html; charset=utf-8"
    if entry["action"] == "moved-note":
        kind = "text/markdown" if entry["key"].endswith(".md") else "text/plain"
        return moved_note(entry["key"], entry["target"]), f"{kind}; charset=utf-8"
    return None


# --- scan -------------------------------------------------------------------------------------------------------

def plan_digest(entries: list[dict]) -> str:
    rows = sorted([e["bucket"], e["key"], e["action"], e["target"], e["etag"]] for e in entries)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=True).encode("ascii")).hexdigest()


def candidates(store, environment: str, work: Path):
    """Yield (site, bucket, key, etag, bytes) for every object that may be looked at."""
    for site in SITES:
        bucket = bucket_name(site, environment)
        folder = work / bucket
        for language in LANGUAGES:
            prefix = f"{language}/"
            listed = {k: v for k, v in store.list(bucket, prefix).items() if k.endswith(SUFFIXES)}
            if listed:
                store.download_prefix(bucket, prefix, folder)
            for key, etag in sorted(listed.items()):
                local = folder / key
                if not local.is_file():
                    raise Refused(f"{bucket}/{key} was listed but not downloaded")
                yield site, bucket, key, etag, local.read_bytes()
            for key, etag in sorted(store.list(bucket, f"{language}.search-data").items()):
                yield site, bucket, key, etag, store.get(bucket, key)
        if site == RETIRED_SITE:
            for post in RETIRED_POSTS:
                for suffix in (".md", ".txt"):
                    listed = store.list(bucket, post + suffix)
                    if post + suffix in listed:
                        yield site, bucket, post + suffix, listed[post + suffix], store.get(bucket, post + suffix)


def decide(site: str, key: str, environment: str, get=fetch) -> tuple[str, str]:
    base = public_base(site, environment)
    retired = [post for post in RETIRED_POSTS if site == RETIRED_SITE and key in (post + ".md", post + ".txt")]
    if retired:
        status, body = get(base + retired[0] + "/")
        if status != 200 or not refresh_target(base + retired[0] + "/", body):
            raise Refused(f"{retired[0]}: no replacement post found (the old address does not redirect)")
        page = live_page(base, retired[0], get)
        if (base + retired[0] + "/").startswith(page):          # the post itself, or one of its parent sections
            raise Refused(f"{retired[0]}: no replacement post found")
        copy = page.rstrip("/") + ".md"
        return "moved-note", copy if get(copy)[0] == 200 else page
    language, _, rest = key.partition("/")
    if language in LANGUAGES and (rest == "index.html" or rest.endswith("/index.html")):
        return "redirect", live_page(base, rest[: -len("index.html")], get)
    return "delete", ""


def scan(store, environment: str, out: Path, get=fetch) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise Refused(f"{out} is not empty")
    entries, looked = [], collections.Counter()
    with tempfile.TemporaryDirectory() as work:
        for site, bucket, key, etag, data in candidates(store, environment, Path(work)):
            looked[site] += 1
            names = wrong_names(key, data)
            if not names:
                continue
            action, target = decide(site, key, environment, get)
            entry = {"site": site, "bucket": bucket, "key": key, "action": action, "target": target, "etag": etag,
                     "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "shows": names}
            backup = out / "backup" / bucket / key
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(data)
            entry["head"] = {k: v for k, v in store.head(bucket, key).items()
                             if k in ("ContentType", "CacheControl", "ContentEncoding", "LastModified", "Metadata")}
            entry["public_read"] = store.public_read(bucket, key)
            entries.append(entry)
    plan = {"environment": environment, "digest": plan_digest(entries), "looked_at": dict(looked),
            "actions": sorted(entries, key=lambda e: (e["bucket"], e["key"]))}
    (out / "plan.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    return plan


def report(plan: dict) -> str:
    counts = collections.Counter((e["site"], e["action"]) for e in plan["actions"])
    lines = [f"environment: {plan['environment']}", f"objects looked at: {plan['looked_at']}",
             f"objects to change: {len(plan['actions'])}", f"digest: {plan['digest']}", "", "| site | action | objects |",
             "|---|---|---|"]
    lines += [f"| {site} | {action} | {number} |" for (site, action), number in sorted(counts.items())]
    lines += [""] + [f"{e['action']:10} {e['bucket']}/{e['key']}" + (f" -> {e['target']}" if e["target"] else "")
                     for e in plan["actions"]]
    return "\n".join(lines)


# --- apply ------------------------------------------------------------------------------------------------------

def check_plan(plan: dict, environment: str, expect: str, out: Path) -> None:
    entries = plan["actions"]
    if plan["environment"] != environment:
        raise Refused("the plan was made for another environment")
    if not expect or plan["digest"] != expect or plan_digest(entries) != expect:
        raise Refused(f"the plan's digest is {plan_digest(entries)}, not the approved one")
    if not entries or len(entries) > MAX_ACTIONS:
        raise Refused(f"{len(entries)} actions: expected between 1 and {MAX_ACTIONS}")
    for e in entries:
        switched_off = e["key"].startswith(tuple(p for l in LANGUAGES for p in (f"{l}/", f"{l}.search-data")))
        retired = e["site"] == RETIRED_SITE and e["key"] in {p + s for p in RETIRED_POSTS for s in (".md", ".txt")}
        if (e["site"] not in SITES or e["bucket"] != bucket_name(e["site"], environment)
                or not (retired or switched_off)):
            raise Refused(f"{e['bucket']}/{e['key']} is outside what this tool may change")
        saved = out / "backup" / e["bucket"] / e["key"]
        if not saved.is_file() or hashlib.sha256(saved.read_bytes()).hexdigest() != e["sha256"]:
            raise Refused(f"no matching backup of {e['bucket']}/{e['key']}")


def apply(store, environment: str, out: Path, expect: str) -> list[str]:
    plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    check_plan(plan, environment, expect, out)
    # every object must still be the scanned one before the first change
    current: dict[str, dict[str, str]] = {}
    for e in plan["actions"]:
        etag = store.list(e["bucket"], e["key"]).get(e["key"])
        if etag != e["etag"]:
            raise Refused(f"{e['bucket']}/{e['key']} changed since the scan; nothing was changed")
        current.setdefault(e["bucket"], {})[e["key"]] = etag
    done, problems = [], []

    def record() -> dict:
        # written after every object, so an interrupted run still says what it changed
        result = {"digest": expect, "changed_and_verified": done, "problems": problems,
                  "not_reached": len(plan["actions"]) - len(done) - len(problems)}
        (out / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
        return result

    result = record()
    for e in plan["actions"]:
        new = replacement(e)
        try:
            if new is None:
                store.delete(e["bucket"], e["key"])
                ok = e["key"] not in store.list(e["bucket"], e["key"])
            else:
                data, content_type = new
                store.put(e["bucket"], e["key"], data, content_type, e["public_read"])
                ok = store.get(e["bucket"], e["key"]) == data and store.public_read(e["bucket"], e["key"]) == e["public_read"]
        except Exception as error:      # any failure stops the run; what was done stays recorded
            problems.append(f"{e['bucket']}/{e['key']}: {type(error).__name__}: {error}")
            record()
            break
        (done if ok else problems).append(f"{e['action']} {e['bucket']}/{e['key']}")
        result = record()
    result = record()
    if problems or result["not_reached"]:
        raise Refused(f"{len(done)} done, {len(problems)} problems, {result['not_reached']} not reached: {problems[:5]}")
    return done


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("scan", "apply"))
    parser.add_argument("--environment", choices=sorted(ENDPOINTS), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--expect", default="")
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            text = report(scan(AwsStore(args.environment), args.environment, args.out))
        else:
            done = apply(AwsStore(args.environment), args.environment, args.out, args.expect.strip())
            text = f"changed and verified: {len(done)} objects"
    except Refused as error:
        print(f"::error title=Stopped::{error}")
        return 1
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("```\n" + text[:60000] + "\n```\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
