"""The steps of a one-shard run. Run from the site checkout:

    python -I _wf/scripts/reference_shard/cli.py <step> --environment E --shard F/P --state DIR [--publish]

Release job: resolve, prune, shard-prepare, shard-verify, release.
Publish job: plan, segments, prune, publish. Also bootstrap (once), verify (read only) and audit.

--state is a folder on the runner shared by the jobs of a run. Without --publish nothing is written and nothing is
purged; the candidate files and diffs land in the state folder instead.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import signal
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reference_shard import audit, compose, fragments, ledger, published, purge, sitemap_merge  # noqa: E402
from reference_shard import snapshot, upload, write_scope  # noqa: E402
from reference_shard.common import (CONTENT, HOSTS, Stop, active_languages, check_shard, load_config,  # noqa: E402
                                    page_key, prefix)
from reference_shard.store import WORKERS, S3Store, parallel, plain, text_of  # noqa: E402

CONFIG = Path("configs/reference.aspose.org.toml")
EVERY_PAGE = Path("all") / CONTENT          # a second checkout with every content file, for the completeness check
LLMS = Path("llms-output") / "reference.aspose.org"
SITEMAPS = Path("public-sitemap")
ADDED = Path("added-sections.json")
BUDGET = 33000
COMPARE_LIMIT = 5 * 1024 * 1024
URL_WORKERS = 64
# Sitemap addresses asked for after a publish. The sitemaps themselves are checked against storage before it.
SITEMAP_SAMPLE = 500


def say(text: str) -> None:
    print(text, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text[:60000] + "\n\n")


class Timer:
    """Seconds spent in each part of a step, printed as it happens and listed at the end."""

    def __init__(self):
        self.started = self.last = time.monotonic()
        self.parts = []

    def mark(self, name: str) -> None:
        now = time.monotonic()
        self.parts.append((name, now - self.last))
        print(f"timing: {name} {now - self.last:.1f}s", flush=True)
        self.last = now

    def report(self, step: str) -> None:
        total = time.monotonic() - self.started
        detail = ", ".join(f"{name} {seconds:.0f}s" for name, seconds in self.parts)
        say(f"Time: {step} {total:.0f}s" + (f" ({detail})" if detail else ""))


class Run:
    def __init__(self, args, store=None):
        self.args = args
        self.environment, self.shard, self.publish = args.environment, args.shard, args.publish
        self.state = Path(args.state)
        self.state.mkdir(parents=True, exist_ok=True)
        self.store = store or S3Store(args.environment)
        self.ledger = ledger.Ledger(self.store, self.state.parent / f"records-{self.environment}")
        self.timer = Timer()

    def load(self, name: str, default=None):
        path = self.state / name
        if not path.is_file():
            if default is None:
                raise Stop(f"{name} is missing: an earlier step did not finish")
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def keep(self, name: str, value) -> None:
        (self.state / name).write_text(json.dumps(value), encoding="utf-8")

    def languages(self) -> list[str]:
        return active_languages(load_config(CONFIG))

    def candidate(self, name: str, data: bytes) -> None:
        path = self.state / "candidates" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def base(self) -> dict:
        state = self.ledger.state()
        if state is None:
            raise Stop("the ledger is empty: run bootstrap for this environment first")
        return state


def known_shards(content_root: Path = CONTENT) -> set[str]:
    return {f"{p.parent.parent.name}/{p.parent.name}" for p in (content_root / "en").glob("*/*/_index.md")}


def llm_names(known: set[str]) -> list[str]:
    families = sorted({s.split("/")[0] for s in known})
    return ["llms.txt", "llms-full.txt", "llms-manifest.json", "index.md", "index.txt",
            *(name for f in families for name in (f"{f}/llms.txt", f"{f}.md", f"{f}.txt"))]


def read_builds(known: set[str], environment: str, langs: list[str]) -> tuple[dict, dict]:
    """Records from the sitemap build and the LLM generator output of this checkout."""
    sitemaps = {lang: (SITEMAPS / lang / "sitemap.xml").read_text(encoding="utf-8")
                for lang in langs if (SITEMAPS / lang / "sitemap.xml").is_file()}
    if (SITEMAPS / "sitemap.xml").is_file():
        sitemaps[""] = (SITEMAPS / "sitemap.xml").read_text(encoding="utf-8")
    llms = {name: (LLMS / name).read_text(encoding="utf-8")
            for name in llm_names(known) if (LLMS / name).is_file()}
    return fragments.extract(sitemaps, llms, known, environment)


def new_releases(run: Run) -> dict:
    """{shard: {"release", "commit", "record"}} recorded by this run's earlier jobs: one shard, or all of a full run."""
    found = {}
    for path in sorted((run.state / "releases").glob("*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        found[value["shard"]] = value
    return found


def target(run: Run) -> tuple[dict, dict]:
    """(the state this run builds from, the shard releases that will be published when it is done)."""
    base = run.base()
    if run.args.rollback_to:
        return base, dict(run.ledger.earlier(run.args.rollback_to)["shards"])
    return base, dict(base["shards"])


# --- release job -------------------------------------------------------------------------------------------------

def resolve(run: Run) -> None:
    family, platform = check_shard(run.shard, CONTENT)
    (run.state / "listing-publish.json").unlink(missing_ok=True)     # left by an earlier attempt
    pages = sum(1 for p in (CONTENT / "en" / family / platform).rglob("*.md") if p.name != "_index.md")
    if pages * len(run.languages()) > BUDGET:
        raise Stop(f"{run.shard} would render {pages * len(run.languages())} pages, over the budget of {BUDGET}")
    base = run.base()
    if run.store.head("index.html") is None:
        raise Stop("storage has no home page: wrong bucket or credentials")
    say(f"`{run.shard}`: {pages} English pages; ledger version {base['number']} with {len(base['shards'])} shards; "
        f"{'PUBLISH' if run.publish else 'dry run, nothing will be written'}.")


def prune(run: Run) -> None:
    """Take platforms that will not be published out of the checkout, so no page lists them."""
    langs = run.languages()
    _, releases = target(run)
    this = tuple(run.shard.split("/")) if run.shard and not run.args.rollback_to else None
    keep = {(lang, *this) for lang in langs} if this else set()
    records = run.ledger.get_many({s: e["release"] for s, e in releases.items() if tuple(s.split("/")) != this})
    for shard, record in records.items():
        family, platform = shard.split("/")
        keep |= {(lang, family, platform) for lang in record["sitemap"] if lang in langs}
    for shard, new in ({} if run.args.rollback_to else new_releases(run)).items():
        family, platform = shard.split("/")
        keep = {k for k in keep if k[1:] != (family, platform)}
        keep |= {(lang, family, platform) for lang in new["record"]["sitemap"] if lang in langs}
    if ADDED.is_file():
        published.remove_added(json.loads(ADDED.read_text(encoding="utf-8")))
        ADDED.unlink()
    removed = published.prune(CONTENT, langs, keep)
    say(f"Left out of this build: {len(removed)} folders.\n" + ", ".join(sorted({r.split('/', 1)[1] for r in removed})))


def scope(run: Run, job: str, families: set[str] = frozenset()) -> list[str]:
    """Reduce public/ to the files this job may write."""
    public = Path("public")
    listing = run.load(f"listing-{job}.json")
    write, skipped = write_scope.split(public, job, run.shard, listing, run.languages(), families)
    changed = []
    for key in skipped:
        data = (public / key).read_bytes()
        if (key in listing and data[:2] != b"\x1f\x8b" and re.search(r"\.(png|jpg|ico|woff2?|gif|pdf)$", key)
                and hashlib.md5(data).hexdigest() != listing[key]):
            changed.append(key)
        (public / key).unlink()
    run.keep(f"planned-{job}.json", write)
    say(f"{job}: {len(write)} files to write, {len(skipped)} existing or shared files left alone."
        + (f"\nShared files that differ from storage and need a full run: {changed[:20]}" if changed else ""))
    return write


def shard_prepare(run: Run) -> None:
    family, platform = run.shard.split("/")
    public = Path("public")
    copies = [LLMS / f"{run.shard}.md", LLMS / f"{run.shard}.txt",
              *sorted(p for p in (LLMS / family / platform).rglob("*") if p.is_file())]
    if not (LLMS / family / platform / "llms.txt").is_file():
        raise Stop("the LLM generator produced no llms.txt for this shard")
    for path in copies:
        if path.is_file():
            destination = public / path.relative_to(LLMS)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
    # The family pages of this build list the shard's pages in their sidebar, as after a full run. Publish uses them.
    shutil.rmtree(run.state / "family", ignore_errors=True)
    for lang in run.languages():
        key = page_key(lang, family)
        if (public / key).is_file():
            (run.state / "family" / key).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(public / key, run.state / "family" / key)
    if not (run.state / "family" / page_key("en", family)).is_file():
        raise Stop("the build has no family page for this shard")
    run.timer.mark("copies")
    keys = [p.relative_to(public).as_posix() for p in public.rglob("*") if p.is_file()]
    folders = upload.folders(keys, run.shard, run.languages())
    run.keep("folders-shard.json", folders)
    run.keep("listing-shard.json", run.store.listing_in(folders))
    run.timer.mark(f"listing {len(folders)} folders")
    write = scope(run, "shard")
    if page_key("en", run.shard) not in write:
        raise Stop("the build has no platform page for this shard")


def shard_upload(run: Run) -> None:
    """Send the files of the write list that differ from storage."""
    if not run.publish:
        return
    keys = run.load("planned-shard.json")
    sent = upload.upload(run.store, Path("public"), keys, run.load("listing-shard.json"), upload.matchers(CONFIG))
    say(f"Uploaded {len(sent)} of {len(keys)} files; the rest already match.")


def shard_verify(run: Run) -> None:
    """Every built file is in storage with the same content and the platform page answers in each language."""
    if not run.publish:
        return
    public = Path("public")
    keys = run.load("planned-shard.json")

    def differs(key):
        data = run.store.get(key)
        return data is None or plain(data) != plain((public / key).read_bytes())

    # A matching checksum settles it. Anything else (hugo deploy compresses differently) is read and compared.
    existing = run.store.listing_in(run.load("folders-shard.json"))
    unsure = upload.differing(public, keys, existing, upload.matchers(CONFIG))
    run.timer.mark(f"checksums, {len(unsure)} to read")
    wrong = [key for key, bad in zip(unsure, parallel(differs, unsure)) if bad]
    if wrong:
        raise Stop(f"{len(wrong)} files did not arrive: {wrong[:10]}")
    pages = [f"{HOSTS[run.environment]}/{prefix(l)}{run.shard}/" for l in run.languages()
             if page_key(l, run.shard) in keys]
    purge.purge(purge.targets(run.environment, [], run.shard, run.languages()))
    check_urls(pages)
    say(f"Shard verified: {len(keys)} files in storage, {len(pages)} platform pages answer 200.")


def release(run: Run) -> None:
    """Record what was deployed. It counts only once a publish job names it in the ledger.

    A shard run records the files it verified; a full run's shard job records what it built for that shard."""
    _, shards = read_builds(known_shards(), run.environment, run.languages())
    record = shards.get(run.shard)
    if not record or not record["sitemap"].get("en") or not record["full"]:
        raise Stop(f"the builds hold no sitemap entries or LLM text for {run.shard}")
    public = Path("public")
    keys = run.load("planned-shard.json", [])
    if not keys:
        built = (p.relative_to(public).as_posix() for p in public.rglob("*") if p.is_file())
        keys = sorted(k for k in built if write_scope.in_shard(k, run.shard, run.languages()))
    record["pages"] = {key: hashlib.sha256(plain((public / key).read_bytes())).hexdigest()[:20] for key in keys}
    identifier = run.ledger.put(run.shard, record) if run.publish else ""
    (run.state / "releases").mkdir(exist_ok=True)
    run.keep("releases/%s--%s.json" % tuple(run.shard.split("/")), {"shard": run.shard, "release": identifier, "record": record,
                              "commit": os.environ.get("CONTENT_SHA", "unknown")})
    say(f"Release {identifier or '(dry run, not stored)'}: "
        f"{sum(len(e) for e in record['sitemap'].values())} sitemap entries, {len(record['full'])} LLM pages.")


# --- publish job -------------------------------------------------------------------------------------------------

def plan(run: Run) -> None:
    """Take the starting picture and name the families whose pages must be rebuilt."""
    base, releases = target(run)
    changed = {s for s in set(base["shards"]) | set(releases) if base["shards"].get(s) != releases.get(s)}
    if not run.args.rollback_to:
        changed |= set(new_releases(run))
        if run.shard:
            changed.add(run.shard)
    added = published.complete_sections(CONTENT, EVERY_PAGE, run.languages())
    ADDED.write_text(json.dumps(added), encoding="utf-8")   # in the workspace, which every checkout cleans
    say(f"Added {len(added)} pages of folders that have no index page, for the sitemap build.")
    run.keep("base.json", base)
    run.keep("changed.json", sorted(changed))
    listing = run.store.listing()
    run.keep("listing-publish.json", listing)
    run.keep("listing-home.json", listing)


def segments(run: Run) -> None:
    """Add the pages of the affected families to the home build."""
    with open(CONFIG, "a", encoding="utf-8") as handle:
        for family in sorted({s.split("/")[0] for s in run.load("changed.json")}):
            handle.write(f'\n[[segments.shared.includes]]\n  path = "/{family}"\n')


def status(url: str) -> int | str:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "aspose-shard-check"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (OSError, http.client.HTTPException) as error:
        return type(error).__name__


def serves(item: tuple[str, bytes]) -> bool:
    """Does the CDN hand out this content? Large files are given as their stored size and compared by that only."""
    url, stored = item
    big = isinstance(stored, int)
    request = urllib.request.Request(url, method="HEAD" if big else "GET",
                                     headers={"User-Agent": "aspose-shard-check"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            if not big:
                return plain(response.read()) == plain(stored)
            length = response.headers.get("Content-Length")
            return length is None or int(length) == stored
    except (OSError, http.client.HTTPException):
        return False


def cache_state(url: str) -> str:
    """What the CDN says about its copy, for the log."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "aspose-shard-check"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return ", ".join(f"{name}: {response.headers.get(name)}"
                             for name in ("CDN-Cache", "CDN-CachedAt", "Last-Modified", "Content-Length"))
    except (OSError, http.client.HTTPException) as error:
        return type(error).__name__


def retry(items: list, passes, what: str, workers: int = WORKERS, again=None) -> None:
    pending = list(items)
    for attempt in (1, 2, 3, 4):
        pending = [item for item, ok in zip(pending, parallel(passes, pending, workers)) if not ok]
        if not pending:
            return
        if again and attempt < 4:
            again(pending)
        time.sleep(attempt * 20)
    names = [item[0] if isinstance(item, tuple) else item for item in pending]
    raise Stop(f"{len(pending)} addresses {what}: {names[:10]}")


def check_urls(urls: list[str]) -> None:
    retry(urls, lambda url: status(url) == 200, "do not answer 200", URL_WORKERS)


def check_content(run: Run, keys: list[str]) -> None:
    host = HOSTS[run.environment]

    def expected(key):
        size = run.store.head(key)["Length"]
        url = host + "/" + (key[: -len("index.html")] if key.endswith("index.html") else key)
        return url, size if size > COMPARE_LIMIT else run.store.get(key)

    items = parallel(expected, keys)
    key_of = {url: key for (url, _), key in zip(items, keys)}

    def purge_again(stale):
        for url, _ in stale:
            say(f"Still stale, purging again: {url} ({cache_state(url)})")
        purge.purge(purge.targets(run.environment, [key_of[url] for url, _ in stale]))

    retry(items, serves, "still serve other content after the purge", again=purge_again)


def check_sitemaps(run: Run, files: dict[str, str], releases: dict, exists, linked: dict[str, set[str]]) -> None:
    """The composed sitemaps against the content files and storage, independently of the composer."""
    known = known_shards(EVERY_PAGE)
    families = {s.split("/")[0] for s in releases}
    hidden_families = {s.split("/")[0] for s in known} - families
    reports = []
    for lang in run.languages():
        key = f"{lang}/sitemap.xml"
        if key not in files:
            raise Stop(f"no sitemap would be published for {lang}")

        def listed(page, lang=lang):
            """A page that is expected in the sitemap: it exists and belongs to nothing unpublished."""
            path = page[len(prefix(lang)):] if page.startswith(prefix(lang)) else page
            parts = path.split("/")[:-1]
            shard = "/".join(parts[:2])
            if (shard in known and shard not in releases) or (parts and parts[0] in hidden_families):
                return False
            return exists(page)

        platforms = {s for s in releases if f"/{prefix(lang)}{s}/" in linked.get(lang, set())}
        counts = sitemap_merge.verify(lang, run.environment, files[key], EVERY_PAGE, run.shard, listed,
                                      {"added": [], "updated": [], "removed_outside": []}, platforms)
        reports.append(f"| {lang} | {counts['listed']} | {counts['in_content_not_deployed']} |")
    say("Sitemap check passed.\n\n| lang | listed | not deployed |\n|---|---|---|\n" + "\n".join(reports))


def publish(run: Run) -> None:
    langs, public = run.languages(), Path("public")
    rollback = run.args.rollback_to
    base, releases = run.load("base.json"), target(run)[1]
    changed = set(run.load("changed.json"))
    if rollback:    # the version being restored also had its own site pages
        site = run.ledger.get(ledger.SITE, run.ledger.earlier(rollback)["site"])
    else:
        site, _ = read_builds(known_shards(EVERY_PAGE), run.environment, langs)   # CONTENT has been pruned

    new = {} if rollback else new_releases(run)
    if run.shard and not rollback and run.shard not in new:
        raise Stop(f"the state folder holds no release for {run.shard}")
    records = run.ledger.get_many({s: e["release"] for s, e in releases.items() if s not in new})
    for shard, value in new.items():
        records[shard] = value["record"]
        releases[shard] = {"release": value["release"], "commit": value["commit"]}

    run.timer.mark("builds and ledger records")
    composed = compose.compose(site, records, run.environment, {s: e["commit"] for s, e in releases.items()})
    run.timer.mark("compose")
    listing = run.load("listing-publish.json")
    # A full run's shard jobs have uploaded their family pages already; rebuilt here they would lose their sidebar.
    # A rollback rewrites a family page only where the family gains or loses a platform, for the same reason.
    rewritten = set(base["shards"]) ^ set(releases) if rollback else changed if run.shard else set()
    families = {s.split("/")[0] for s in rewritten}
    if run.shard and not rollback:
        for path in (run.state / "family").rglob("index.html"):
            destination = public / path.relative_to(run.state / "family")
            if destination.is_file():
                shutil.copyfile(path, destination)
    write_home = scope(run, "home", families)
    planned = set(run.load("planned-shard.json", [])) | set(write_home) | set(composed)

    def exists(key):
        return key in planned or key in listing or run.store.head(key) is not None

    new_home, old_home, base_tags = {}, {}, {}
    home_keys = [page_key(lang, "") for lang in langs]
    for lang, key, meta, text in zip(langs, home_keys, parallel(run.store.head, home_keys),
                                     parallel(lambda k: text_of(run.store, k), home_keys)):
        old_home[lang], base_tags[key] = text, meta["ETag"] if meta else None
        if (public / key).is_file():
            new_home[lang] = (public / key).read_text(encoding="utf-8")
    gone = set(base["shards"]) - set(releases)
    run.timer.mark("home pages")
    report = published.gate_home(new_home, old_home, exists, run.environment, "" if rollback else run.shard,
                                 may_remove=gone)
    say("Home gate passed.\n" + "\n".join(
        f"- {lang}: added {r['added']}, removed {r['removed']}" for lang, r in report.items()
        if r["added"] or r["removed"]))
    check_sitemaps(run, composed, releases, exists,
                   {lang: published.links(html, run.environment) for lang, html in new_home.items()})

    run.timer.mark("gates")
    files = {key: text.encode("utf-8") for key, text in composed.items()}
    files |= {key: (public / key).read_bytes() for key in write_home}
    # No download where the listing settles it: the stored bytes are the content itself, or the file is still what the
    # last publish wrote and that publish had the same content.
    known, digest = run.ledger.published(), {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}

    def settled(key):
        entry = known.get(key)
        return listing.get(key) == hashlib.md5(files[key]).hexdigest() or bool(
            entry and entry == {"plain": digest[key], "etag": listing.get(key)})

    unsure = [key for key in files if not settled(key)]
    live = dict(zip(unsure, parallel(run.store.get, unsure)))
    run.timer.mark(f"downloading {len(unsure)} of {len(files)} files to compare")
    differing = {key: files[key] for key in unsure if live[key] is None or plain(live[key]) != plain(files[key])}
    for key, data in differing.items():
        run.candidate(key, plain(data))
        if live[key] is not None and not key.endswith("sitemap.xml"):
            diff = difflib.unified_diff(plain(live[key]).decode("utf-8", "replace").splitlines(),
                                        plain(data).decode("utf-8", "replace").splitlines(),
                                        "live", "new", lineterm="", n=1)
            run.candidate(f"{key}.diff", "\n".join(list(diff)[:5000]).encode("utf-8"))
    say(f"Ledger: {len(releases)} shards after this run; changing {sorted(changed)}"
        + (f"; no longer published: {sorted(gone)}" if gone else "")
        + f".\n{len(differing)} global and home files differ from live: {sorted(differing)[:40]}")
    run.keep("planned-publish.json", sorted(set(differing) | set(run.load("planned-shard.json", []))))

    if not run.publish:
        return
    if rollback:
        state = run.ledger.rollback(rollback)[0]
    else:
        state = run.ledger.commit(base, run.ledger.put(ledger.SITE, site), {s: releases[s] for s in new})
    say(f"Ledger committed: version {state['number']}. If a later step fails, run publish again.")
    run.timer.mark("ledger commit")

    def note(etags):
        run.ledger.note_published({k: {"plain": digest[k], "etag": etags[k]} for k in files if etags.get(k)})

    if not differing:
        note(listing)
        return
    folder = run.state / f"snapshot-{state['number']}"
    written = snapshot.publish(run.store, differing, listing, base_tags, folder, live)
    run.timer.mark(f"snapshot and upload of {len(written)} files")
    try:
        purge.purge(purge.targets(run.environment, list(written)))
        run.timer.mark("purge")
        check_content(run, list(written))
        run.timer.mark("content check")
        links = {p for html in new_home.values() for p in published.links(html, run.environment)}
        entries = [u for key, text in composed.items() if key.endswith("/sitemap.xml")
                   for u in re.findall(r"<loc>([^<]+)</loc>", text)]
        check_urls(sorted({HOSTS[run.environment] + p for p in links}
                          | set(random.sample(entries, min(SITEMAP_SAMPLE, len(entries))))))
    except BaseException:
        snapshot.restore(run.store, folder)
        purge.purge(purge.targets(run.environment, list(written)))
        raise
    run.timer.mark("link check")
    note(listing | written)
    say(f"Published {len(written)} files; content checked through the CDN and every home link answers 200.")


# --- bootstrap, verify, audit ------------------------------------------------------------------------------------

def live_records(run: Run) -> tuple[dict, dict, dict[str, str]]:
    """Records cut from what is live now, and the live files themselves."""
    known, langs = known_shards(), run.languages()
    names = [f"{l}/sitemap.xml" for l in langs] + ["sitemap.xml", *llm_names(known)]
    texts = {name: text for name, text in zip(names, parallel(lambda n: text_of(run.store, n), names))
             if text is not None}
    for required in ("sitemap.xml", "en/sitemap.xml", "llms.txt", "llms-full.txt", "llms-manifest.json"):
        if required not in texts:
            raise Stop(f"there is no live {required}")
    sitemaps = {l: texts[f"{l}/sitemap.xml"] for l in langs if f"{l}/sitemap.xml" in texts}
    sitemaps[""] = texts["sitemap.xml"]
    llms = {n: t for n, t in texts.items() if not n.endswith("sitemap.xml")}
    site, shards = fragments.extract(sitemaps, llms, known, run.environment)
    home = text_of(run.store, "index.html")
    if home is None:
        raise Stop("the live home page cannot be read: wrong bucket or credentials")
    linked = published.links(home, run.environment)
    present = {s: r for s, r in shards.items()
               if f"/{s}/" in linked and run.store.head(page_key("en", s)) is not None}
    return site, present, texts


def differences(composed: dict[str, str], live: dict[str, str]) -> list[str]:
    """What composing would change, file by file, in entries or lines."""
    def pieces(name, text):
        if name.endswith("sitemap.xml"):
            return set(re.findall(r"<url>.*?</url>|<sitemap>.*?</sitemap>", text, re.S))
        if name == "llms-manifest.json":
            return set(json.loads(text)["files"])
        if name == "llms-full.txt":
            return set(text.split("\n\n---\n\n"))
        return set(text.split("\n"))

    result = []
    for name in sorted(set(composed) | set(live)):
        before = pieces(name, live[name]) if name in live else set()
        after = pieces(name, composed[name]) if name in composed else set()
        if before != after:
            result.append(f"{name}: {len(before - after)} gone, {len(after - before)} new")
    return result


def bootstrap(run: Run) -> None:
    """Fill the ledger from the live files. Writes only the ledger; no public file changes."""
    if run.ledger.state() is not None:
        raise Stop("this environment already has a ledger")
    run.keep("listing-publish.json", run.store.listing())
    site, shards, live = live_records(run)
    composed = compose.compose(site, shards, run.environment)
    for name, text in composed.items():
        run.candidate(name, text.encode("utf-8"))
    missing = sorted(set(site["known"]) - set(shards))
    say(f"Bootstrap: {len(shards)} published shards; not published: {missing}.\n"
        "Composed files against live:\n" + ("\n".join(f"- {d}" for d in differences(composed, live)) or "- identical"))
    if run.publish:
        state = run.ledger.commit(None, run.ledger.put(ledger.SITE, site),
                                  {s: {"release": run.ledger.put(s, r), "commit": "bootstrap"}
                                   for s, r in shards.items()})
        say(f"Ledger created: version {state['number']}.")


def verify(run: Run) -> None:
    """Read only: do the ledger, storage and the live files agree?"""
    state = run.base()
    site, records, commits = run.ledger.records(state)
    composed = compose.compose(site, records, run.environment, commits)
    live = {n: t for n, t in zip(composed, parallel(lambda n: text_of(run.store, n), composed)) if t is not None}
    drift = differences(composed, live)
    missing = [s for s in records if run.store.head(page_key("en", s)) is None]
    if drift or missing:
        raise Stop(f"ledger version {state['number']} and live disagree. Pages missing: {missing}.\n"
                   + "\n".join(drift[:40]))
    say(f"Ledger version {state['number']} agrees with the live files ({len(records)} shards).")


def audit_step(run: Run) -> None:
    job = "publish" if (run.state / "listing-publish.json").is_file() else "shard"
    listing = run.load(f"listing-{job}.json", {})
    if not listing:
        say("Nothing was listed, so nothing was written.")
        return
    written = set(run.load(f"planned-{job}.json", [])) if run.publish else set()
    folders = run.load("folders-shard.json", []) if job == "shard" else []
    changes = audit.changes(listing, run.store.listing_in(folders) if folders else run.store.listing())
    outside = [k for k in sorted(changes) if not write_scope.allowed_change(k, written)]
    say(f"Audit ({job}): {len(changes)} objects changed; {len(outside)} outside the write list.")
    if outside:
        raise Stop(f"objects changed outside the write list: {outside[:30]}")


STEPS = {"resolve": resolve, "prune": prune, "shard-prepare": shard_prepare, "shard-upload": shard_upload,
         "shard-verify": shard_verify,
         "release": release, "plan": plan, "segments": segments, "publish": publish, "bootstrap": bootstrap,
         "verify": verify, "audit": audit_step}


def cancelled(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv=None, store=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=sorted(STEPS))
    parser.add_argument("--environment", choices=sorted(HOSTS), required=True)
    parser.add_argument("--shard", default=os.environ.get("SHARD", ""))
    parser.add_argument("--state", required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--rollback-to", type=int, default=int(os.environ.get("ROLLBACK_TO") or 0))
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, cancelled)
    try:
        run = Run(args, store)
        STEPS[args.step](run)
        run.timer.report(args.step)
    except Stop as error:
        print("::error title=Stopped::" + str(error).replace("\n", "%0A"))
        say(f"**Stopped:** {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
