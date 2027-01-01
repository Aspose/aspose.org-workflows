"""The steps of a one-shard run. Run from the site checkout:

    python -I _wf/scripts/reference_shard/cli.py <step> --environment E --shard F/P --state DIR [--publish]

Release job: resolve, prune, shard-prepare, shard-verify, release.
Publish job: plan, segments, prune, publish. Also bootstrap (once), verify (read only) and audit.

--state is a folder on the runner shared by the jobs of a run. Without --publish nothing is written and nothing is
purged; the candidate files and diffs land in the state folder instead.
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import difflib
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reference_shard import audit, changes, compose, fragments, inventory, ledger, published, purge  # noqa: E402
from reference_shard import sitemap_merge, snapshot, upload, write_scope  # noqa: E402
from reference_shard.common import (CONTENT, HOSTS, Stop, active_languages, check_shard, load_config,  # noqa: E402
                                    page_key, prefix)
from reference_shard.store import WORKERS, S3Store, parallel, plain, text_of  # noqa: E402

CONFIG = Path("configs/reference.aspose.org.toml")
EVERY_PAGE = Path("all") / CONTENT          # a second checkout with every content file, for the completeness check
LLMS = Path("llms-output") / "reference.aspose.org"
SITEMAPS = Path("public-sitemap")
ADDED = Path("added-sections.json")
BUDGET = 33000
URL_WORKERS = 64
# Sitemap addresses asked for: of the changed shards after a publish, of the whole site in a deep verify. The sitemaps
# themselves are checked against storage before every publish.
PUBLISH_SAMPLE, SITEMAP_SAMPLE = 100, 500


def say(text: str) -> None:
    print(text, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text[:60000] + "\n\n")


# seconds a phase is expected to take on the runner (measured 31 December 2026), matched by the start of its name
BUDGETS = {"builds and ledger records": 15, "compose": 25, "write list and existing files": 30, "sitemap check": 50,
           "ledger commit": 10, "snapshot and upload": 30, "purge": 20, "content check": 60, "link check": 30}
SLOW = 1.5


def budget_of(name: str) -> int | None:
    return next((seconds for start, seconds in BUDGETS.items() if name.startswith(start)), None)


class Timer:
    """Seconds spent in each part of a step, printed as it happens and listed at the end."""

    def __init__(self):
        self.started = self.last = time.monotonic()
        self.parts = []

    def mark(self, name: str) -> None:
        now = time.monotonic()
        self.parts.append((name, now - self.last))
        print(f"timing: {name} {now - self.last:.1f}s", flush=True)
        budget = budget_of(name)
        if budget and now - self.last > SLOW * budget:
            print(f"::warning title=Slow phase::{name} took {now - self.last:.0f}s, expected about {budget}s", flush=True)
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
        self.store.allow(())    # only the ledger until a step names its write list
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

    def chosen(self) -> list[str]:
        """The shards this run deploys. None in a rollback and in a full run."""
        return self.load("shards.json", [self.shard] if self.shard else [])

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


# --- which shards ------

def choose(run: Run) -> None:
    """Turn the shard input (a list, "changed" or "all") into the shards this run deploys."""
    spec, released = run.shard.strip(), run.base()["shards"]
    notes = []
    if spec == "all":
        chosen = sorted(s for s in released if (CONTENT / "en" / s / "_index.md").is_file())
        notes = [f"In the ledger but not in the content: {sorted(set(released) - set(chosen))}"] \
            if set(released) - set(chosen) else []
    elif spec == "changed":
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        chosen, notes = changes.changed(released, head)
        chosen = [s for s in chosen if (CONTENT / "en" / s / "_index.md").is_file()]
    else:
        chosen = sorted({s.strip() for s in spec.split(",") if s.strip()})
    for shard in chosen:
        check_shard(shard, CONTENT)
    run.keep("shards.json", chosen)
    say(f"{len(chosen)} shards to deploy: {', '.join(chosen) or 'none, nothing to do'}."
        + "".join(f"\n- {note}" for note in notes))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"count={len(chosen)}\n")


def collect(run: Run) -> None:
    """Bring what the shards' own state folders hold to where the publish looks."""
    planned = set()
    for folder in ("releases", "family"):
        shutil.rmtree(run.state / folder, ignore_errors=True)
    for shard in run.chosen():
        source = run.state / "shards" / shard.replace("/", "--")
        release_file = source / "releases" / f"{shard.replace('/', '--')}.json"
        if not release_file.is_file():
            raise Stop(f"{shard} recorded no release")
        (run.state / "releases").mkdir(exist_ok=True)
        shutil.copyfile(release_file, run.state / "releases" / release_file.name)
        if (source / "family").is_dir():
            shutil.copytree(source / "family", run.state / "family", dirs_exist_ok=True)
        planned |= set(json.loads((source / "planned-shard.json").read_text(encoding="utf-8")))
    run.keep("planned-shard.json", sorted(planned))


