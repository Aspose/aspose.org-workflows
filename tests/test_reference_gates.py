import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from reference_shard import acceptance, rollout, sidebar_gate  # noqa: E402

GOOD = dict(homes={"en": {"/imaging/go/"}}, status={"/imaging/go/": 200},
            sitemaps={"en": ["https://reference.aspose.org/imaging/go/probe/"]},
            keys={"imaging/go/probe/index.html"}, llms="[go](/imaging/go/)", previous={"en": ["/imaging/go/"]})


def test_acceptance_passes_on_a_complete_site():
    assert acceptance.judge(**GOOD)[0] == []


@pytest.mark.parametrize("change", [
    {"status": {"/imaging/go/": 404}},                  # a dead home link
    {"keys": set()},                                    # a sitemap address without a page
    {"llms": ""},                                       # a platform the LLM index does not name
    {"previous": {"en": ["/imaging/net/"]}},            # a home link that disappeared
    {"homes": {}, "sitemaps": {}},                      # nothing was read
])
def test_acceptance_fails(change):
    assert acceptance.judge(**{**GOOD, **change})[0]


def test_a_failing_gate_stops_the_rollout():
    started = []

    def start(group):
        started.append(group)
        return 1

    with pytest.raises(rollout.Failed, match="gate failed"):
        rollout.rollout(["a/x", "b/y"], start, [], ["check {family}"], run=lambda line, family: 1, say=lambda t: None)
    assert started == ["a/x"]


def test_a_failed_run_stops_before_the_gates():
    checked = []

    def start(group):
        raise rollout.Failed("run ended with failure")

    with pytest.raises(rollout.Failed):
        rollout.rollout(["a/x", "b/y"], start, [], ["g"], run=lambda *a: checked.append(a) or 0, say=lambda t: None)
    assert checked == []


def test_the_real_command_runner_reports_the_exit_code():
    assert rollout.command(f'"{sys.executable}" -c "raise SystemExit(3)"', "a") == 3


def test_dispatch_waits_for_an_idle_workflow_and_takes_only_its_own_run():
    listings = [
        [{"databaseId": 1, "status": "in_progress", "conclusion": "", "displayTitle": "someone else"}],
        [{"databaseId": 1, "status": "completed", "conclusion": "success", "displayTitle": "someone else"}],
        [{"databaseId": 1, "status": "completed", "conclusion": "success", "displayTitle": "someone else"}],
        [{"databaseId": 3, "status": "queued", "conclusion": "", "displayTitle": "reference staging a/y publish"},
         {"databaseId": 2, "status": "queued", "conclusion": "", "displayTitle": "reference staging a/x publish"}],
    ]
    dispatched = []

    def call(*args):
        if args[:2] == ("run", "list"):
            return json.dumps(listings.pop(0))
        if args[:2] == ("workflow", "run"):
            assert len(listings) == 1, "dispatched while the workflow was busy"
            dispatched.append(args)
            return ""
        return json.dumps({"status": "completed", "conclusion": "success"})

    assert rollout.dispatch("staging", "a/x", True, "sha", "main", call=call, sleep=lambda s: None) == 2
    assert len(dispatched) == 1


def test_a_network_fault_does_not_stop_a_read_but_a_dispatch_is_never_repeated():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        failed = len(calls) < 3
        return types.SimpleNamespace(returncode=int(failed), stdout="ok", stderr="TLS handshake timeout")

    assert rollout.gh("run", "view", "1", run=run, sleep=lambda s: None) == "ok"
    assert len(calls) == 3
    calls.clear()
    with pytest.raises(rollout.Failed, match="TLS"):
        rollout.gh("workflow", "run", "x.yml", run=run, sleep=lambda s: None)
    assert len(calls) == 1


def test_the_workflow_names_runs_as_rollout_expects():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows" / rollout.WORKFLOW).read_text(encoding="utf-8")
    name = next(line for line in text.splitlines() if line.startswith("run-name:"))
    assert "reference ${{ inputs.environment }} " in name
    assert "inputs.publish && 'publish' || 'dry run'" in name


def test_a_worse_family_page_fails_unless_its_translation_is_missing():
    before, after = {"en": [3, 0], "it": [0, 0], "de": [2, 5]}, {"en": [0, 0], "it": [0, 10], "de": [3, 5]}
    failures, accepted = sidebar_gate.worse(before, after, translated=lambda lang: lang != "it")
    assert [f.split(":")[0] for f in failures] == ["de"]
    assert [a.split(":")[0] for a in accepted] == ["it"]
