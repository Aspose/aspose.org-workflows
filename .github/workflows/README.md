# Workflow index

To find a workflow, search this page for a word, a file name or a group. Workflow names start with their group, so the Actions sidebar lists each group together. Start a site deploy by file name, for example `gh workflow run blog.aspose.org.yml`; the bare site name no longer resolves.

Times are UTC. Run `gh` commands from a clone of this repository, or add `-R Aspose/aspose.org-workflows`.

## Site deploys (GitHub-hosted)

The automated pipeline uses these. `production` publishes the live site. **Currently failing with `403`: storage needs the VPN. Automated deploys are paused (Change Scanner and Pipeline disabled).**

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [GitHub-hosted / blog.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/blog.aspose.org.yml) | `blog.aspose.org.yml` | Build and deploy blog.aspose.org | Manual, pipeline | `gh workflow run blog.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / docs.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/docs.aspose.org.yml) | `docs.aspose.org.yml` | Build and deploy docs.aspose.org | Manual, pipeline | `gh workflow run docs.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / kb.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/kb.aspose.org.yml) | `kb.aspose.org.yml` | Build and deploy kb.aspose.org | Manual, pipeline | `gh workflow run kb.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / products.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/products.aspose.org.yml) | `products.aspose.org.yml` | Build and deploy products.aspose.org | Manual, pipeline | `gh workflow run products.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / reference.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/reference.aspose.org.yml) | `reference.aspose.org.yml` | Build and deploy reference.aspose.org | Manual, pipeline | `gh workflow run reference.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / releases.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/releases.aspose.org.yml) | `releases.aspose.org.yml` | Build and deploy releases.aspose.org | Manual, pipeline | `gh workflow run releases.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / websites.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/websites.aspose.org.yml) | `websites.aspose.org.yml` | Build and deploy websites.aspose.org | Manual, pipeline | `gh workflow run websites.aspose.org.yml -f environment=staging` |
| [GitHub-hosted / www.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/www.aspose.org.yml) | `www.aspose.org.yml` | Build and deploy www.aspose.org. Disabled in GitHub | Manual | `gh workflow run www.aspose.org.yml -f environment=staging` |

## Self-hosted deploys

Manual only. Read the cautions below before starting one.

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [Self-hosted / blog.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-blog.aspose.org.yml) | `selfhosted-blog.aspose.org.yml` | Build and deploy blog.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-blog.aspose.org.yml -f environment=staging` |
| [Self-hosted / docs.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-docs.aspose.org.yml) | `selfhosted-docs.aspose.org.yml` | Build and deploy docs.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-docs.aspose.org.yml -f environment=staging` |
| [Self-hosted / kb.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-kb.aspose.org.yml) | `selfhosted-kb.aspose.org.yml` | Build and deploy kb.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-kb.aspose.org.yml -f environment=staging` |
| [Self-hosted / products.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-products.aspose.org.yml) | `selfhosted-products.aspose.org.yml` | Build and deploy products.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-products.aspose.org.yml -f environment=staging` |
| [Self-hosted / reference.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-reference.aspose.org.yml) | `selfhosted-reference.aspose.org.yml` | Build and deploy reference.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-reference.aspose.org.yml -f environment=staging` |
| [Self-hosted / releases.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-releases.aspose.org.yml) | `selfhosted-releases.aspose.org.yml` | Build and deploy releases.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-releases.aspose.org.yml -f environment=staging` |
| [Self-hosted / websites.aspose.org](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-websites.aspose.org.yml) | `selfhosted-websites.aspose.org.yml` | Build and deploy websites.aspose.org from a sparse checkout | Manual | `gh workflow run selfhosted-websites.aspose.org.yml -f environment=staging` |

### One shard of reference.aspose.org

Deploys one `family/platform`. What is published is recorded in a release ledger in the bucket (`_deploy-state/`), and the home pages, sitemaps and LLM files are composed from it. Nothing is deleted.

```
W=selfhosted-reference.aspose.org.yml
gh workflow run $W -f environment=staging -f ledger=bootstrap                        # once: dry run of the first ledger
gh workflow run $W -f environment=staging -f ledger=bootstrap -f publish=true        # once: create it (writes no public file)
gh workflow run $W -f environment=staging -f shard=imaging/go                        # dry run: writes nothing
gh workflow run $W -f environment=staging -f shard=imaging/go -f publish=true        # publish
gh workflow run $W -f environment=staging -f ledger=verify                           # do ledger and live agree?
gh workflow run $W -f environment=staging -f ledger=deep-verify                      # also: every recorded file exists, every home link answers
gh workflow run $W -f environment=staging -f shard=changed                             # dry run: what would sync deploy?
gh workflow run $W -f environment=staging -f shard=changed -f publish=true             # deploy those, publish once
gh workflow run $W -f environment=staging -f shard="note/rust,imaging/go" -f publish=true
gh workflow run $W -f environment=staging -f rollback_to=<version> -f publish=true   # publish an earlier ledger version
```

