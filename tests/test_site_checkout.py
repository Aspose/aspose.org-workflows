"""
The shared repository store of the self-hosted runners: .github/actions/site-checkout/checkout.sh.

Run from repo root (needs bash, git and flock, so Linux or WSL):
    python -m pytest tests/test_site_checkout.py -v
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / ".github" / "actions" / "site-checkout" / "checkout.sh"

pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("flock"), reason="needs a Linux shell with flock")


def git(folder, *args):
    command = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def commit(origin, path, text):
    (origin / path).parent.mkdir(parents=True, exist_ok=True)
    (origin / path).write_text(text)
    git(origin, "add", "-A")
    git(origin, "commit", "-qm", path)
    return git(origin, "rev-parse", "HEAD")


@pytest.fixture
def origin(tmp_path):
    folder = tmp_path / "origin"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    commit(folder, "configs/a.toml", "one")
    commit(folder, "content/x/page.md", "x")
    commit(folder, "content/y/page.md", "y")
    return folder


def environment(tmp_path, origin, **extra):
    env = dict(os.environ, SITE_URL=f"file://{origin}", SITE_STORE=str(tmp_path / "store.git"),
               SPARSE="configs\ncontent/x", FETCH_WAIT="0")
    env.update(extra)
    return env


def checkout(tmp_path, origin, workspace, **extra):
    workspace.mkdir(exist_ok=True)
    subprocess.run(["bash", str(SCRIPT)], cwd=workspace, check=True, env=environment(tmp_path, origin, **extra))


def files(workspace):
    return sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*")
                  if p.is_file() and ".git" not in p.parts)


def test_checks_out_only_the_patterns_with_full_history(tmp_path, origin):
    work = tmp_path / "work"
    checkout(tmp_path, origin, work)
    assert files(work) == ["configs/a.toml", "content/x/page.md"]
    assert git(work, "rev-list", "--count", "HEAD") == "3"


def test_workspace_borrows_objects_and_survives_a_wipe(tmp_path, origin):
    work = tmp_path / "work"
    checkout(tmp_path, origin, work)
    assert not list((work / ".git" / "objects" / "pack").glob("*.pack"))
    shutil.rmtree(work)
    checkout(tmp_path, origin, work)
    assert (work / "configs" / "a.toml").read_text() == "one"


def test_picks_up_new_commits_and_can_pin_an_old_one(tmp_path, origin):
    work = tmp_path / "work"
    old = git(origin, "rev-parse", "HEAD")
    checkout(tmp_path, origin, work)
    new = commit(origin, "configs/a.toml", "two")
    checkout(tmp_path, origin, work)
    assert git(work, "rev-parse", "HEAD") == new and (work / "configs" / "a.toml").read_text() == "two"
    checkout(tmp_path, origin, work, REF=old)
    assert (work / "configs" / "a.toml").read_text() == "one"


def test_leftovers_are_removed_but_kept_paths_stay(tmp_path, origin):
    work = tmp_path / "work"
    checkout(tmp_path, origin, work)
    for name in ("public/old.html", "_wf/script.py"):
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text("left over")
    checkout(tmp_path, origin, work, SPARSE="configs")
    assert files(work) == ["_wf/script.py", "configs/a.toml"]


def test_a_lock_left_by_a_cancelled_run_does_not_block(tmp_path, origin):
    checkout(tmp_path, origin, tmp_path / "work")
    (tmp_path / "store.git" / "refs" / "heads" / "main.lock").write_text("")
    commit(origin, "configs/a.toml", "two")
    checkout(tmp_path, origin, tmp_path / "work")


def test_two_runners_at_once(tmp_path, origin):
    running = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        running.append(subprocess.Popen(["bash", str(SCRIPT)], cwd=tmp_path / name,
                                        env=environment(tmp_path, origin)))
    assert [p.wait(timeout=120) for p in running] == [0, 0]
    assert files(tmp_path / "one") == files(tmp_path / "two")


def test_an_unreadable_source_fails_and_releases_the_lock(tmp_path, origin):
    work = tmp_path / "work"
    checkout(tmp_path, origin, work)
    with pytest.raises(subprocess.CalledProcessError):
        checkout(tmp_path, origin, work, SITE_URL=f"file://{tmp_path / 'missing'}")
    checkout(tmp_path, origin, work)



def test_a_fetch_that_drops_is_tried_again(tmp_path, origin):
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir()
    shim.write_text('#!/usr/bin/env bash\n'
                    'if [[ " $* " == *" fetch "* ]] && [ ! -e "$FAILED" ]; then touch "$FAILED"; exit 128; fi\n'
                    f'exec "{shutil.which("git")}" "$@"\n')
    shim.chmod(0o755)
    work = tmp_path / "work"
    checkout(tmp_path, origin, work, PATH=f"{shim.parent}{os.pathsep}{os.environ['PATH']}",
             FAILED=str(tmp_path / "failed"))
    assert (tmp_path / "failed").exists()
    assert (work / "configs" / "a.toml").read_text() == "one"
