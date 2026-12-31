"""Publish several shard groups, one run each, and stop at the first run or gate that fails.

    python scripts/reference_shard/rollout.py --environment production --publish --content-sha SHA \
        --gate "python acceptance.py --environment production" 3d/java,3d/net barcode/python

A run is dispatched only when no run of the workflow is queued or running: GitHub keeps one waiting run per group, so
a second dispatch could replace someone else's. Each --gate command runs after each group ({family} is replaced by the
family of the group) and must exit 0. --before commands run first and must be able to run.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

WORKFLOW = "selfhosted-reference.aspose.org.yml"


class Failed(Exception):
    pass


def gh(*args: str, run=subprocess.run, sleep=time.sleep) -> str:
    """Reading is repeated through a network fault. A dispatch is not: it may have reached GitHub."""
    attempts = 20 if args[:2] in (("run", "list"), ("run", "view")) else 1
    for attempt in range(1, attempts + 1):
        result = run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
        if not result.returncode:
            return result.stdout
        if attempt < attempts:
            sleep(30)
    raise Failed(f"gh {' '.join(args[:3])}: {result.stderr.strip()[:300]}")


def title(environment: str, shards: str, publish: bool) -> str:
    """The run-name the workflow gives this dispatch."""
    return f"reference {environment} {shards} {'publish' if publish else 'dry run'}"


def runs(call) -> list[dict]:
    return json.loads(call("run", "list", "--workflow", WORKFLOW, "--limit", "15",
                           "--json", "databaseId,status,conclusion,displayTitle"))


def wait_idle(call, sleep) -> None:
    while any(run["status"] != "completed" for run in runs(call)):
        sleep(30)


def dispatch(environment: str, shards: str, publish: bool, sha: str, ref: str, call=gh, sleep=time.sleep) -> int:
    """Run one group to the end; its run id. Raises unless the run succeeded."""
    wait_idle(call, sleep)
    before = {run["databaseId"] for run in runs(call)}
    call("workflow", "run", WORKFLOW, "--ref", ref, "-f", f"environment={environment}", "-f", f"shard={shards}",
         "-f", f"publish={'true' if publish else 'false'}", "-f", f"content_sha={sha}")
    wanted = title(environment, shards, publish)
    for _ in range(60):
        sleep(5)
        mine = [r for r in runs(call) if r["databaseId"] not in before and r["displayTitle"] == wanted]
        if mine:
            break
    else:
        raise Failed(f"no run called {wanted!r} appeared")
    identifier = mine[0]["databaseId"]
    while True:
        state = json.loads(call("run", "view", str(identifier), "--json", "status,conclusion"))
        if state["status"] == "completed":
            break
        sleep(30)
    if state["conclusion"] != "success":
        raise Failed(f"run {identifier} for {shards} ended with {state['conclusion']}")
    return identifier


def command(line: str, family: str) -> int:
    return subprocess.run(line.replace("{family}", family), shell=True).returncode


def rollout(groups: list[str], start, before: list[str], gates: list[str], run=command, say=print) -> list[str]:
    """The groups that passed. Raises Failed at the first run or gate that does not."""
    done = []
    for group in groups:
        family = group.split("/")[0]
        for line in before:
            if run(line, family):
                raise Failed(f"{group}: the check before publishing could not run: {line}")
        say(f"== {group}: run {start(group)} succeeded")
        for line in gates:
            if run(line, family):
                raise Failed(f"{group}: gate failed: {line}")
        done.append(group)
        say(f"== {group}: all gates passed ({len(done)} of {len(groups)})")
    return done


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("groups", nargs="+", help="each: family/platform, several with commas")
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--content-sha", default="")
    parser.add_argument("--ref", default="main")
    parser.add_argument("--before", action="append", default=[])
    parser.add_argument("--gate", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        rollout(args.groups,
                lambda group: dispatch(args.environment, group, args.publish, args.content_sha, args.ref),
                args.before, args.gate, say=lambda text: print(text, flush=True))
    except Failed as error:
        print(f"STOPPED: {error}", flush=True)
        return 1
    print("ALL DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
