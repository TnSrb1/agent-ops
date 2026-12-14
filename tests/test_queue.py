"""Run queue (bin/run_queue.py + bin/dispatcher.sh): the real scripts on a temporary queue
directory with fake run command / ps / gh / processes. Nothing is mocked inside Python.

QUEUE_BIN is the directory holding run_queue.py and dispatcher.sh (mutation runs point it at a damaged copy).
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QDIR = Path(os.environ.get("QUEUE_BIN", ROOT / "bin"))
Q = QDIR / "run_queue.py"
APPROVED = "owner, chat 09.11: build the dispatcher"

pytestmark = pytest.mark.skipif(shutil.which("flock") is None, reason="no flock")

FAKE_GH = """#!/usr/bin/env bash
# fake gh: behaviour comes from files in $FAKE_DIR
[ -e "$FAKE_DIR/gh_fail" ] && { echo "network down" >&2; exit 1; }
case "$1 $2" in
  "pr view") cat "$FAKE_DIR/gh_pr_$3" 2>/dev/null || echo OPEN ;;
  "pr list") : > "$FAKE_DIR/gh_started"; echo "$*" >> "$FAKE_DIR/gh_calls"
             [ -e "$FAKE_DIR/gh_delay" ] && sleep "$(cat "$FAKE_DIR/gh_delay")"
             h=""; while [ $# -gt 0 ]; do [ "$1" = --head ] && h=$2; shift; done
             cat "$FAKE_DIR/gh_list_${h##*/}" 2>/dev/null || echo '[]' ;;
  "api repos"*|"api "*) p=${2#*/contents/}; p=${p%%\\?*}
             [ -e "$FAKE_DIR/gh_main_${p//\\//_}" ] ;;
  *) exit 2 ;;