| Situation | What to do |
|---|---|
| The one-shard job failed before "Compose, check, commit the ledger" | Fix and dispatch again. No listing changed |
| It failed or was cancelled in that step | Dispatch again, or "Re-run failed jobs". The global files are composed from the ledger, so repeating it is safe |
| A published result is wrong | `rollback_to` an earlier version; dry run first. Every run's summary names its ledger version |
| `verify` reports a difference | Something else wrote the files (usually a full run) |
| Something outside these scripts wrote to the bucket (hosted workflow, by hand) | `ledger=deep-verify`; resend the shards concerned with `-f uploader=all` |

- A full run records a release per shard and ends by composing the global files from the ledger. If a shard shows "Release not recorded", that shard keeps its previous entry.
- `shard=changed` deploys the released shards whose content differs from the commit they were released from. Changes to templates, shared data or the LLM generator are listed but not acted on: run `shard=all` for those. Shards still on their bootstrap record have no commit and must be named once. A new platform is never published by `changed`.
- With several shards, two are built at a time and published together. If one fails, nothing is published; dispatch again.
- Rollback restores what is listed, not the content of shard pages.
- Sitemaps are stored gzipped; a plain one (a full run writes them so) is rewritten by the publish that follows. Before a global file is replaced it is copied inside the bucket to `_deploy-state/copies/` (private, one copy per distinct version, never deleted); a publish whose checks fail copies the old files back. `ledger=drill` (staging only) exercises this on real storage.
- The shard is uploaded by `scripts/reference_shard/upload.py`. What storage holds of each shard is kept in `_deploy-state/stored/`, so only changed files are sent and the bucket is not listed. Without that record (first release, an interrupted run, or after a full run) the shard's folders are listed once. Headers come from `[[deployment.matchers]]` in the site config. `-f uploader=all` sends every file; `-f uploader=hugo` uses `hugo deploy` instead.
- A key that is not on a run's write list is refused before it reaches storage.
- Every step prints where its time went (`Time:` in the run summary).
- After a dry run, read `~/reference-shard-state/<environment>/<run id>/candidates/` on the runner: every new file, with diffs.