# --- release job -------------------------------------------------------------------------------------------------

def resolve(run: Run) -> None:
    family, platform = check_shard(run.shard, CONTENT)
    (run.state / "listing-shard.json").unlink(missing_ok=True)       # left by an earlier attempt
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
    # other platforms first published by this same run are listed too
    keep |= {(lang, *s.split("/")) for lang in langs for s in run.chosen() if s not in releases}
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


def built_files() -> list[str]:
    public = Path("public")
    return [p.relative_to(public).as_posix() for p in public.rglob("*") if p.is_file()]


def shared_files(run: Run, keys: list[str]) -> dict[str, str]:
    """{key: storage checksum} of those built files outside a job's own names that storage already has."""
    found = inventory.existing(run.store, keys, inventory.shared(run.store))
    if run.publish:
        inventory.save_shared(run.store, found)
    return found


def scope(run: Run, job: str, listing: dict[str, str], families: set[str] = frozenset()) -> list[str]:
    """Reduce public/ to the files this job may write. listing: what storage has of the files that depend on it."""
    public = Path("public")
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
    keys, langs = built_files(), run.languages()
    folders = upload.folders(keys, run.shard, langs)
    run.keep("folders-shard.json", folders)
    rules, uploader = upload.matchers(CONFIG), os.environ.get("UPLOADER") or "own"
    held = inventory.shard_keys(run.store, run.shard, rules) if uploader == "own" else None
    if held is None:    # first release of the shard, an interrupted run, or a full run since: storage must say
        listing = run.store.listing_in(folders)
        run.keep("listing-shard.json", listing)
        run.timer.mark(f"listing {len(folders)} folders")
    else:
        listing = shared_files(run, [k for k in keys if not write_scope.in_shard(k, run.shard, langs)])
        run.timer.mark("inventory")
    write = scope(run, "shard", listing)
    if page_key("en", run.shard) not in write:
        raise Stop("the build has no platform page for this shard")
    hashes = dict(zip(write, parallel(lambda k: inventory.content_hash((public / k).read_bytes()), write)))
    run.keep("hashes-shard.json", hashes)
    if uploader == "all":
        send = write
    elif held is None:
        send = upload.differing(public, write, listing, rules)
    else:   # in the shard: what the inventory does not hold with this content. Shared files: only new ones are listed
        send = [k for k in write
                if (held.get(k) != hashes[k] if write_scope.in_shard(k, run.shard, langs) else k not in listing)]
    run.keep("send-shard.json", send)
    run.keep("held-shard.json", held or {})
    run.timer.mark(f"comparing {len(write)} files")
    say(f"{len(send)} of {len(write)} files differ from storage"
        + (" (by the shard's inventory)." if held is not None else " (by listing its folders)."))
    if run.publish:
        inventory.mark_dirty(run.store, run.shard)


def shard_upload(run: Run) -> None:
    """Send the files that differ from storage."""
    if not run.publish:
        return
    keys = run.load("send-shard.json")
    run.store.allow(keys)
    confirmed: list[str] = []
    sent = upload.upload(run.store, Path("public"), keys, {}, upload.matchers(CONFIG), confirmed)
    run.keep("confirmed-shard.json", sorted(confirmed))
    say(f"Uploaded {len(sent)} files; storage confirmed the checksum of {len(confirmed)}.")


