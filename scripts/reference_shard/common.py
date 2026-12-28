"""Names, keys and languages shared by the one-shard scripts."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

HOSTS = {"production": "https://reference.aspose.org", "staging": "https://reference-qa.aspose.org"}
# The generator always writes this address into the LLM files, in every environment.
LLM_ENVIRONMENT = "production"
BUCKETS = {"production": "reference-aspose-org", "staging": "reference-qa-aspose-org"}
ENDPOINTS = {"production": "https://s3.dynabic.com", "staging": "https://s3-qa.dynabic.com"}
CONTENT = Path("content/reference.aspose.org")
SHARD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*")


class Stop(RuntimeError):
    """The run stops before (or instead of) changing anything further."""


def load_config(path: Path) -> dict:
    return tomllib.loads(Path(path).read_text(encoding="utf-8"))


def active_languages(config: dict) -> list[str]:
    """Active language codes, English first."""
    off = set(config.get("disableLanguages", []))
    return sorted((code for code in config["languages"] if code not in off), key=lambda c: (c != "en", c))


def prefix(lang: str) -> str:
    return "" if lang == "en" else f"{lang}/"


def page_key(lang: str, path: str) -> str:
    """The storage key of the page at /path/ in this language ('' is the home page)."""
    return f"{prefix(lang)}{path}/index.html" if path else f"{prefix(lang)}index.html"


def check_shard(shard: str, content_root: Path) -> tuple[str, str]:
    """The family and platform of a known shard; anything else stops the run."""
    if not SHARD.fullmatch(shard or ""):
        raise Stop(f"shard must look like family/platform, got {shard!r}")
    family, platform = shard.split("/")
    if not (content_root / "en" / family / platform / "_index.md").is_file():
        raise Stop(f"unknown shard {shard!r}: no content/reference.aspose.org/en/{shard}/_index.md")
    return family, platform


def front_matter(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if not text.startswith("---"):
        return ""
    end = text.find("\n---", 3)
    return text[: end if end > 0 else len(text)]


def is_unlisted(path: Path) -> bool:
    """A page Hugo leaves out of the sitemap: a draft, or one marked never to be listed."""
    head = front_matter(path)
    if re.search(r"(?m)^draft:\s*true\b", head):
        return True
    return bool(re.search(r"(?m)^_?build:\s*\n(?:[ \t]+.*\n)*?[ \t]+list:\s*['\"]?never", head + "\n"))
