"""What the home page may link, and the checks on a new home page. What is published comes from the ledger."""
from __future__ import annotations

import re
import shutil
import urllib.parse
from pathlib import Path

from .common import CONTENT, HOSTS, Stop, is_unlisted
from .store import parallel


def links(html: str, environment: str) -> set[str]:
    """Internal page and text-file links of a page, as paths."""
    host = urllib.parse.urlparse(HOSTS[environment]).netloc
    found = set()
    for value in re.findall(r"""<a\b[^>]*?\shref=(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", html):
        url = urllib.parse.urlparse(next((v for v in value if v), ""))
        if url.scheme not in ("", "http", "https") or url.netloc not in ("", host):
            continue
        path = urllib.parse.unquote(url.path)
        if path.startswith("/") and (path.endswith("/") or path.endswith(".txt")):
            found.add(path)
    return found


def link_key(path: str) -> str:
    return path[1:] + "index.html" if path.endswith("/") else path[1:]


def complete_sections(content_root: Path, every_root: Path, langs: list[str]) -> list[str]:
    """Give the index-pages checkout the pages of every family or platform folder that has no index page of its own.

    Hugo builds such a section, its date and its translation links only from the pages in it. Without them the family
    page of a partly translated language is missing from the site build. Returns the files added: they belong to the
    sitemap build only and go out again before the pages are built, which have always been built from index pages."""
    added = []
    for lang in langs:
        root = every_root / lang
        for folder in sorted(p for p in [*root.glob("*"), *root.glob("*/*")] if p.is_dir()):
            if any(p.is_file() for p in (folder / "_index.md", folder / "index.md", folder.parent / f"{folder.name}.md")):
                continue
            for source in sorted(p for p in folder.rglob("*") if p.is_file()):
                destination = content_root / source.relative_to(every_root)
                if not destination.exists():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, destination)
                    added.append(destination.as_posix())
    return added


def remove_added(files: list[str]) -> None:
    """Take the files complete_sections added out again, and the folders that leaves empty."""
    for name in files:
        path = Path(name)
        path.unlink(missing_ok=True)
        for folder in path.parents:
            if not folder.is_dir() or any(folder.iterdir()):
                break
            folder.rmdir()


def prune(content_root: Path, langs: list[str], keep: set[tuple[str, str, str]]) -> list[str]:
    """Remove unpublished platforms from the checked-out tree so that no page lists them. A family whose platforms
    are all unpublished goes too."""
    removed = []
    for lang in langs:
        root = content_root / lang
        for family in sorted(p for p in root.glob("*") if p.is_dir()):
            platforms = sorted(p for p in family.glob("*") if p.is_dir())
            gone = [p for p in platforms if (lang, family.name, p.name) not in keep]
            for folder in gone:
                shutil.rmtree(folder)
                removed.append(f"{lang}/{family.name}/{folder.name}")
            if platforms and len(gone) == len(platforms):
                shutil.rmtree(family)
                removed.append(f"{lang}/{family.name}")
    return removed


def _withdrawn(path: str, lang: str, shards: set[str]) -> bool:
    """A link a rollback takes away on purpose: one of those platforms, or a family page or text file of theirs."""
    head = "/" if lang == "en" else f"/{lang}/"
    rest = path[len(head):] if path.startswith(head) else path[1:]
    families = {s.split("/")[0] for s in shards}
    return any(rest.startswith(f"{s}/") or rest.startswith(f"{s}.") for s in shards) or rest.strip("/") in families


def gate_home(new: dict[str, str], old: dict[str, str | None], exists, environment: str, shards,
              content_root: Path = CONTENT, may_remove: set[str] = frozenset()) -> dict:
    """Check the new home pages ({language: html}) against the live ones. Raises on any failure; returns the changes."""
    report, problems = {}, []
    wanted = set()
    for lang in new:
        wanted |= links(new[lang], environment) | links(old.get(lang) or "", environment)
    wanted = sorted(wanted)
    there = dict(zip(wanted, parallel(lambda path: exists(link_key(path)), wanted)))
    for lang, live in old.items():
        if live is not None and lang not in new:
            problems.append(f"{lang}: the live home page would not be rebuilt")
    for lang, html in new.items():
        after, before = links(html, environment), links(old.get(lang) or "", environment)
        dead = sorted(path for path in after if not there[path])
        lost = sorted(path for path in before - after if there[path] and not _withdrawn(path, lang, may_remove))
        if dead:
            problems.append(f"{lang}: links that would return 404: {dead[:10]}")
        if lost:
            problems.append(f"{lang}: live links that would disappear: {lost[:10]}")
        for shard in [shards] if isinstance(shards, str) else shards:     # what is deployed must be linked
            if not shard:
                continue
            path = f"/{'' if lang == 'en' else lang + '/'}{shard}/"
            # the home lists families, and platforms under them: without a translated family page it shows neither
            pages = [content_root / lang / name / "_index.md" for name in (shard.split("/")[0], shard)]
            if all(page.is_file() and not is_unlisted(page) for page in pages) and path not in after:
                problems.append(f"{lang}: {path} is not linked")
        report[lang] = {"added": sorted(after - before), "removed": sorted(before - after)}
    if problems:
        raise Stop("home gate failed:\n" + "\n".join(problems))
    return report
