"""
Checks on the manual-only selfhosted-<site>.aspose.org.yml deploy workflows.

Each one is a copy of the GitHub-hosted <site>.aspose.org.yml, so these tests
stop the two from drifting apart and keep the copies out of automated deploys.

Run from repo root:
    python -m pytest tests/test_selfhosted_workflows.py -v
"""

import fnmatch
import re
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
SITES = ["blog", "docs", "kb", "products", "reference", "releases", "websites"]


def read(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def pair(site):
    return read(f"{site}.aspose.org.yml"), read(f"selfhosted-{site}.aspose.org.yml")


def concurrency_group(text):
    return re.search(r"^concurrency:\n  group: (.+)$", text, re.M).group(1)


ONE_SHARD = "# --- one-shard run"   # selfhosted-reference only: jobs the hosted workflow has no twin of


def full_run(text):
    return text.split(ONE_SHARD)[0]


def hugo_commands(text):
    """Every `hugo --...` / `hugo deploy ...` invocation of the full run, in order."""
    return re.findall(r"^\s*(hugo (?:--|deploy ).*)$", full_run(text), re.M)


class SelfHostedWorkflows(unittest.TestCase):
    def test_one_copy_per_site(self):
        found = sorted(p.name for p in WORKFLOWS.glob("selfhosted-*.aspose.org.yml"))
        self.assertEqual(found, [f"selfhosted-{s}.aspose.org.yml" for s in SITES])

    def test_all_workflow_skips_them(self):
        excluded = re.findall(r"! -name '([^']+)'", read("all.yml"))
        for site in SITES:
            name = f"selfhosted-{site}.aspose.org.yml"
            self.assertTrue(any(fnmatch.fnmatch(name, p) for p in excluded), name)

    def test_manual_only(self):
        for site in SITES:
            triggers = read(f"selfhosted-{site}.aspose.org.yml").split("\non:\n")[1].split("\nconcurrency:")[0]
            self.assertEqual(re.findall(r"^  (\w+):", triggers, re.M), ["workflow_dispatch"], site)

    def test_same_concurrency_group_as_hosted(self):
        for site in SITES:
            hosted, own = pair(site)
            self.assertEqual(concurrency_group(own), concurrency_group(hosted), site)

    def test_same_hugo_version_and_commands_as_hosted(self):
        version = re.compile(r"hugo/releases/download/(v[\d.]+)/")
        for site in SITES:
            hosted, own = pair(site)
            self.assertEqual(set(version.findall(own)), set(version.findall(hosted)), site)
            self.assertTrue(hugo_commands(hosted), site)
            self.assertEqual(hugo_commands(own), hugo_commands(hosted), site)

    def test_one_shard_jobs_never_force_or_delete(self):
        own = read("selfhosted-reference.aspose.org.yml")
        shard_jobs = own.split(ONE_SHARD)[1].split("\n  cleanup:")[0]
        self.assertNotIn("--force", shard_jobs.replace("No --force", ""))
        self.assertEqual(shard_jobs.count("hugo deploy "), 1)
        self.assertIn("--maxDeletes 0", shard_jobs)

    def test_one_shard_builds_use_the_full_run_flags(self):
        own = read("selfhosted-reference.aspose.org.yml")
        for flag in ('--renderSegments "shared"', '--renderSegments "sitemap"', '--renderSegments "target"'):
            self.assertEqual(own.count(flag), 2, flag)

    def test_full_run_jobs_are_off_for_a_shard(self):
        own = full_run(read("selfhosted-reference.aspose.org.yml"))
        self.assertEqual(own.count("&& !github.event.inputs.shard && !github.event.inputs.restore_run"), 2)

    def test_status_checker_does_not_watch_them(self):
        self.assertNotIn("Self-hosted", read("deploy-status-checker.yml"))


if __name__ == "__main__":
    unittest.main()


def test_shard_jobs_link_the_kept_repository_before_each_site_checkout():
    jobs = yaml.safe_load(read("selfhosted-reference.aspose.org.yml"))["jobs"]
    checked = 0
    for name, job in jobs.items():
        if not (name.startswith("one-") or name in ("resolve", "restore")):
            continue
        linked = set()
        for step in job["steps"]:
            if step.get("name", "").startswith("Use the kept copy"):
                linked.add("llms-src" if "(LLM tree)" in step["name"] else ".")
            elif step.get("with", {}).get("repository") == "Aspose/aspose.org":
                assert step["with"].get("path", ".") in linked, f"{name}: {step['name']}"
                checked += 1
    assert checked >= 7

