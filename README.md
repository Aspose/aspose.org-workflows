# aspose.org-workflows

GitHub Actions workflows that build, deploy and check the aspose.org sites.

## Deploys right now (since 2026-12-28)

- Uploading to storage now needs the VPN, so **GitHub-hosted deploys fail with `403 Forbidden`** (since 2026-12-22).
- Deploy with the `Self-hosted /` workflows. The runner machine must have the VPN connected.
- **Automated deploys are paused:** `Deploy / Change Scanner` and `Deploy / Pipeline` are disabled. Once GitHub-hosted uploads work again, run `gh workflow enable change-scanner.yml` and `gh workflow enable deploy-pipeline.yml`. The next scan picks up everything since the last successful automated deploy.

## Workflows

Details, schedules and run commands are in the [workflow index](.github/workflows/README.md). Start a workflow by file name, for example `gh workflow run selfhosted-blog.aspose.org.yml -f environment=staging`.

### GitHub-hosted

| Workflow | File |
|---|---|
| GitHub-hosted / blog.aspose.org | [`blog.aspose.org.yml`](.github/workflows/blog.aspose.org.yml) |
| GitHub-hosted / docs.aspose.org | [`docs.aspose.org.yml`](.github/workflows/docs.aspose.org.yml) |
| GitHub-hosted / kb.aspose.org | [`kb.aspose.org.yml`](.github/workflows/kb.aspose.org.yml) |
| GitHub-hosted / products.aspose.org | [`products.aspose.org.yml`](.github/workflows/products.aspose.org.yml) |
| GitHub-hosted / reference.aspose.org | [`reference.aspose.org.yml`](.github/workflows/reference.aspose.org.yml) |
| GitHub-hosted / releases.aspose.org | [`releases.aspose.org.yml`](.github/workflows/releases.aspose.org.yml) |
| GitHub-hosted / websites.aspose.org | [`websites.aspose.org.yml`](.github/workflows/websites.aspose.org.yml) |
| GitHub-hosted / www.aspose.org | [`www.aspose.org.yml`](.github/workflows/www.aspose.org.yml) |

### Self-hosted

| Workflow | File |
|---|---|
| Self-hosted / blog.aspose.org | [`selfhosted-blog.aspose.org.yml`](.github/workflows/selfhosted-blog.aspose.org.yml) |
| Self-hosted / docs.aspose.org | [`selfhosted-docs.aspose.org.yml`](.github/workflows/selfhosted-docs.aspose.org.yml) |
| Self-hosted / kb.aspose.org | [`selfhosted-kb.aspose.org.yml`](.github/workflows/selfhosted-kb.aspose.org.yml) |
| Self-hosted / products.aspose.org | [`selfhosted-products.aspose.org.yml`](.github/workflows/selfhosted-products.aspose.org.yml) |
| Self-hosted / reference.aspose.org | [`selfhosted-reference.aspose.org.yml`](.github/workflows/selfhosted-reference.aspose.org.yml) |
| Self-hosted / releases.aspose.org | [`selfhosted-releases.aspose.org.yml`](.github/workflows/selfhosted-releases.aspose.org.yml) |
| Self-hosted / websites.aspose.org | [`selfhosted-websites.aspose.org.yml`](.github/workflows/selfhosted-websites.aspose.org.yml) |

### Deploy

| Workflow | File |
|---|---|
| Deploy / All | [`all.yml`](.github/workflows/all.yml) |
| Deploy / Change Scanner | [`change-scanner.yml`](.github/workflows/change-scanner.yml) |
| Deploy / Pipeline | [`deploy-pipeline.yml`](.github/workflows/deploy-pipeline.yml) |
| Deploy / Status Checker | [`deploy-status-checker.yml`](.github/workflows/deploy-status-checker.yml) |

### SEO