def shard_verify(run: Run) -> None:
    """What was sent is in storage with the same content and the platform page answers in each language."""
    if not run.publish:
        return
    public, rules = Path("public"), upload.matchers(CONFIG)
    keys, send = run.load("planned-shard.json"), run.load("send-shard.json")
    folders = run.load("folders-shard.json")

    def differs(key):
        data = run.store.get(key)
        return data is None or plain(data) != plain((public / key).read_bytes())

    # What the upload confirmed needs no second question. For the rest a matching checksum settles it; anything else
    # (hugo deploy compresses differently) is read and compared.
    ask = sorted(set(send) - set(run.load("confirmed-shard.json", [])))
    if len(ask) > len(folders):         # listing the folders takes fewer requests than asking file by file
        existing = run.store.listing_in(folders)
    else:
        existing = inventory.existing(run.store, ask, {})
    unsure = upload.differing(public, ask, existing, rules)
    run.timer.mark(f"checksums of {len(ask)} of {len(send)} files, {len(unsure)} to read")
    wrong = [key for key, bad in zip(unsure, parallel(differs, unsure)) if bad]
    if wrong:
        raise Stop(f"{len(wrong)} files did not arrive: {wrong[:10]}")
    pages = [f"{HOSTS[run.environment]}/{prefix(l)}{run.shard}/" for l in run.languages()
             if page_key(l, run.shard) in keys]
    purge.purge(purge.targets(run.environment, [], run.shard, run.languages()))
    check_urls(pages)
    inventory.save_shard(run.store, run.shard, rules, run.load("held-shard.json") | run.load("hashes-shard.json"))
    say(f"Shard verified: {len(keys)} files, {len(send)} of them sent; {len(pages)} platform pages answer 200.")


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
    record["pages"] = {key: inventory.content_hash((public / key).read_bytes()) for key in keys}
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
    run.timer.mark("ledger")
    added = published.complete_sections(CONTENT, EVERY_PAGE, run.languages())
    ADDED.write_text(json.dumps(added), encoding="utf-8")   # in the workspace, which every checkout cleans
    say(f"Added {len(added)} pages of folders that have no index page, for the sitemap build.")
    run.keep("base.json", base)
    run.keep("changed.json", sorted(changed))
    run.timer.mark(f"index pages for {len(added)} files")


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
    """Does the CDN hand out this content? Asked compressed, as browsers ask."""
    url, content = item
    request = urllib.request.Request(url, headers={"User-Agent": "aspose-shard-check", "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return plain(response.read()) == plain(content)
    except (OSError, EOFError, http.client.HTTPException):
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


def sitemap_addresses(composed: dict[str, str]) -> list[str]:
    return [u for key, text in composed.items() if key.endswith("/sitemap.xml")
            for u in re.findall(r"<loc>([^<]+)</loc>", text)]


def publish_addresses(environment: str, composed: dict[str, str], new_home: dict[str, str],
                      old_home: dict[str, str], changed: set[str], langs: list[str]) -> list[str]:
    """What this publish could have broken: home links that are new or lead into a changed shard or its family, and
    a sample of the changed shards' sitemap entries. Every other home link was asked for when it was published."""
    host = HOSTS[environment]
    shards = tuple(f"/{prefix(l)}{s}/" for l in langs for s in changed)
    families = {f"/{prefix(l)}{s.split('/')[0]}/" for l in langs for s in changed}
    wanted = set()
    for lang, html in new_home.items():
        before = published.links(old_home.get(lang) or "", environment)
        wanted |= {p for p in published.links(html, environment)
                   if p not in before or p in families or (shards and p.startswith(shards))}
    entries = [u for u in sitemap_addresses(composed) if shards and u.startswith(tuple(host + s for s in shards))]
    return sorted({host + p for p in wanted} | set(random.sample(entries, min(PUBLISH_SAMPLE, len(entries)))))


def check_content(run: Run, contents: dict[str, bytes]) -> None:
    """Does the CDN serve what was written? Compared with the content this run holds, so storage is not read."""
    host = HOSTS[run.environment]
    items = [(host + "/" + (key[: -len("index.html")] if key.endswith("index.html") else key), data)
             for key, data in contents.items()]
    key_of = {url: key for (url, _), key in zip(items, contents)}

    def purge_again(stale):
        for url, _ in stale:
            say(f"Still stale, purging again: {url} ({cache_state(url)})")
        purge.purge(purge.targets(run.environment, [key_of[url] for url, _ in stale]))

    retry(items, serves, "still serve other content after the purge", again=purge_again)


def recorded(site: dict, records: dict) -> set[str]:
    """Page keys that published releases name. They were checked when published and nothing is ever deleted."""
    found = set()
    for record in [site, *records.values()]:
        for entries in record["sitemap"].values():
            found |= {sitemap_merge.key_of(loc) for loc in entries}
        found |= set(record.get("pages", {}))
    return found


class Exists:
    """Is there an object for this key? Known keys first, storage for the others, asked once."""

    def __init__(self, store, known: set[str]):
        self.store, self.known, self.asked = store, known, {}

    def prefetch(self, keys) -> None:
        unknown = sorted(k for k in set(keys) if k not in self.known and k not in self.asked)
        found = parallel(lambda k: self.store.head(k) is not None, unknown, inventory.WORKERS)
        self.asked.update(zip(unknown, found))

    def __call__(self, key: str) -> bool:
        if key in self.known:
            return True
        if key not in self.asked:
            self.asked[key] = self.store.head(key) is not None
        return self.asked[key]


def check_sitemaps(run: Run, files: dict[str, str], releases: dict, exists, linked: dict[str, set[str]]) -> None:
    """The composed sitemaps against the content files and storage, independently of the composer."""
    known = known_shards(EVERY_PAGE)
    families = {s.split("/")[0] for s in releases}
    hidden_families = {s.split("/")[0] for s in known} - families
    langs = run.languages()
    for lang in langs:
        if f"{lang}/sitemap.xml" not in files:
            raise Stop(f"no sitemap would be published for {lang}")

    # Every content file of every language is read: one process per language. Then one batch of questions to storage.
    started = time.monotonic()
    cache = run.state.parent / "expected-keys"
    with futures.ProcessPoolExecutor(min(len(langs), os.cpu_count() or 1)) as pool:
        wanted = dict(zip(langs, pool.map(sitemap_merge.cached_keys, [EVERY_PAGE] * len(langs), langs,
                                          [cache] * len(langs))))
    read = time.monotonic()
    ask = set().union(*wanted.values())
    for lang in langs:
        entries = sitemap_merge.parse(files[f"{lang}/sitemap.xml"], f"merged {lang}/sitemap.xml")[1]
        ask |= {sitemap_merge.key_of(loc) for loc in entries}
    exists.prefetch(ask)
    print(f"timing: in the sitemap check, reading content {read - started:.1f}s, asking storage "
          f"{time.monotonic() - read:.1f}s about {len(exists.asked)} keys", flush=True)

    reports = []
    for lang in langs:
        key = f"{lang}/sitemap.xml"

        def listed(page, lang=lang):
            """A page that is expected in the sitemap: it exists and belongs to nothing unpublished."""
            path = page[len(prefix(lang)):] if page.startswith(prefix(lang)) else page
            parts = path.split("/")[:-1]
            shard = "/".join(parts[:2])
            if (shard in known and shard not in releases) or (parts and parts[0] in hidden_families):
                return False
            return exists(page)

        platforms = {s for s in releases if f"/{prefix(lang)}{s}/" in linked.get(lang, set())}
        counts = sitemap_merge.verify(lang, run.environment, files[key], EVERY_PAGE, run.chosen(), listed,
                                      {"added": [], "updated": [], "removed_outside": []}, platforms, wanted[lang])
        reports.append(f"| {lang} | {counts['listed']} | {counts['in_content_not_deployed']} |")
    say("Sitemap check passed.\n\n| lang | listed | not deployed |\n|---|---|---|\n" + "\n".join(reports))


def settled(key: str, content: bytes, etag: str | None, published_files: dict) -> bool:
    """Does the storage checksum alone show that the object holds this content? Either the stored bytes are the content
    itself, or the object is still what the last publish wrote and that publish had the same content."""
    return etag in (hashlib.md5(content).hexdigest(), hashlib.md5(upload.gzipped(content)).hexdigest()) \
        or published_files.get(key) == {"plain": hashlib.sha256(content).hexdigest(), "etag": etag}


def same_as_live(key: str, content: bytes, etag: str | None, published_files: dict) -> bool | None:
    """Would publishing leave the object as it is? None: only its bytes can say."""
    if upload.is_sitemap(key):      # never downloaded: it is left alone only if stored compressed with this content
        return etag == hashlib.md5(upload.gzipped(content)).hexdigest()
    if settled(key, content, etag, published_files):
        return True
    if etag is None or published_files.get(key, {}).get("etag") == etag:     # new, or published with other content
        return False
    return None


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
    chosen = [] if rollback else run.chosen()
    missing = [s for s in chosen if s not in new]
    if missing:
        raise Stop(f"the state folder holds no release for {missing}")
    records = run.ledger.get_many({s: e["release"] for s, e in releases.items() if s not in new})
    for shard, value in new.items():
        records[shard] = value["record"]
        releases[shard] = {"release": value["release"], "commit": value["commit"]}

    run.timer.mark("builds and ledger records")
    composed = compose.compose(site, records, run.environment, {s: e["commit"] for s, e in releases.items()})
    run.timer.mark("compose")
    # A full run's shard jobs have uploaded their family pages already; rebuilt here they would lose their sidebar.
    # A rollback rewrites a family page only where the family gains or loses a platform, for the same reason.
    rewritten = set(base["shards"]) ^ set(releases) if rollback else changed if chosen else set()
    families = {s.split("/")[0] for s in rewritten}
    if chosen:
        for path in (run.state / "family").rglob("index.html"):
            destination = public / path.relative_to(run.state / "family")
            if destination.is_file():
                shutil.copyfile(path, destination)
    others = [k for k in built_files() if not write_scope.in_home(k, families, langs)]
    write_home = scope(run, "home", shared_files(run, others), families)
    listing = inventory.existing(run.store, sorted(set(composed) | set(write_home)), {})
    planned = set(run.load("planned-shard.json", [])) | set(write_home) | set(composed)
    before = run.ledger.get_many({s: e["release"] for s, e in base["shards"].items()})
    exists = Exists(run.store, planned | recorded(run.ledger.get(ledger.SITE, base["site"]), before))
    run.timer.mark("write list and existing files")

    new_home, old_home, base_tags = {}, {}, {}
    home_keys = [page_key(lang, "") for lang in langs]
    for lang, key, meta, text in zip(langs, home_keys, parallel(run.store.head, home_keys),
                                     parallel(lambda k: text_of(run.store, k), home_keys)):
        old_home[lang], base_tags[key] = text, meta["ETag"] if meta else None
        if (public / key).is_file():
            new_home[lang] = (public / key).read_text(encoding="utf-8")
    gone = set(base["shards"]) - set(releases)
    run.timer.mark("home pages")
    report = published.gate_home(new_home, old_home, exists, run.environment, chosen,
                                 may_remove=gone)
    say("Home gate passed.\n" + "\n".join(
        f"- {lang}: added {r['added']}, removed {r['removed']}" for lang, r in report.items()
        if r["added"] or r["removed"]))
    run.timer.mark("home gate")
    check_sitemaps(run, composed, releases, exists,
                   {lang: published.links(html, run.environment) for lang, html in new_home.items()})

    run.timer.mark("sitemap check")
    files = {key: text.encode("utf-8") for key, text in composed.items()}
    files |= {key: (public / key).read_bytes() for key in write_home}
    # Recorded checksums say what differs. A file is downloaded only if they cannot, or to show a dry run's diff.
    known, digest = run.ledger.published(), {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    verdicts = dict(zip(files, parallel(lambda k: same_as_live(k, files[k], listing.get(k), known), list(files))))
    unsure = [key for key, same in verdicts.items() if same is None]
    wanted = [] if run.publish else [k for k, same in verdicts.items()
                                     if same is False and k in listing and not upload.is_sitemap(k)]
    live = dict(zip(unsure + wanted, parallel(run.store.get, unsure + wanted)))
    run.timer.mark(f"downloading {len(live)} of {len(files)} files to compare")
    differing = {key: files[key] for key, same in verdicts.items()
                 if same is False or (same is None and (live[key] is None or plain(live[key]) != plain(files[key])))}
    for key, data in differing.items():
        run.candidate(key, plain(data))
        if live.get(key) is not None and not upload.is_sitemap(key):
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
    run.store.allow(differing)
    written = snapshot.publish(run.store, differing, base_tags, folder, upload.matchers(CONFIG))
    run.timer.mark(f"snapshot and upload of {len(written)} files")
    try:
        purge.purge(purge.targets(run.environment, list(written)))
        run.timer.mark("purge")
        check_content(run, {key: files[key] for key in written})
        run.timer.mark("content check")
        addresses = publish_addresses(run.environment, composed, new_home, old_home, changed, langs)
        check_urls(addresses)
    except BaseException:
        snapshot.restore(run.store, folder)
        purge.purge(purge.targets(run.environment, list(written)))
        raise
    run.timer.mark("link check")
    note(listing | written)
    say(f"Published {len(written)} files; content checked through the CDN; {len(addresses)} addresses answer 200.")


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
    # Download only what the storage checksum cannot settle: the large sitemaps rarely finish on a slow link.
    stored, last = inventory.existing(run.store, list(composed), {}), run.ledger.published()
    unsure = [n for n, text in composed.items() if not settled(n, text.encode("utf-8"), stored.get(n), last)]
    live = {n: t for n, t in zip(unsure, parallel(lambda n: text_of(run.store, n), unsure)) if t is not None}
    run.timer.mark(f"reading {len(unsure)} of {len(composed)} files")
    drift = differences({n: composed[n] for n in unsure}, live)
    missing = [s for s in records if run.store.head(page_key("en", s)) is None]
    if drift or missing:
        raise Stop(f"ledger version {state['number']} and live disagree. Pages missing: {missing}.\n"
                   + "\n".join(drift[:40]))
    say(f"Ledger version {state['number']} agrees with the live files ({len(records)} shards).")
    if run.args.deep:
        deep_verify(run, site, records, composed)


def deep_verify(run: Run, site: dict, records: dict, composed: dict[str, str]) -> None:
    """Every page the ledger or an inventory names is in storage (lists the whole bucket), and every link of every
    home page answers through the CDN, with a sample of the sitemaps."""
    listing = run.store.listing()
    run.timer.mark(f"listing {len(listing)} objects")
    named = recorded(site, records)
    rules = upload.matchers(CONFIG)
    for held in parallel(lambda shard: inventory.shard_keys(run.store, shard, rules), sorted(records)):
        named |= set(held or {})
    absent = sorted(named - set(listing))
    if absent:
        raise Stop(f"{len(absent)} recorded files are not in storage (a full run repairs them): {absent[:30]}")
    say(f"Deep verify: all {len(named)} recorded files are in storage.")
    pages = parallel(lambda lang: text_of(run.store, page_key(lang, "")) or "", run.languages())
    host, entries = HOSTS[run.environment], sitemap_addresses(composed)
    addresses = sorted({host + p for html in pages for p in published.links(html, run.environment)}
                       | set(random.sample(entries, min(SITEMAP_SAMPLE, len(entries)))))
    check_urls(addresses)
    say(f"Deep verify: all {len(addresses)} home links and sampled sitemap addresses answer 200.")


def leftover(run: Run) -> None:
    """Read only: live page addresses (lists the whole bucket) that no release, composed file or shard inventory
    names -- for a one-off report kept beside the plan, not the repo. Nothing here is deleted."""
    state = run.base()
    site, records, commits = run.ledger.records(state)
    composed = compose.compose(site, records, run.environment, commits)
    rules = upload.matchers(CONFIG)
    named = recorded(site, records) | set(composed)
    for held in parallel(lambda shard: inventory.shard_keys(run.store, shard, rules), sorted(records)):
        named |= set(held or {})
    listing = run.store.listing()
    run.timer.mark(f"listing {len(listing)} objects")
    extra = sorted(k for k in listing if k.endswith("index.html") and k not in named)
    say(f"{len(extra)} page addresses in storage have no ledger source:\n" + "\n".join(extra))


def drill(run: Run) -> None:
    """Staging only: keep a copy of every global file, put each back, and see that nothing about it changed."""
    if run.environment != "staging":
        raise Stop("the restore drill runs on staging only")
    state = run.base()
    site, records, commits = run.ledger.records(state)
    keys = sorted({*compose.compose(site, records, run.environment, commits), page_key("en", "")})

    def look(key):
        meta = run.store.head(key)
        if meta is None:
            return None
        if "-" in meta["ETag"]:     # uploaded in parts: a copy has another kind of checksum
            meta = dict(meta, ETag="")
        return meta, run.store.public_read(key)

    before = dict(zip(keys, parallel(look, keys)))
    run.store.allow(keys)
    folder = run.state / "drill"
    kept = snapshot.save(run.store, keys, folder)
    run.timer.mark("keeping copies")
    restored = snapshot.restore(run.store, folder)
    run.timer.mark("restore")
    after = dict(zip(keys, parallel(look, keys)))
    for key in keys:
        if before[key] and "" == before[key][0]["ETag"]:
            after[key] = (dict(after[key][0], ETag=""), after[key][1])
    changed = [k for k in keys if before[k] != after[k]]
    public = [k for k, entry in kept.items() if entry and run.store.public_read(entry["copy"])]
    if changed or public:
        raise Stop(f"restore drill failed. Changed: {changed[:20]}. Copies readable by everyone: {public[:20]}")
    say(f"Restore drill passed: {len(restored)} files kept and put back with the same content, headers and access; "
        "the copies are private.")


def invalidate(run: Run) -> None:
    """A full run writes pages without the inventories knowing: void them all."""
    inventory.invalidate(run.store, os.environ.get("GITHUB_RUN_ID", "manual"))
    say("Inventories voided: the next one-shard run of each shard compares with storage.")


def audit_step(run: Run) -> None:
    """After hugo deploy, or a failed shard job that listed its folders: nothing outside the write list changed.
    Writes by these scripts need no audit: the store refuses any key that is not on the list."""
    listing = run.load("listing-shard.json", {})
    if not listing:
        say("No folder listing to compare: writes outside the write list are refused before they happen.")
        return
    written = set(run.load("planned-shard.json", [])) if run.publish else set()
    changes = audit.changes(listing, run.store.listing_in(run.load("folders-shard.json")))
    outside = [k for k in sorted(changes) if not write_scope.allowed_change(k, written)]
    say(f"Audit: {len(changes)} objects changed; {len(outside)} outside the write list.")
    if outside:
        raise Stop(f"objects changed outside the write list: {outside[:30]}")


STEPS = {"choose": choose, "collect": collect, "resolve": resolve, "prune": prune, "shard-prepare": shard_prepare, "shard-upload": shard_upload,
         "shard-verify": shard_verify,
         "release": release, "plan": plan, "segments": segments, "publish": publish, "bootstrap": bootstrap,
         "verify": verify, "drill": drill, "audit": audit_step, "invalidate": invalidate, "leftover": leftover}


def cancelled(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv=None, store=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=sorted(STEPS))
    parser.add_argument("--environment", choices=sorted(HOSTS), required=True)
    parser.add_argument("--shard", default=os.environ.get("SHARD", ""))
    parser.add_argument("--state", required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--deep", action="store_true")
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
