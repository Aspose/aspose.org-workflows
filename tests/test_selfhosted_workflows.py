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

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
SITES = ["blog", "docs", "kb", "products", "reference", "releases", "websites"]


def read(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def pair(site):
    return read(f"{site}.aspose.org.yml"), read(f"selfhosted-{site}.aspose.org.yml")


def shard_script():
    """The steps of one shard, which the one-shard job runs for each shard it deploys."""
    return (WORKFLOWS.parents[1] / "scripts" / "reference_shard" / "shard.sh").read_text(encoding="utf-8")


def concurrency_group(text):
    return re.search(r"^concurrency:\n  group: (.+)$", text, re.M).group(1)


ONE_SHARD = "# --- one-shard run"   # selfhosted-reference only: jobs the hosted workflow has no twin of


def full_run(text):
    """The full run as the hosted workflow has it: without the ledger steps and job added for one-shard runs."""
    text = text.split(ONE_SHARD)[0].split("\n  compose-full:")[0]
    return re.sub(r"(?m)^      - name: Build the sitemap entries of this shard\n(?:(?!      - ).*\n|\n)*", "", text)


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
        shard_jobs = own.split(ONE_SHARD)[1].split("\n  cleanup:")[0] + shard_script()
        self.assertNotIn("--force", shard_jobs.replace("No --force", ""))
        self.assertEqual(shard_jobs.count("hugo deploy "), 1)
        self.assertIn("--maxDeletes 0", shard_jobs)

    def test_one_shard_builds_use_the_full_run_flags(self):
        own = read("selfhosted-reference.aspose.org.yml") + shard_script()
        # the full run's use of each segment, plus the shard jobs': the shard and the site each get their own sitemap
        for segment, uses in (("shared", 3), ("sitemap", 5), ("target", 2)):
            self.assertEqual(own.count(f'--renderSegments "{segment}"'), uses, segment)

    def test_the_shard_build_renders_the_family_page_like_the_full_run(self):
        own = read("selfhosted-reference.aspose.org.yml")
        self.assertIn('path = "{/%s,/%s/%s,/%s/%s/**}"', own.split(ONE_SHARD)[0])
        self.assertIn('path = "{/%s,/%s,/%s/**}"\\n\' "${SHARD%/*}" "$SHARD" "$SHARD"', shard_script())

    def test_the_shard_build_can_see_the_ai_agents_page(self):
        """Every page's footer looks up site.GetPage "/ai-agents"; a shard build (the full run's matrix job, and
        shard.sh for one-shard runs) must check it out and segment it in, or the lookup is nil and the
        "For AI agents" link silently disappears from every platform page that job builds."""
        own, script = read("selfhosted-reference.aspose.org.yml"), shard_script()
        matrix_job = own.split(ONE_SHARD)[0]
        for text in (matrix_job, script):
            self.assertIn("content/reference.aspose.org/*/ai-agents.md", text)
            self.assertIn('path = "/ai-agents"', text)

    def test_full_run_jobs_are_off_for_a_shard(self):
        own = full_run(read("selfhosted-reference.aspose.org.yml"))
        guard = ("&& !github.event.inputs.shard && !github.event.inputs.rollback_to && "
                 "github.event.inputs.ledger == 'none'")
        self.assertEqual(own.count(guard), 2)

    def test_a_stopped_full_run_lists_only_published_platforms(self):
        # Every job that uploads pages or files listing platforms first prunes to what the ledger names.
        own = read("selfhosted-reference.aspose.org.yml").split(ONE_SHARD)[0]
        jobs = dict(re.findall(r"(?ms)^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)", own.split("\njobs:\n")[1]))
        writers = {name for name, body in jobs.items() if "hugo deploy" in body}
        self.assertEqual(writers, {"deploy-content", "deploy-shared", "deploy-sitemap"})  # deploy-content: one shard
        for name in ("deploy-shared", "deploy-sitemap"):
            body = jobs[name]
            self.assertLess(body.index("cli.py prune"), body.index("hugo --config"), name)
            step = body[:body.index("cli.py prune")].rsplit("\n      - name:", 1)[1]
            self.assertNotIn("continue-on-error", step, name)      # no ledger, no upload
        shared = jobs["deploy-shared"]
        self.assertLess(shared.index("working-directory: llms-src\n        run: |\n          python -I"),
                        shared.index("llms-generator.py"))

    def test_recording_never_fails_a_full_deploy(self):
        own = read("selfhosted-reference.aspose.org.yml")
        shard_job = own.split("\n  deploy-content:")[1].split("\n  deploy-shared:")[0]
        after = shard_job.split("to Ceph (staging)")[1]
        steps = [s for s in re.split(r"(?m)^      - ", after)[1:] if "Warn that the release" not in s]
        self.assertEqual(len(steps), 6)
        for step in steps:
            self.assertIn("continue-on-error: true", step, step.splitlines()[0])

    def test_the_shard_jobs_pin_what_they_download(self):
        jobs = read("selfhosted-reference.aspose.org.yml").split(ONE_SHARD)[1].split("\n  cleanup:")[0]
        for action in re.findall(r"uses: (actions/\S+)", jobs):
            self.assertRegex(action, r"@[0-9a-f]{40}$")
        self.assertEqual(jobs.count("pip install --require-hashes"), jobs.count("pip install"))
        checked = re.findall(r"wget [^\n]*\n\s*echo [^\n]*\| sha256sum -c -\n", jobs)    # right after each download
        self.assertEqual(len(checked), jobs.count("wget "))

    def test_status_checker_does_not_watch_them(self):
        self.assertNotIn("Self-hosted", read("deploy-status-checker.yml"))



class SiteCheckoutTests(unittest.TestCase):
    def test_no_self_hosted_workflow_downloads_the_site_repository_itself(self):
        for path in WORKFLOWS.glob("selfhosted-*.aspose.org.yml"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertNotRegex(text, r"(?m)^\s+repository: Aspose/aspose\.org$")
                self.assertIn("./_wf/.github/actions/site-checkout", text)


if __name__ == "__main__":
    unittest.main()
