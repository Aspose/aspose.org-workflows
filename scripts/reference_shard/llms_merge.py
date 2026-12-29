"""Read the LLM files, and take unpublished platforms out of list lines."""
from __future__ import annotations

import re

from .common import HOSTS, Stop

SEPARATOR = "\n\n---\n\n"


def _base(environment: str) -> str:
    return HOSTS[environment]


def split_full(text: str, environment: str) -> list[tuple[str, str]]:
    """llms-full.txt as [(page url, block)]. Stops unless the pieces give back the file exactly."""
    base = re.escape(_base(environment))
    starts = [(m.start(), m.group(1)) for m in re.finditer(rf"(?m)^# [^\n]*\nURL: ({base}/[^\n]*)$", text)]
    if not starts or starts[0][0] != 0:
        raise Stop("llms-full.txt does not start with a page block")
    blocks = []
    for number, (start, url) in enumerate(starts):
        last = number == len(starts) - 1
        body = text[start: len(text) if last else starts[number + 1][0]]
        if not last:
            if not body.endswith(SEPARATOR):
                raise Stop(f"llms-full.txt: unexpected text before the block after {url}")
            body = body[: -len(SEPARATOR)]
        blocks.append((url, body))
    if SEPARATOR.join(b for _, b in blocks) != text or len({u for u, _ in blocks}) != len(blocks):
        raise Stop("llms-full.txt does not split cleanly into pages")
    return blocks


def owner(url: str, environment: str) -> tuple[str | None, str | None]:
    """(family, platform) a URL belongs to."""
    path = url[len(_base(environment)):].strip("/")
    path = re.sub(r"/llms\.txt$", "", path)
    parts = path.split("/") if path else []
    return (parts[0] if parts else None), (parts[1] if len(parts) > 1 else None)


class Published:
    def __init__(self, platforms: set[str], known: set[str], environment: str):
        """platforms: published 'family/platform'; known: every one in the repository."""
        self.platforms, self.known, self.environment = platforms, known, environment
        self.families = {p.split("/")[0] for p in platforms}
        self.known_families = {p.split("/")[0] for p in known}

    def hidden(self, url: str) -> bool:
        """A URL of a platform (or of a whole family) that is not published."""
        if not url.startswith(_base(self.environment) + "/"):
            return False
        family, platform = owner(url, self.environment)
        if family not in self.known_families:
            return False
        if platform and f"{family}/{platform}" in self.known:
            return f"{family}/{platform}" not in self.platforms
        return family not in self.families


def filter_lines(text: str, published: Published) -> str:
    """Drop list lines and inline links that point to an unpublished platform or family."""
    result, skipping = [], False
    link = re.compile(r"\[[^\]]*\]\((https://[^)]+)\)")
    for line in text.split("\n"):
        if skipping and line.startswith("  "):
            continue
        skipping = False
        if line.startswith("  - Platforms: "):
            items = [m.group(0) for m in link.finditer(line) if not published.hidden(m.group(1))]
            if items:
                result.append("  - Platforms: " + ", ".join(items))
            continue
        first = link.search(line)
        if line.startswith("- ") and first and first.start() == 2 and published.hidden(first.group(1)):
            skipping = True
            continue
        result.append(line)
    return "\n".join(result)


BULLET = re.compile(r"^- \[[^\]]*\]\((https://[^)]+?/llms\.txt)\)")