## Deploy

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [Deploy / All](https://github.com/Aspose/aspose.org-workflows/actions/workflows/all.yml) | `all.yml` | Start every workflow that takes an `environment` input, except `selfhosted-*` | Manual | `gh workflow run all.yml -f environment=staging` |
| [Deploy / Change Scanner](https://github.com/Aspose/aspose.org-workflows/actions/workflows/change-scanner.yml) | `change-scanner.yml` | Find changed content and start the pipeline. `dry_run=true` skips the dispatch but still commits the deploy manifest | Daily 04:00; also manual | `gh workflow run change-scanner.yml` |
| [Deploy / Pipeline](https://github.com/Aspose/aspose.org-workflows/actions/workflows/deploy-pipeline.yml) | `deploy-pipeline.yml` | Start staging deploys for the changed sites | Change Scanner, manual | `gh workflow run deploy-pipeline.yml -f content_sha=<sha>` |
| [Deploy / Status Checker](https://github.com/Aspose/aspose.org-workflows/actions/workflows/deploy-status-checker.yml) | `deploy-status-checker.yml` | Promote passed staging deploys to production and report failures | Hourly, after site deploys, manual | `gh workflow run deploy-status-checker.yml` |

## SEO

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [SEO / Analysis Pipeline](https://github.com/Aspose/aspose.org-workflows/actions/workflows/seo-analysis.yml) | `seo-analysis.yml` | Score SEO opportunities and write recommendations (read-only) | Mon 06:00; manual | `gh workflow run seo-analysis.yml` |
| [SEO / Weekly Analysis](https://github.com/Aspose/aspose.org-workflows/actions/workflows/seo-weekly-analysis.yml) | `seo-weekly-analysis.yml` | Weekly SEO analysis | Mon 09:00; manual | `gh workflow run seo-weekly-analysis.yml` |
| [SEO / Schema A Keyword Refresh](https://github.com/Aspose/aspose.org-workflows/actions/workflows/seo-keyword-refresh.yml) | `seo-keyword-refresh.yml` | Refresh Schema A keyword data | Sun 07:00; manual | `gh workflow run seo-keyword-refresh.yml` |
| [SEO / Apply (Manual Gate)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/seo-apply.yml) | `seo-apply.yml` | Preview or apply an analysis run's patches | Manual | `gh workflow run seo-apply.yml -f artifact_run_id=<run id> -f dry_run=true` |
| [SEO / PR Review](https://github.com/Aspose/aspose.org-workflows/actions/workflows/seo-review.yml) | `seo-review.yml` | LLM review of SEO pull requests | Manual, after SEO Apply | `gh workflow run seo-review.yml -f max_prs=1` |
| [SEO / Token Liveness Check](https://github.com/Aspose/aspose.org-workflows/actions/workflows/seo-token-liveness.yml) | `seo-token-liveness.yml` | Check that the SEO credentials still work | Daily 06:00; manual | `gh workflow run seo-token-liveness.yml` |
| [SEO / GSC Query Collector](https://github.com/Aspose/aspose.org-workflows/actions/workflows/gsc-query-collector.yml) | `gsc-query-collector.yml` | Collect Search Console queries | Sun 00:00; manual | `gh workflow run gsc-query-collector.yml` |
| [SEO / Submit Google Sitemap](https://github.com/Aspose/aspose.org-workflows/actions/workflows/submit-google-sitemap.yml) | `submit-google-sitemap.yml` | Submit sitemaps to Google | Sun 02:00; manual | `gh workflow run submit-google-sitemap.yml` |
| [SEO / Submit Yandex Sitemap](https://github.com/Aspose/aspose.org-workflows/actions/workflows/submit-yandex-sitemap.yml) | `submit-yandex-sitemap.yml` | Submit sitemaps to Yandex | Sun 02:00; manual | `gh workflow run submit-yandex-sitemap.yml` |

## Monitor

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [Monitor / Upstream Drift](https://github.com/Aspose/aspose.org-workflows/actions/workflows/upstream-monitor.yml) | `upstream-monitor.yml` | Detect drift from upstream product repos | Mon 08:00; manual | `gh workflow run upstream-monitor.yml` |
| [Monitor / Registry Watch (all registered package registries)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/registry-watch.yml) | `registry-watch.yml` | Watch all registered package registries for new releases | Every 6 hours; manual | `gh workflow run registry-watch.yml` |
| [Monitor / Maven Publish Watcher](https://github.com/Aspose/aspose.org-workflows/actions/workflows/maven-publish-watcher.yml) | `maven-publish-watcher.yml` | Maven-only watcher, replaced by Registry Watch | Manual | `gh workflow run maven-publish-watcher.yml` |
| [Monitor / Package Publish Watch (pypi/nuget/npm/go/cargo)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/package-publish-watch.yml) | `package-publish-watch.yml` | PyPI/NuGet/npm/Go/Cargo watcher, replaced by Registry Watch | Manual | `gh workflow run package-publish-watch.yml` |
| [Monitor / aspose.com Targets Watch (backlink registry drift detection)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/aspose-com-targets-watch.yml) | `aspose-com-targets-watch.yml` | Detect drift in the backlink target registry | Daily 10:30; manual | `gh workflow run aspose-com-targets-watch.yml` |
| [Monitor / Backlink Compliance Watch (full-site regression ratchet)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/backlink-compliance-watch.yml) | `backlink-compliance-watch.yml` | Full-site backlink regression check | Daily 11:00; manual | `gh workflow run backlink-compliance-watch.yml` |
| [Monitor / Install Defect Sweep (durability)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/install-literal-sweep.yml) | `install-literal-sweep.yml` | Look for install instruction defects | Mon 11:00; manual | `gh workflow run install-literal-sweep.yml` |
| [Monitor / Onboarding Integrity Check (weekly)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/ci-onboarding-integrity-weekly.yml) | `ci-onboarding-integrity-weekly.yml` | Onboarding integrity check | Mon 06:15; manual | `gh workflow run ci-onboarding-integrity-weekly.yml` |
| [Monitor / Launch Dashboard (weekly)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/launch-dashboard-weekly.yml) | `launch-dashboard-weekly.yml` | Launch dashboard | Manual | `gh workflow run launch-dashboard-weekly.yml` |
| [Monitor / Locale Table Parity (weekly)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/locale-table-parity-weekly.yml) | `locale-table-parity-weekly.yml` | Report-only locale table parity scan | Mon 03:17; manual | `gh workflow run locale-table-parity-weekly.yml` |

## Test

These test the private repo from here.

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [Test / Reference Shard Tests](https://github.com/Aspose/aspose.org-workflows/actions/workflows/reference-shard-tests.yml) | `reference-shard-tests.yml` | Tests for the one-shard deploy and the runner store | Pull requests; manual | `gh workflow run reference-shard-tests.yml` |
| [Test / llms Generator Tests](https://github.com/Aspose/aspose.org-workflows/actions/workflows/generator-tests.yml) | `generator-tests.yml` | llms generator tests | Daily 06:41; manual | `gh workflow run generator-tests.yml` |
| [Test / Governance Tests (Windows)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/governance-tests-windows.yml) | `governance-tests-windows.yml` | Governance tests on Windows | Daily 03:37; manual | `gh workflow run governance-tests-windows.yml` |
| [Test / LLMs Output Regeneration (smoke test)](https://github.com/Aspose/aspose.org-workflows/actions/workflows/llms-generation.yml) | `llms-generation.yml` | Regenerate LLM output as a smoke test | Daily 04:11; manual | `gh workflow run llms-generation.yml` |

## Ops

| Workflow | File | What it does | Runs | Start by hand |
|---|---|---|---|---|
| [Ops / Runner Availability Watch](https://github.com/Aspose/aspose.org-workflows/actions/workflows/runner-availability-watch.yml) | `runner-availability-watch.yml` | Alert when the private repo's runner is offline or jobs are stuck | Hourly; manual | `gh workflow run runner-availability-watch.yml` |
| [Ops / Self-Hosted Host Probe](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-host-probe.yml) | `selfhosted-host-probe.yml` | Read-only probe of the self-hosted host | Manual | `gh workflow run selfhosted-host-probe.yml` |
| [Ops / Self-Hosted Runner Smoke Test](https://github.com/Aspose/aspose.org-workflows/actions/workflows/selfhosted-runner-smoke-test.yml) | `selfhosted-runner-smoke-test.yml` | Runner health check. Asks for a `wsl2-linux` label the runner here does not have | Manual | `gh workflow run selfhosted-runner-smoke-test.yml` |
| [Ops / Workflow Cost Telemetry](https://github.com/Aspose/aspose.org-workflows/actions/workflows/workflow-cost-telemetry.yml) | `workflow-cost-telemetry.yml` | Actions usage and cost check | Mon 04:41; manual | `gh workflow run workflow-cost-telemetry.yml` |
| [Ops / Workflow Drift Watch](https://github.com/Aspose/aspose.org-workflows/actions/workflows/workflow-drift-watch.yml) | `workflow-drift-watch.yml` | Alert when a workflow differs from its reviewed template | Daily 05:23; manual | `gh workflow run workflow-drift-watch.yml` |
| [Ops / Retire Stale Copies](https://github.com/Aspose/aspose.org-workflows/actions/workflows/retire-stale-copies.yml) | `retire-stale-copies.yml` | Scan for, or remove, old published copies | Manual | `gh workflow run retire-stale-copies.yml -f mode=scan -f environment=staging` |

## Cautions for self-hosted deploys

- `production` publishes the live site.
- Each shares a concurrency group with the GitHub-hosted deploy of the same site and environment. While a self-hosted run holds it, the automated deploy waits and can time out after 120 minutes, and GitHub drops an older waiting run when a newer one queues. Avoid starting one around the 04:00 change scan.
- There is one runner and it runs one job at a time. A full reference run takes many hours.
- The runner needs the VPN to reach storage.
- A Hugo upgrade must change these files too. `tests/test_selfhosted_workflows.py` fails if the versions differ.

## Repository store on the self-hosted runner

The `selfhosted-<site>` workflows check out `Aspose/aspose.org` with [`.github/actions/site-checkout`](../actions/site-checkout/checkout.sh), from a store in `~/site-repo-store/` that every runner on the host shares. A run fetches only what changed into it.

- It holds the private repository's full history, about 1.3 GB, and survives the workspace wipe.
- It is safe to delete while no job is running; the next run downloads everything again.
- To fill it without that download, from any clone on the host: `git init --bare ~/site-repo-store/aspose.org.git`, then `git --git-dir ~/site-repo-store/aspose.org.git fetch <clone> +refs/remotes/origin/main:refs/heads/main`.

## Changing a workflow

- **Adding one:** add it to this page and start its name with its group. `tests/test_workflow_index.py` checks both.
- **Renaming a file:** don't, without checking the deploy scripts in `scripts/deploy/`. Run history is tied to the file name.
- **Drift-checked files:** many files here are compared against templates in `Aspose/aspose.org` (`scripts/ci/deployed-workflows/` and `scripts/seo/workflows/`). Make the same edit there and re-approve with `check_workflow_drift.py --approve`.
