"""
Every workflow is listed in .github/workflows/README.md and named for its group.

Run from repo root:
    python -m pytest tests/test_workflow_index.py -v
"""

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
GROUPS = ("Deploy / ", "SEO / ", "Monitor / ", "Test / ", "Ops / ")


def display_name(path):
    return re.search(r"^name: *(.+?)\s*$", path.read_text(encoding="utf-8"), re.M).group(1).strip("\"'")


class WorkflowIndex(unittest.TestCase):
    def test_every_workflow_is_listed_under_its_current_name(self):
        index = (WORKFLOWS / "README.md").read_text(encoding="utf-8")
        for path in sorted(WORKFLOWS.glob("*.yml")):
            row = f"| [{display_name(path)}](https://github.com/Aspose/aspose.org-workflows/actions/workflows/{path.name}) |"
            self.assertIn(row, index, path.name)

    def test_names_carry_their_group(self):
        for path in sorted(WORKFLOWS.glob("*.yml")):
            name, site = display_name(path), path.stem
            if re.fullmatch(r"[a-z]+\.aspose\.org", site):
                self.assertEqual(name, site, path.name)  # tools start these by name
            elif re.fullmatch(r"selfhosted-[a-z]+\.aspose\.org", site):
                self.assertEqual(name, "Self-hosted / " + site[len("selfhosted-"):], path.name)
            else:
                self.assertTrue(name.startswith(GROUPS), f"{path.name}: {name}")

    def test_names_are_unique(self):
        names = [display_name(p) for p in WORKFLOWS.glob("*.yml")]
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
