"""The write list: which keys each job of a shard run may write. Everything else is taken out before upload."""
from __future__ import annotations

import re
from pathlib import Path

from .common import MARKERS

REFRESH = re.compile(rb"""http-equiv=["']?refresh""", re.I)


def _lang(langs: list[str]) -> str:
    return "(?:(?:%s)/)?" % "|".join(sorted(l for l in langs if l != "en"))


def is_protected(key: str, langs: list[str]) -> bool:
    """Names that are never written by the 'it does not exist yet' rule."""
    lang = _lang(langs)
    return bool(re.fullmatch(lang + r"(?:index\.html|404\.html|sitemap\.xml|.*/index\.xml)", key)
                or re.fullmatch(r"(?:.*/)?llms(?:-full)?\.txt|llms-manifest\.json|robots\.txt", key)
                or key.startswith(MARKERS))


def in_shard(key: str, shard: str, langs: list[str]) -> bool:
    s = re.escape(shard)
    return bool(re.fullmatch(_lang(langs) + s + r"/.*", key) or re.fullmatch(s + r"\.(?:md|txt)", key))


def in_home(key: str, family: str, langs: list[str]) -> bool:
    lang, f = _lang(langs), re.escape(family)
    return bool(re.fullmatch(lang + rf"(?:index\.html|404\.html|{f}/index\.html)|ai-agents/index\.html", key))


def is_new_asset(key: str, data: bytes, existing, langs: list[str]) -> bool:
    """A shared asset or redirect stub that storage does not have yet."""
    if key in existing or is_protected(key, langs):
        return False
    return not key.endswith(".html") or bool(REFRESH.search(data))


def split(public: Path, job: str, shard: str, existing: dict[str, str], langs: list[str]) -> tuple[list[str], list[str]]:
    """(keys to write, keys skipped) for the built files of the shard or home job."""
    family = shard.split("/")[0]
    write, skipped = [], []
    for path in sorted(p for p in public.rglob("*") if p.is_file()):
        key = path.relative_to(public).as_posix()
        if job == "shard":
            allowed = in_shard(key, shard, langs)
        else:
            allowed = in_home(key, family, langs) or (key == f"{family}/index.xml" and key not in existing)
        if allowed or is_new_asset(key, path.read_bytes() if key.endswith(".html") else b"", existing, langs):
            write.append(key)
        else:
            skipped.append(key)
    return write, skipped


def allowed_change(key: str, written: set[str], shard: str) -> bool:
    return key in written or key == MARKERS + shard
