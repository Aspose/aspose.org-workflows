"""The steps of a one-shard run. Run from the site checkout:

    python -I _wf/scripts/reference_shard/cli.py <step> --environment E --shard F/P --state DIR [--publish]

--state is a folder passed from job to job: what was listed, written and saved. Without --publish nothing is written
and nothing is purged; the candidate files and a report land in the state folder instead.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import random
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reference_shard import audit, llms_merge, published, purge, sitemap_merge, snapshot, write_scope  # noqa: E402
from reference_shard.common import (CONTENT, HOSTS, Stop, active_languages, check_shard, load_config,  # noqa: E402
                                    marker_key, page_key, prefix)
from reference_shard.store import S3Store, parallel, plain, text_of  # noqa: E402

CONFIG = Path("configs/reference.aspose.org.toml")
BUDGET = 33000


def say(text: str) -> None:
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text[:60000] + "\n\n")


class Run:
    def __init__(self, args, store=None):
        self.args = args
        self.environment, self.shard, self.publish = args.environment, args.shard, args.publish
        self.state = Path(args.state)
        self.state.mkdir(parents=True, exist_ok=True)
        self.store = store or S3Store(args.environment)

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

    def planned(self) -> set[str]:
        """Keys this run has written, or (in a dry run) would write."""
        return set(self.load("planned-shard.json", [])) | set(self.load("planned-home.json", []))

    def exists(self, listing):
        planned = self.planned()
        return lambda key: key in listing or key in planned

    def candidate(self, name: str, data: bytes) -> None:
        path = self.state / "candidates" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def purge(self, keys: list[str], shard: str = "") -> None:
        if self.publish:
            purge.purge(purge.targets(self.environment, keys, shard, self.languages()))


# --- resolve -----------------------------------------------------------------------------------------------------

def resolve(run: Run) -> None:
    family, platform = check_shard(run.shard, CONTENT)
    pages = sum(1 for p in (CONTENT / "en" / family / platform).rglob("*.md") if p.name != "_index.md")
    rendered = pages * len(run.languages())
    if rendered > BUDGET:
        raise Stop(f"{run.shard} would render {rendered} pages, over the budget of {BUDGET}")
    listing = run.store.listing()
    if "index.html" not in listing:
        raise Stop("storage has no home page: wrong bucket or credentials")
    run.keep("listing-start.json", listing)
    say(f"`{run.shard}`: {pages} English pages; {len(listing)} objects in storage; "
        f"{'PUBLISH' if run.publish else 'dry run, nothing will be written'}.")


# --- shard and home ----------------------------------------------------------------------------------------------

def prune(run: Run) -> None:
    langs = run.languages()
    keep = published.published(run.store, CONTENT, langs, run.environment, run.shard)
    removed = published.prune(CONTENT, langs, keep)
    run.keep("published.json", sorted(f"{f}/{p}" for lang, f, p in keep if lang == "en"))
    say(f"{len(keep)} language/platform pages published. Left out of this build: {len(removed)} folders.\n"
        + ", ".join(sorted({r.split('/', 1)[1] for r in removed})))


def scope(run: Run, job: str) -> list[str]:
    """Reduce public/ to the files this job may write."""
    public = Path("public")
    listing = run.load("listing-start.json")
    write, skipped = write_scope.split(public, job, run.shard, listing, run.languages())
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
    source = Path("llms-output") / "reference.aspose.org"
    copies = [source / f"{run.shard}.md", source / f"{run.shard}.txt",
              *sorted(p for p in (source / family / platform).rglob("*") if p.is_file())]
    if not (source / family / platform / "llms.txt").is_file():
        raise Stop("the LLM generator produced no llms.txt for this shard")
    for path in copies:
        if path.is_file():
            target = public / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    write = scope(run, "shard")
    if page_key("en", run.shard) not in write:
        raise Stop("the build has no platform page for this shard")


def marker(run: Run) -> None:
    if run.publish:
        run.store.put_raw(marker_key(run.shard), b"incomplete", {"ContentType": "text/plain"}, False)


def shard_verify(run: Run) -> None:
    """Every built file is in storage with the same content and the platform page answers in each language."""
    if not run.publish:
        return
    public = Path("public")
    keys = run.load("planned-shard.json")

    def differs(key):
        data = run.store.get(key)
        return data is None or plain(data) != plain((public / key).read_bytes())

    wrong = [key for key, bad in zip(keys, parallel(differs, keys)) if bad]
    if wrong:
        raise Stop(f"{len(wrong)} files did not arrive: {wrong[:10]}")
    pages = [f"{HOSTS[run.environment]}/{prefix(l)}{run.shard}/" for l in run.languages()
             if page_key(l, run.shard) in keys]
    run.purge([], run.shard)
    check_urls(pages)
    run.store.put_raw(marker_key(run.shard), b"complete", {"ContentType": "text/plain"}, False)
    say(f"Shard verified: {len(keys)} files in storage, {len(pages)} platform pages answer 200.")


def status(url: str) -> int | str:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "aspose-shard-check"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError as error:
        return type(error).__name__


def check_urls(urls: list[str]) -> None:
    pending = list(urls)
    for attempt in (1, 2, 3, 4):
        results = parallel(status, pending)
        failed = [(u, s) for u, s in zip(pending, results) if s != 200]
        if not failed:
            return
        pending = [u for u, _ in failed]
        time.sleep(attempt * 20)
    raise Stop(f"{len(failed)} addresses do not answer 200: {failed[:10]}")


def home(run: Run) -> None:
    """Check the new home pages and upload only the listed files."""
    write = scope(run, "home")
    langs, public = run.languages(), Path("public")
    new, old, base = {}, {}, {}
    for lang in langs:
        key = page_key(lang, "")
        meta = run.store.head(key)
        old[lang], base[key] = text_of(run.store, key), meta["ETag"] if meta else None
        if (public / key).is_file():
            new[lang] = (public / key).read_text(encoding="utf-8")
            run.candidate(key, (public / key).read_bytes())
    listing = run.load("listing-start.json")
    planned = run.planned()

    def exists(key):
        return key in planned or key in listing or run.store.head(key) is not None

    report = published.gate_home(new, old, exists, run.environment, run.shard)
    run.keep("home-links.json", {lang: sorted(published.links(html, run.environment)) for lang, html in new.items()})
    say("Home gate passed.\n" + "\n".join(
        f"- {lang}: added {r['added']}, removed {r['removed']}" for lang, r in report.items()
        if r["added"] or r["removed"]))
    if run.publish:
        files = {key: (public / key).read_bytes() for key in write}
        changed = snapshot.publish(run.store, files, listing, base, run.state / "snapshot-home")
        run.keep("written-home.json", changed)
        run.purge(changed)
        check_urls([HOSTS[run.environment] + path for path in
                    sorted({p for html in new.values() for p in published.links(html, run.environment)})])
        say(f"Home published: {len(changed)} files; every link on every home page answers 200.")


# --- sitemap -----------------------------------------------------------------------------------------------------

def sitemap(run: Run) -> None:
    langs, public = run.languages(), Path("public")
    listing = run.store.listing()
    exists = run.exists(listing)
    home_links = run.load("home-links.json")
    platforms = set(run.load("published.json"))
    files, base, changed, reports = {}, {}, [], {}
    for lang in [*langs, ""]:
        key = f"{lang}/sitemap.xml" if lang else "sitemap.xml"
        meta = run.store.head(key)
        if meta is None:
            raise Stop(f"there is no live {key} to merge into")
        base[key] = meta["ETag"]
    index = text_of(run.store, "sitemap.xml")
    for lang in langs:
        key = f"{lang}/sitemap.xml"
        live = text_of(run.store, key)
        fresh = (public / key).read_text(encoding="utf-8")
        merged, report = sitemap_merge.merge(live, fresh, lang, run.shard, exists)
        linked = {p for p in platforms
                  if f"/{prefix(lang)}{p}/" in home_links.get(lang, [])}
        counts = sitemap_merge.verify(lang, run.environment, merged, CONTENT, run.shard, exists, report, linked)
        reports[lang] = dict(counts, **{name: len(value) for name, value in report.items()},
                             added_outside_urls=report["added_outside"][:50],
                             removed_outside_urls=report["removed_outside"])
        if merged != live:
            changed.append(lang)
            files[key] = merged.encode("utf-8")
            run.candidate(key, files[key])
    merged_index = sitemap_merge.merge_index(index, (public / "sitemap.xml").read_text(encoding="utf-8"), changed, langs)
    if merged_index != index:
        files["sitemap.xml"] = merged_index.encode("utf-8")
        run.candidate("sitemap.xml", files["sitemap.xml"])
    run.keep("sitemap-report.json", reports)
    say("Sitemap check passed.\n\n| lang | listed | added | removed | added outside shard | not deployed |\n"
        "|---|---|---|---|---|---|\n" + "\n".join(
            f"| {l} | {r['listed']} | {r['added']} | {r['removed']} | {r['added_outside']} |"
            f" {r['in_content_not_deployed']} |" for l, r in reports.items()))
    if run.publish and files:
        written = snapshot.publish(run.store, files, listing, base, run.state / "snapshot-sitemap")
        run.keep("written-sitemap.json", written)
        run.purge(written)
        try:
            urls = []
            for key, data in files.items():
                if key != "sitemap.xml":
                    _, entries, _ = sitemap_merge.parse(data.decode("utf-8"), key)
                    lang = key.split("/")[0]
                    new = [u for u in entries if sitemap_merge.in_scope(u, lang, run.shard)]
                    sections = [u for u in entries if sitemap_merge.path_of(u).count("/") <= 1]
                    urls += new + sections
            every = [u for data in files.values() for u in re.findall(r"<loc>([^<]+)</loc>", data.decode("utf-8"))
                     if not u.endswith(".xml")]
            check_urls(sorted(set(urls + random.sample(every, min(2000, len(every))))))
        except Stop:
            snapshot.restore(run.store, run.state / "snapshot-sitemap")
            run.purge(written)
            raise
    say(f"Sitemap: {len(files)} files {'published' if run.publish else 'would change'}.")


# --- llms --------------------------------------------------------------------------------------------------------

def llms(run: Run) -> None:
    family = run.shard.split("/")[0]
    source = Path("llms-output") / "reference.aspose.org"
    platforms = set(run.load("published.json"))
    known = {f"{p.parent.parent.name}/{p.parent.name}" for p in (CONTENT / "en").glob("*/*/_index.md")}
    pub = llms_merge.Published(platforms, known, run.shard, run.environment)
    listing = run.store.listing()
    commit = os.environ.get("CONTENT_SHA", "unknown")

    def new(name):
        return (source / name).read_text(encoding="utf-8")

    files, base = {}, {}
    def current(key):
        meta = run.store.head(key)
        base[key] = meta["ETag"] if meta else None
        return text_of(run.store, key)

    for key, merge in (("llms-full.txt", llms_merge.merge_full), ("llms.txt", llms_merge.merge_root),
                       (f"{family}/llms.txt", llms_merge.merge_family), ("llms-manifest.json", None)):
        live = current(key)
        if live is None and key == f"{family}/llms.txt":
            files[key] = llms_merge.filter_lines(new(key), pub).encode("utf-8")
            continue
        if live is None:
            raise Stop(f"there is no live {key} to merge into")
        if merge is None:
            text = llms_merge.merge_manifest(live, new(key), pub, commit)
        else:
            text = merge(live, new(key), pub)
        if key == "llms-full.txt":
            llms_merge.check(live, text, pub)
        if text != live:
            files[key] = text.encode("utf-8")
            diff = difflib.unified_diff(live.splitlines(), text.splitlines(), "live", "new", lineterm="", n=1)
            run.candidate(f"{key}.diff", "\n".join(list(diff)[:5000]).encode("utf-8"))
    for name in (f"{family}.md", f"{family}.txt", "index.md", "index.txt"):
        if (source / name).is_file():
            current(name)
            files[name] = llms_merge.filter_lines(new(name), pub).encode("utf-8")
    for key, data in files.items():
        run.candidate(key, data)
    exists = run.exists(listing)
    root = files.get("llms.txt", b"").decode("utf-8") or text_of(run.store, "llms.txt")
    broken = [u for u in re.findall(r"\]\((%s/[^)]+\.(?:txt|md))\)" % re.escape(HOSTS[run.environment]), root)
              if u[len(HOSTS[run.environment]) + 1:] not in files and not exists(u[len(HOSTS[run.environment]) + 1:])]
    if broken:
        raise Stop(f"llms.txt would link to missing files: {broken[:10]}")
    if run.publish:
        written = snapshot.publish(run.store, files, listing, base, run.state / "snapshot-llms")
        run.keep("written-llms.json", written)
        run.purge(written)
        say(f"LLM files published: {written}")
    else:
        say(f"LLM files that would change: {sorted(files)}")


# --- audit and restore -------------------------------------------------------------------------------------------

def audit_step(run: Run) -> None:
    written = set()
    if run.publish:
        written |= set(run.load("planned-shard.json", []))
        for job in ("home", "sitemap", "llms"):
            written |= set(run.load(f"written-{job}.json", []))
    changes = audit.changes(run.load("listing-start.json"), run.store.listing())
    outside = [key for key in sorted(changes) if not write_scope.allowed_change(key, written, run.shard)]
    say(f"Audit: {len(changes)} objects changed during the run; {len(outside)} outside the write list.")
    if outside:
        raise Stop(f"objects changed outside the write list: {outside[:30]}")


def restore(run: Run) -> None:
    folders = sorted(p for p in run.state.rglob("manifest.json") if p.parent.name.startswith("snapshot-"))
    if not folders:
        raise Stop("no saved files in that run")
    for manifest in folders:
        keys = snapshot.restore(run.store, manifest.parent)
        purge.purge(purge.targets(run.environment, keys))
        say(f"Restored {len(keys)} files from {manifest.parent.name}.")


STEPS = {"resolve": resolve, "prune": prune, "shard-prepare": shard_prepare, "marker": marker,
         "shard-verify": shard_verify, "home": home, "sitemap": sitemap, "llms": llms, "audit": audit_step,
         "restore": restore}


def main(argv=None, store=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=sorted(STEPS))
    parser.add_argument("--environment", choices=sorted(HOSTS), required=True)
    parser.add_argument("--shard", default=os.environ.get("SHARD", ""))
    parser.add_argument("--state", required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args(argv)
    try:
        STEPS[args.step](Run(args, store))
    except Stop as error:
        print("::error title=Stopped::" + str(error).replace("\n", "%0A"))
        say(f"**Stopped:** {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
