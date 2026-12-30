"""Which shards to deploy: a list, everything the ledger holds, or those whose content changed since their release."""
from __future__ import annotations

import re
import subprocess

from .common import Stop

CONTENT = "content/reference.aspose.org"
# Files that shape every shard's pages or LLM text. A change here is reported, not acted on: it means every shard,
# which is a long run that someone has to ask for (shard=all).
SHARED = ["layouts", "themes/docs", "assets", "i18n", "configs/reference.aspose.org.toml",
          "scripts/generator/llms-generator.py", "scripts/generator/mapping.json", "data/families*", "data/family*",
          "data/platforms*", "data/products.json", "data/icons*", "data/package_registry*"]


def diff(old: str, new: str) -> list[str]:
    """Files that differ between two commits, under the paths that matter here."""
    result = subprocess.run(["git", "diff", "--name-only", "--no-renames", old, new, "--", CONTENT, *SHARED],
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise Stop(f"cannot compare {old} with {new}: {result.stderr.strip()[:300]}")
    return result.stdout.splitlines()


def changed(released: dict[str, dict], head: str, difference=diff) -> tuple[list[str], list[str]]:
    """(shards to deploy, things to tell the person) since the commit each shard was released from."""
    by_commit, unknown = {}, []
    for shard, entry in sorted(released.items()):
        if re.fullmatch(r"[0-9a-f]{40}", entry.get("commit", "")):
            by_commit.setdefault(entry["commit"], []).append(shard)
        else:
            unknown.append(shard)
    chosen, shared, rest = set(), set(), set()
    for commit, shards in by_commit.items():
        files = difference(commit, head)
        shared |= {f for f in files if not f.startswith(CONTENT + "/")}
        for name in (f for f in files if f.startswith(CONTENT + "/")):
            path = name.split("/", 3)[3] if name.count("/") >= 3 else ""      # without the language
            hit = [s for s in shards
                   if path.startswith(s + "/") or path == s + ".md"
                   or re.fullmatch(re.escape(s.split("/")[0]) + r"/_index[^/]*\.md", path)]
            chosen |= set(hit)
            # a file of no released platform: the front page of the site, or a platform that is not published
            if not hit and not any(path.startswith(s + "/") for s in released):
                rest.add(name)
    notes = []
    if shared:
        notes.append(f"{len(shared)} shared files changed. Shards not deployed here keep the old ones until "
                     f"shard=all is run: {sorted(shared)[:15]}")
    if unknown:
        notes.append(f"{len(unknown)} shards have no release commit to compare with, so they are not looked at. "
                     f"Name them once: {unknown}")
    if rest:
        notes.append(f"{len(rest)} changed content files belong to no released shard (the site's front page, or a "
                     f"platform not published yet): {sorted(rest)[:10]}")
    return sorted(chosen), notes