esac
"""

FAKE_RUN = """#!/usr/bin/env bash
echo "$1 $2 expensive=${ALLOW_EXPENSIVE:-}" >> "$FAKE_DIR/run.log"
[ -e "$FAKE_DIR/run_out" ] && cat "$FAKE_DIR/run_out"
[ -e "$FAKE_DIR/run_rc" ] && [ "$(cat "$FAKE_DIR/run_rc")" != 0 ] && exit "$(cat "$FAKE_DIR/run_rc")"
echo "claude -p --model $2 $1" >> "$FAKE_DIR/ps.txt"
printf '%s\\t%s\\t%s\\n' 100 "$FAKE_DIR/wt/wt-$1" "claude -p x" >> "$FAKE_DIR/procs.tsv"
exit 0
"""


class Env:
    def __init__(self, tmp: Path):
        self.d = tmp / "fake"
        self.d.mkdir()
        self.qdir = tmp / "queue"
        (self.d / "wt").mkdir()
        for name, body in (("gh", FAKE_GH), ("run", FAKE_RUN)):
            p = self.d / name
            p.write_text(body)
            p.chmod(0o755)
        (self.d / "ps.txt").write_text("")
        (self.d / "procs.tsv").write_text("")
        self.brief = tmp / "brief.md"
        self.brief.write_text("# TASK\n" + "x" * 300)
        self.env = {
            **{k: v for k, v in os.environ.items() if k not in ("STALE_KILL",)},
            "AGENT_OPS_QUEUE_DIR": str(self.qdir),
            "AGENT_OPS_MAX_SLOTS": "3",  # scenarios assume 3 slots; the default of 2 has its own test
            "FAKE_DIR": str(self.d),
            "AGENT_OPS_RUN_CMD": str(self.d / "run"),
            "AGENT_OPS_GH_CMD": str(self.d / "gh"),
            "AGENT_OPS_PS_CMD": f"cat {self.d}/ps.txt",
            "AGENT_OPS_PROCS_CMD": f"cat {self.d}/procs.tsv",
            "AGENT_OPS_WT_ROOT": str(self.d / "wt"),
            "AGENT_OPS_GIT_CMD": "git",
            "DISPATCH_ONCE": "1",
        }

    def q(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(Q), *args],
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def add(
        self, slug: str, prio: int = 1, model: str = "cheap", after: str = "-"
    ) -> subprocess.CompletedProcess:
        return self.q(
            "add",
            slug,
            model,
            str(self.brief),
            "--prio",
            str(prio),
            "--after",
            after,
            "--approved",
            APPROVED,
        )

    def tick(self, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(QDIR / "dispatcher.sh")],
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def runs(self) -> list[str]:
        f = self.d / "run.log"
        return (
            [ln.split()[0] for ln in f.read_text().splitlines()] if f.exists() else []
        )

    def rows(self) -> dict[str, list[str]]:
        out = {}
        for ln in (self.qdir / "tasks.tsv").read_text().splitlines():
            if ln and not ln.startswith("#"):
                p = ln.split("\t")
                out[p[2]] = p
        return out

    def busy(self, n: int) -> None:
        (self.d / "ps.txt").write_text(
            "".join(f"claude -p --model cheap other{i}\n" for i in range(n))
        )

    def log(self) -> str:
        f = self.qdir / "dispatcher.log"
        return f.read_text() if f.exists() else ""


@pytest.fixture()
def e(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_priority_beats_seq(e: Env):
    e.busy(2)  # one free slot: exactly one run starts
    e.add("late-low", prio=2)
    e.add("urgent", prio=0)
    e.add("mid", prio=1)
    e.tick()
    assert e.runs() == ["urgent"]


def test_fifo_within_priority(e: Env):
    e.busy(2)
    for s in ("a-one", "b-two", "c-three"):
        e.add(s)
    e.tick()
    assert e.runs() == ["a-one"]


def test_prio_and_before_change_order(e: Env):
    e.busy(2)
    for s in ("a-one", "b-two", "c-three"):
        e.add(s)
    assert e.q("prio", "c-three", "0").returncode == 0
    ls = e.q("ls").stdout
    assert ls.index("c-three") < ls.index("a-one") < ls.index("b-two")
    assert e.q("before", "b-two", "a-one").returncode == 0
    ls = e.q("ls").stdout
    assert ls.index("c-three") < ls.index("b-two") < ls.index("a-one")
    assert "NEXT" in next(ln for ln in ls.splitlines() if "c-three" in ln)
    e.tick()
    assert e.runs() == ["c-three"]


def test_unmet_after_does_not_block_next(e: Env):
    e.busy(2)
    e.add("waits", prio=0, after="pr_merged:77")
    e.add("goes", prio=1)
    (e.d / "gh_pr_77").write_text("OPEN\n")
    e.tick()
    assert e.runs() == ["goes"]
    assert "pr_merged:77" in next(
        ln for ln in e.q("ls").stdout.splitlines() if "waits" in ln
    )


def test_after_met_conditions(e: Env):
    e.busy(2)
    (e.d / "gh_pr_77").write_text("MERGED\n")
    e.add("by-pr", prio=0, after="pr_merged:77")
    e.tick()
    assert e.runs() == ["by-pr"]
    # file_in_main: no file, waits; file present, goes
    e.busy(2)
    e.add("by-file", prio=0, after="file_in_main:src/x.py")
    e.tick()
    assert e.runs() == ["by-pr"]
    (e.d / "gh_main_src_x.py").write_text("")
    e.tick()
    assert e.runs() == ["by-pr", "by-file"]


def test_slug_done(e: Env):
    e.busy(0)
    e.add("first")
    e.add("second", prio=0, after="slug_done:first")
    e.tick()  # first starts, its process is visible; second waits
    assert e.runs() == ["first"]
    e.tick()
    assert e.runs() == ["first"]
    (e.d / "procs.tsv").write_text("")  # first has exited, status=launched
    e.tick()
    assert e.runs() == ["first", "second"]


def test_three_busy_slots_no_launch(e: Env):
    e.busy(3)
    e.add("x-task")
    e.tick()
    assert e.runs() == []
    assert e.rows()["x-task"][7] == "queued"


def test_pause_blocks_and_resume(e: Env):
    e.add("x-task")
    e.q("pause", "manual pause")
    e.tick()
    assert e.runs() == []
    assert "NEXT (paused)" in e.q("ls").stdout
    e.q("resume")
    e.tick()
    assert e.runs() == ["x-task"]


def test_limit_output_autopauses(e: Env):
    (e.d / "run_out").write_text("FAIL: usage limit reached, see run.log\n")
    (e.d / "run_rc").write_text("1")
    e.add("first")
    e.add("second")
    e.tick()
    assert (e.qdir / "paused").exists()
    assert "auto-pause" in e.log()
    e.tick()
    assert e.runs() == ["first"]  # paused: the second does not start


def test_failure_marks_failed_and_queue_continues(e: Env):
    (e.d / "run_out").write_text("FAIL: brief is empty\n")
    (e.d / "run_rc").write_text("1")
    e.add("bad-one")
    e.add("good-one")
    e.tick()
    rows = e.rows()
    assert (
        rows["bad-one"][7] == "failed" and "FAIL: brief is empty" in rows["bad-one"][8]
    )
    (e.d / "run_rc").write_text("0")
    # after a failure the queue goes on in the same pass
    assert e.runs() == ["bad-one", "good-one"]
    e.tick()
    assert e.runs() == ["bad-one", "good-one"]  # failed is not retried


def test_merged_pr_is_skipped(e: Env):
    (e.d / "gh_list_merged-one").write_text('[{"number": 5, "state": "MERGED"}]')
    e.add("merged-one", prio=0)
    e.add("other")
    e.tick()
    r = e.rows()["merged-one"]
    assert r[7] == "skipped" and "MERGED" in r[8]
    assert e.runs() == ["other"]


def test_short_brief_fails_and_live_slug_skipped(e: Env):
    e.add("tiny")
    e.brief.write_text("short")
    e.tick()
    assert e.rows()["tiny"][7] == "failed"
    e.brief.write_text("# TASK\n" + "x" * 300)
    e.add("running")
    (e.d / "procs.tsv").write_text(f"7\t{e.d}/wt/wt-running\tclaude -p x\n")
    e.tick()
    assert e.rows()["running"][7] == "skipped" and e.runs() == []


def test_add_requires_approved_and_refuses_duplicate(e: Env):
    r = e.q("add", "no-ok", "cheap", str(e.brief))
    assert r.returncode != 0 and "--approved" in r.stdout
    assert not (e.qdir / "tasks.tsv").exists()
    assert e.add("dup-one").returncode == 0
    assert e.add("dup-one").returncode != 0
    assert (
        e.q("add", "bad-model", "gpt", str(e.brief), "--approved", "x").returncode != 0
    )


def test_expensive_model_sets_allow_expensive(e: Env):
    e.env["AGENT_OPS_MODELS"] = "cheap,opus"  # the owner enables it
    e.add("pricey", model="opus")
    e.tick()
    assert "pricey opus expensive=1" in (e.d / "run.log").read_text()


def test_parallel_adds_lose_nothing(e: Env):
    n = 12
    res: list[int] = []

    def go(i: int) -> None:
        res.append(e.add(f"par-{i}").returncode)

    ts = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert res == [0] * n
    rows = e.rows()
    assert len(rows) == n
    assert len({r[1] for r in rows.values()}) == n  # seq values are unique


def test_second_dispatcher_exits(e: Env):
    e.qdir.mkdir()
    holder = subprocess.Popen(
        ["bash", "-c", f'exec 8>"{e.qdir}/.dispatcher.lock"; flock -n 8 && sleep 20']
    )
    try:
        time.sleep(0.5)
        e.add("x-task")
        r = e.tick()
        assert "already running" in r.stdout and e.runs() == []
    finally:
        holder.kill()


def test_gh_error_means_condition_not_met(e: Env):
    e.busy(2)
    e.add("waits", prio=0, after="pr_merged:77")
    (e.d / "gh_pr_77").write_text("MERGED\n")
    (e.d / "gh_fail").write_text("")
    e.tick()
    assert e.runs() == [] and "condition not met" in e.log()
    (e.d / "gh_fail").unlink()
    e.tick()
    assert e.runs() == ["waits"]


# ───────────── stale ─────────────


def _repo(e: Env, slug: str, age_min: int, report: bool = True) -> Path:
    """A worktree-like clone with an origin; the last commit is age_min minutes old."""
    wt = e.d / "wt" / f"wt-{slug}"
    origin = e.d / f"origin-{slug}.git"

    def run(*a, **k):
        return subprocess.run(
            a, cwd=wt, check=True, capture_output=True, text=True, **k
        )

    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    wt.mkdir(parents=True)
    run("git", "init", "-q", "-b", f"worker/{slug}")
    run("git", "remote", "add", "origin", str(origin))
    if report:
        (wt / "docs" / "reports").mkdir(parents=True)
        (wt / "docs" / "reports" / f"REPORT_{slug}.md").write_text("r")
    else:
        (wt / "f").write_text("f")
    date = f"{int(time.time()) - age_min * 60} +0000"
    run("git", "add", "-A")
    run(
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-qm",
        "c",
        env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
    )
    run("git", "push", "-q", "origin", f"worker/{slug}")
    return wt


def _launched(e: Env, slug: str, pid: int, extra_procs: str = "") -> None:
    assert e.add(slug).returncode == 0
    e.tick()  # the fake run command writes its own procs; overwrite with our pid
    (e.d / "procs.tsv").write_text(
        f"{pid}\t{e.d}/wt/wt-{slug}\tclaude -p x\n{extra_procs}"
    )
    (e.d / f"gh_list_{slug}").write_text('[{"number": 9, "state": "OPEN"}]')


def test_stale_detects_finished_run(e: Env):
    _repo(e, "done-one", 30)
    _launched(e, "done-one", 4242)
    out = e.q("stale").stdout
    assert out.startswith("STALE done-one pid=4242"), out


def test_stale_waiting_for_gate_is_not_finished(e: Env):
    _repo(e, "gate-wait", 30)
    gate = f"555\t{e.d}/wt/wt-gate-wait\tbash scripts/gate.sh\n"
    _launched(e, "gate-wait", 4243, gate)
    out = e.q("stale").stdout
    assert out.startswith("busy  gate-wait") and "gate" in out, out


def test_stale_other_conditions_block(e: Env):
    _repo(e, "fresh", 3)
    _launched(e, "fresh", 4244)
    assert e.q("stale").stdout.startswith("busy  fresh")
    _repo(e, "no-report", 30, report=False)
    _launched(e, "no-report", 4245)
    (e.d / "procs.tsv").write_text(f"4245\t{e.d}/wt/wt-no-report\tclaude -p x\n")
    assert "REPORT" in e.q("stale").stdout
    (e.d / "gh_list_no-report").write_text("[]")


def test_stale_kill_only_with_flag_and_clean_tree(e: Env):
    wt = _repo(e, "kill-me", 30)
    victim = subprocess.Popen(["sleep", "60"])
    try:
        _launched(e, "kill-me", victim.pid)
        e.q("stale")
        assert victim.poll() is None  # kill is off by default
        (wt / "dirty").write_text("x")
        subprocess.run(["git", "add", "dirty"], cwd=wt, check=True)
        e.q("stale", STALE_KILL="1")
        assert victim.poll() is None  # dirty index: no kill
        subprocess.run(["git", "reset", "-q", "dirty"], cwd=wt, check=True)
        (wt / "dirty").unlink()
        e.q("stale", STALE_KILL="1")
        assert victim.wait(timeout=10) == -signal.SIGTERM
    finally:
        victim.kill()


def test_stale_procs_failure_never_kills(e: Env):
    _repo(e, "kill-blind", 30)
    victim = subprocess.Popen(["sleep", "60"])
    try:
        _launched(e, "kill-blind", victim.pid)
        # processes not obtained (rc!=0): "no process" does not mean "safe to release"
        e.q("stale", STALE_KILL="1", AGENT_OPS_PROCS_CMD="false")
        assert victim.poll() is None
        assert (
            "KILLED"
            not in e.q("stale", STALE_KILL="1", AGENT_OPS_PROCS_CMD="false").stdout
        )
    finally:
        victim.kill()


# ───────────── atomic claim of a task ─────────────


def _tsv_rows(e: Env) -> list[list[str]]:
    return [
        ln.split("\t")
        for ln in (e.qdir / "tasks.tsv").read_text().splitlines()
        if ln and not ln.startswith("#")
    ]


def _tick_in_window(e: Env, action: list[str]) -> None:
    """tick stalls in `gh pr list` (3 s); run the action in that window; wait for the tick to end."""
    (e.d / "gh_delay").write_text("3")
    p = subprocess.Popen(
        [sys.executable, str(Q), "tick"],
        env=e.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        for _ in range(100):
            if (e.d / "gh_started").exists():
                break
            time.sleep(0.1)
        assert (e.d / "gh_started").exists(), "tick never reached gh"
        assert e.q(*action).returncode == 0
        p.communicate(timeout=60)
    finally:
        p.kill()


def test_drop_in_window_does_not_run(e: Env):
    e.add("dropped-one")
    _tick_in_window(e, ["drop", "dropped-one", "in window"])
    assert e.runs() == []
    r = e.rows()["dropped-one"]
    assert r[7] == "skipped" and r[8].startswith("dropped:")


def test_pause_in_window_does_not_run(e: Env):
    e.add("paused-one")
    _tick_in_window(e, ["pause", "in window"])
    assert e.runs() == []
    assert e.rows()["paused-one"][7] == "queued"


def test_parallel_ticks_launch_once(e: Env):
    e.add("only-one")
    (e.d / "gh_delay").write_text("1")
    ps = [
        subprocess.Popen(
            [sys.executable, str(Q), "tick"],
            env=e.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(2)
    ]
    for p in ps:
        p.communicate(timeout=60)
    assert e.runs() == ["only-one"]


def test_ps_failure_means_slots_busy(e: Env):
    e.add("x-task")
    # rc=1 without output is how ps says "no processes"; any other failure is unknown
    e.tick(AGENT_OPS_PS_CMD="bash -c 'exit 2'")
    assert e.runs() == []
    assert e.rows()["x-task"][7] == "queued"
    assert "ps" in e.log()


def test_slug_done_needs_confirmed_start(e: Env):
    e.add("first")
    e.add("second", prio=0, after="slug_done:first")
    e.busy(0)
    # q died between the claim and the run command: launched, reason "start ..."
    tsv = e.qdir / "tasks.tsv"
    lines = tsv.read_text().splitlines()
    p = lines[1].split("\t")
    p[7], p[8] = "launched", "start 2026-11-09T00:00:00Z"
    lines[1] = "\t".join(p)
    tsv.write_text("\n".join(lines) + "\n")
    e.tick()
    assert e.runs() == []
    assert "start not confirmed" in e.q("ls").stdout


def _predecessor_ok(e: Env, slug: str) -> None:
    """Predecessor: launched + reason "ok ..." (start confirmed), no process."""
    tsv = e.qdir / "tasks.tsv"
    lines = tsv.read_text().splitlines()
    for i, ln in enumerate(lines):
        p = ln.split("\t")
        if len(p) > 8 and p[2] == slug:
            p[7], p[8] = "launched", "ok 2026-11-09T00:00:00Z"
            lines[i] = "\t".join(p)
    tsv.write_text("\n".join(lines) + "\n")


def test_procs_failure_does_not_open_dependent(e: Env):
    e.busy(0)
    e.add("first")
    e.add("second", prio=0, after="slug_done:first")
    _predecessor_ok(e, "first")
    e.tick(AGENT_OPS_PROCS_CMD="false")  # ps/procs fails: processes unknown
    assert e.runs() == []
    assert e.rows()["second"][7] == "queued"
    assert "procs" in e.log()


def test_procs_healthy_predecessor_ok_dependent_starts(e: Env):
    e.busy(0)
    e.add("first")
    e.add("second", prio=0, after="slug_done:first")
    _predecessor_ok(e, "first")
    e.tick()  # counterfactual: procs healthy, the predecessor has no process
    assert e.runs() == ["second"]


def test_procs_healthy_no_predecessor_starts(e: Env):
    e.busy(0)
    e.add("solo")
    e.tick(AGENT_OPS_PROCS_CMD="false")
    assert e.runs() == []  # a procs failure blocks the launch even without dependencies
    e.tick()
    assert e.runs() == ["solo"]


def test_result_lands_on_new_row_after_readd(e: Env):
    e.add("again-one")
    e.tick()
    (e.d / "procs.tsv").write_text("")
    (e.d / "ps.txt").write_text("")
    e.add("again-one")
    e.tick()
    rows = _tsv_rows(e)
    assert [r[1] for r in rows] == ["1", "2"]
    assert rows[0][7] == "launched" and rows[0][8].startswith("ok ")
    assert rows[1][7] == "launched" and rows[1][8].startswith("ok ")
    assert e.runs() == ["again-one", "again-one"]


def test_add_rejects_bad_input(e: Env):
    bad = e.q("add", "nl-one", "cheap", "/tmp/a\nb.md", "--approved", APPROVED)
    assert bad.returncode == 1 and "FAIL" in bad.stdout
    bad = e.q("add", "tab-one", "cheap", "/tmp/a\tb.md", "--approved", APPROVED)
    assert bad.returncode == 1 and "FAIL" in bad.stdout
    bad = e.q("add", "-dash", "cheap", str(e.brief), "--approved", APPROVED)
    assert bad.returncode == 1 and "FAIL" in bad.stdout
    assert e.add("fine-one").returncode == 0
    assert e.q("ls").returncode == 0
    b = e.q("before", "fine-one", "fine-one")
    assert b.returncode == 1 and "Traceback" not in b.stderr and "FAIL" in b.stdout
    e.tick()
    assert e.runs() == ["fine-one"]


FAKE_PS = """#!/usr/bin/env bash
[ -e "$FAKE_DIR/ps_rc" ] && exit "$(cat "$FAKE_DIR/ps_rc")"
exec /bin/ps -u "$(id -u)" -o pid=
"""


def _real_procs(e: Env) -> None:
    """The real procs() branch: no AGENT_OPS_PROCS_CMD, `ps` is a stub on PATH."""
    bindir = e.d / "bin"
    bindir.mkdir()
    (bindir / "ps").write_text(FAKE_PS)
    (bindir / "ps").chmod(0o755)
    e.env.pop("AGENT_OPS_PROCS_CMD")
    e.env["PATH"] = f"{bindir}:{e.env['PATH']}"


def _live_predecessor(e: Env, slug: str) -> subprocess.Popen:
    wtd = e.d / "wt" / f"wt-{slug}"
    wtd.mkdir(exist_ok=True)
    return subprocess.Popen(
        ["bash", "-c", 'exec -a "claude -p x" sleep 60'],
        cwd=wtd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_real_procs_ps_failure_is_unknown_not_empty(e: Env):
    e.add("first")
    e.add("second", prio=0, after="slug_done:first")
    e.tick()  # first was started by the fake run command (procs through AGENT_OPS_PROCS_CMD)
    assert e.runs() == ["first"]
    assert e.rows()["first"][8].startswith("ok ")
    _real_procs(e)
    live = _live_predecessor(e, "first")
    try:
        time.sleep(0.3)
        (e.d / "ps_rc").write_text(
            "2"
        )  # ps failed (rc=1 and silence means "no processes")
        e.tick()
        assert e.runs() == ["first"]
        assert e.rows()["second"][7] == "queued"
        assert "procs rc=2" in e.log()
        # ps healthy, predecessor alive: the dependent still waits
        (e.d / "ps_rc").unlink()
        e.tick()
        assert e.runs() == ["first"]
        assert e.rows()["second"][7] == "queued"
    finally:
        live.kill()
        live.wait()
    # counterfactual: ps healthy, no predecessor: the dependent starts
    e.tick()
    assert e.runs() == ["first", "second"]
    assert e.rows()["second"][7] == "launched"


def test_max_slots_default_is_two(e: Env):
    """Without AGENT_OPS_MAX_SLOTS the queue does not start a third run."""
    del e.env["AGENT_OPS_MAX_SLOTS"]
    e.busy(2)
    e.add("x-task")
    e.tick()
    assert e.runs() == []
    e.busy(1)
    e.tick()
    assert e.runs() == ["x-task"]


def test_branch_prefix_is_configurable(e: Env):
    """gh is asked about <prefix><slug>; the default prefix is worker/."""
    e.add("pfx-one")
    e.tick()
    e.add("pfx-two")
    e.tick(AGENT_OPS_BRANCH_PREFIX="team/")
    calls = (e.d / "gh_calls").read_text()
    assert "--head worker/pfx-one" in calls
    assert "--head team/pfx-two" in calls


def test_no_project_specific_names():
    """The core carries no host, account or repository of the project it was extracted from."""
    for name in ("run_queue.py", "dispatcher.sh"):
        body = (QDIR / name).read_text(encoding="utf-8")
        for bad in (
            "tender" + "srb",
            "Tn" + "Srb1",
            "/ho" + "me/",
            "sudo -u " + "claude",
        ):
            assert bad not in body, (name, bad)
        assert not any("\u0400" <= ch <= "\u04ff" for ch in body), name


def test_stdlib_queue_not_shadowed(e: Env):
    """The script is named run_queue.py: its own directory must not hide the stdlib module."""
    r = subprocess.run(
        [sys.executable, str(Q), "ls"],
        env=e.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0 and "slots:" in r.stdout
