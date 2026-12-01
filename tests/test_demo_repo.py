"""The demo repository of the live terminal is built by a script; it must be reproducible and must hold the broken cases."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "demo" / "make_demo_repo.sh"
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def build(target: Path) -> None:
    subprocess.run(
        ["sh", str(SCRIPT), str(target)], check=True, env=ENV, capture_output=True
    )


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=ENV,
    ).stdout.strip()


def test_demo_repo_is_reproducible_and_has_three_commits(tmp_path):
    build(tmp_path / "a")
    build(tmp_path / "b")
    assert git(tmp_path / "a", "rev-parse", "HEAD") == git(
        tmp_path / "b", "rev-parse", "HEAD"
    )
    assert git(tmp_path / "a", "log", "--format=%s").splitlines() == [
        "speed up div with integer division",
        "add calc.div with a test",
        "add calc.add with a test",
    ]
    assert git(tmp_path / "a", "rev-parse", "--abbrev-ref", "HEAD") == "worker/demo"
    assert git(tmp_path / "a", "status", "--porcelain") == ""


def test_demo_repo_is_synthetic(tmp_path):
    build(tmp_path / "r")
    log = git(tmp_path / "r", "log", "--format=%an <%ae> %cn <%ce>")
    assert set(re.findall(r"<([^>]+)>", log)) == {"noreply@demo.invalid"}


def test_last_commit_is_red_and_the_one_before_is_green(tmp_path):
    repo = tmp_path / "r"
    build(repo)

    def run():
        return subprocess.run(
            [sys.executable, "-m", "unittest", "-q"],
            cwd=repo,
            capture_output=True,
            text=True,
            env={**ENV, "PYTHONDONTWRITEBYTECODE": "1"},
            check=False,
        )

    red = run()
    assert red.returncode != 0 and "AssertionError: 3 != 3.5" in red.stderr
    git(repo, "checkout", "-q", "HEAD~1")
    assert run().returncode == 0


def test_stop_gate_refuses_on_the_red_commit(tmp_path):
    repo = tmp_path / "r"
    build(repo)
    env = {
        **ENV,
        "AGENT_OPS_GATE_CMD": f"{sys.executable} -m unittest -q",
        "AGENT_OPS_STATE_DIR": str(tmp_path / "st"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    r = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "stop_gate.py")],
        input=json.dumps({"cwd": str(repo), "session_id": "t"}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and "gate FAILED" in out["reason"]


def test_try_bundle_is_current():
    r = subprocess.run(
        [sys.executable, str(ROOT / "bin" / "build_try_bundle.py"), "--check"],
        check=False,
    )
    assert r.returncode == 0, "run: python3 bin/build_try_bundle.py"


def test_recorded_session_matches_the_demo_head(tmp_path):
    """The transcript on try.html was recorded in the guest: its commit id is the one this script builds."""
    repo = tmp_path / "r"
    build(repo)
    page = (ROOT / "site" / "try.html").read_text(encoding="utf-8")
    assert f"gate FAILED on {git(repo, 'rev-parse', '--short', 'HEAD')}" in page