| Workflow | File |
|---|---|
| SEO / GSC Query Collector | [`gsc-query-collector.yml`](.github/workflows/gsc-query-collector.yml) |
| SEO / Analysis Pipeline | [`seo-analysis.yml`](.github/workflows/seo-analysis.yml) |
| SEO / Apply (Manual Gate) | [`seo-apply.yml`](.github/workflows/seo-apply.yml) |
| SEO / Schema A Keyword Refresh | [`seo-keyword-refresh.yml`](.github/workflows/seo-keyword-refresh.yml) |
| SEO / PR Review | [`seo-review.yml`](.github/workflows/seo-review.yml) |
| SEO / Token Liveness Check | [`seo-token-liveness.yml`](.github/workflows/seo-token-liveness.yml) |
| SEO / Weekly Analysis | [`seo-weekly-analysis.yml`](.github/workflows/seo-weekly-analysis.yml) |
| SEO / Submit Google Sitemap | [`submit-google-sitemap.yml`](.github/workflows/submit-google-sitemap.yml) |
| SEO / Submit Yandex Sitemap | [`submit-yandex-sitemap.yml`](.github/workflows/submit-yandex-sitemap.yml) |

### Monitor

| Workflow | File |
|---|---|
| Monitor / aspose.com Targets Watch (backlink registry drift detection) | [`aspose-com-targets-watch.yml`](.github/workflows/aspose-com-targets-watch.yml) |
| Monitor / Backlink Compliance Watch (full-site regression ratchet) | [`backlink-compliance-watch.yml`](.github/workflows/backlink-compliance-watch.yml) |
| Monitor / Onboarding Integrity Check (weekly) | [`ci-onboarding-integrity-weekly.yml`](.github/workflows/ci-onboarding-integrity-weekly.yml) |
| Monitor / Install Defect Sweep (durability) | [`install-literal-sweep.yml`](.github/workflows/install-literal-sweep.yml) |
| Monitor / Launch Dashboard (weekly) | [`launch-dashboard-weekly.yml`](.github/workflows/launch-dashboard-weekly.yml) |
| Monitor / Locale Table Parity (weekly) | [`locale-table-parity-weekly.yml`](.github/workflows/locale-table-parity-weekly.yml) |
| Monitor / Maven Publish Watcher | [`maven-publish-watcher.yml`](.github/workflows/maven-publish-watcher.yml) |
| Monitor / Package Publish Watch (pypi/nuget/npm/go/cargo) | [`package-publish-watch.yml`](.github/workflows/package-publish-watch.yml) |
| Monitor / Registry Watch (all registered package registries) | [`registry-watch.yml`](.github/workflows/registry-watch.yml) |
| Monitor / Upstream Drift | [`upstream-monitor.yml`](.github/workflows/upstream-monitor.yml) |

### Test

| Workflow | File |
|---|---|
| Test / Reference Shard Tests | [`reference-shard-tests.yml`](.github/workflows/reference-shard-tests.yml) |
| Test / llms Generator Tests | [`generator-tests.yml`](.github/workflows/generator-tests.yml) |
| Test / Governance Tests (Windows) | [`governance-tests-windows.yml`](.github/workflows/governance-tests-windows.yml) |
| Test / LLMs Output Regeneration (smoke test) | [`llms-generation.yml`](.github/workflows/llms-generation.yml) |

### Ops

| Workflow | File |
|---|---|
| Ops / Retire Stale Copies | [`retire-stale-copies.yml`](.github/workflows/retire-stale-copies.yml) |
| Ops / Runner Availability Watch | [`runner-availability-watch.yml`](.github/workflows/runner-availability-watch.yml) |
| Ops / Self-Hosted Host Probe | [`selfhosted-host-probe.yml`](.github/workflows/selfhosted-host-probe.yml) |
| Ops / Self-Hosted Runner Smoke Test | [`selfhosted-runner-smoke-test.yml`](.github/workflows/selfhosted-runner-smoke-test.yml) |
| Ops / Workflow Cost Telemetry | [`workflow-cost-telemetry.yml`](.github/workflows/workflow-cost-telemetry.yml) |
| Ops / Workflow Drift Watch | [`workflow-drift-watch.yml`](.github/workflows/workflow-drift-watch.yml) |
