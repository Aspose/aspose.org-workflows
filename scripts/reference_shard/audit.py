"""What changed in storage between the start and the end of a run."""


def changes(before: dict[str, str], after: dict[str, str]) -> set[str]:
    """Keys added, removed or rewritten with other content."""
    return {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
