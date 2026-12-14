"""The run queue against the REAL bin/run_worker.sh: a local bare origin, a fake `claude`,
`gh` and `sudo` on PATH, real /proc. Every process a test starts is stopped by its PID.

The slot count reads only processes whose cwd is inside the sandbox, so workers that are
really running on the machine do not change the result.
"""

from __future__ import annotations

import getpass
import os
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_launcher import GIT_ID, GOOD, live_sandbox

ROOT = Path(__file__).resolve().parents[1]
QDIR = Path(os.environ.get("QUEUE_BIN", ROOT / "bin"))
APPROVED = "owner, chat: run it"

pytestmark = pytest.mark.skipif(
    shutil.which("flock") is None or not Path("/proc/self/cwd").exists(),
    reason="needs flock and /proc",
)

# argv0 "claude -p", nothing in the log: what a live text-mode run looks like
SILENT = 'exec -a "claude -p" sleep 300\n'
# a wrapper script: the process lives in the worktree, but its argv is not `claude -p`
WRAPPER = "exec sleep 300\n"
LIMIT = 'echo "You have hit your limit"\nexec -a "claude -p" sleep 300\n'

# `ps -o args=` / `ps -o pid=` limited to processes whose cwd is a sandbox worktree
SANDBOX_PS = """#!/usr/bin/env bash
for d in /proc/[0-9]*; do
    case "$(readlink "$d/cwd" 2> /dev/null)" in
        "$SANDBOX_WTS"/*)
            case "$*" in
                *pid=*) echo "${d#/proc/}" ;;
                *) tr '\\0' ' ' < "$d/cmdline" 2> /dev/null; echo ;;
            esac ;;
    esac
done
"""


def script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)
    return path


class Sandbox:
    def __init__(self, tmp: Path, claude: str = SILENT):
        self.tmp = tmp
        self.repo, self.wts, self.bin = live_sandbox(tmp)
        script(self.bin / "claude", claude)
        script(self.bin / "gh", "echo '[]'\n")
        script(self.bin / "sudo", '[ "$1" = -u ] && shift 2\nexec "$@"\n')
        ps = tmp / "sandbox_ps"
        ps.write_text(SANDBOX_PS)
        ps.chmod(0o755)
        self.qdir = tmp / "queue"
        self.brief = tmp / "brief.md"
        self.brief.write_text(GOOD)
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("AGENT_OPS_")},
            **GIT_ID,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "AGENT_OPS_QUEUE_DIR": str(self.qdir),
            "AGENT_OPS_REPO": str(self.repo),
            "AGENT_OPS_WT_ROOT": str(self.wts),
            "AGENT_OPS_PS_CMD": str(ps),
            "AGENT_OPS_GH_CMD": str(self.bin / "gh"),
            "SANDBOX_WTS": str(self.wts),
            "LIVENESS_WAIT": "2",
        }
        self.env.pop("ALLOW_EXPENSIVE", None)

    def q(self, *args: str, cwd: Path | None = None, **env: str):
        return subprocess.run(
            [sys.executable, str(QDIR / "run_queue.py"), *args],
            env={**self.env, **env},
            cwd=cwd or self.tmp,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def add(self, slug: str, model: str = "cheap", **env: str):
        return self.q(
            "add", slug, model, str(self.brief), "--approved", APPROVED, **env
        )

    def row(self, slug: str) -> dict[str, str]:
        for ln in (self.qdir / "tasks.tsv").read_text().splitlines():
            p = ln.split("\t")
            if not ln.startswith("#") and p[2] == slug:
                return {"model": p[3], "status": p[7], "reason": p[8]}
        raise AssertionError(f"no row {slug}")

    def paused(self) -> str:
        f = self.qdir / "paused"
        return f.read_text() if f.exists() else ""

    def live(self) -> dict[int, str]:
        """pid -> worktree name of every process whose cwd is a sandbox worktree."""
        found = {}
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                cwd = os.readlink(d / "cwd")
            except OSError:
                continue
            if cwd.startswith(str(self.tmp) + os.sep) and "/wt-" in cwd:
                found[int(d.name)] = Path(cwd).name
        return found

    def stop(self) -> None:
        for pid in self.live():  # only processes started inside this test's directory
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.fixture
def box(tmp_path):
    made: list[Sandbox] = []

    def make(claude: str = SILENT) -> Sandbox:
        made.append(Sandbox(tmp_path, claude))
        return made[-1]

    yield make
    for s in made:
        s.stop()


# ── a healthy run is not "failed" ────────────────────────────────────────────


def test_silent_live_run_is_launched(box):
    s = box()
    assert s.add("quiet").returncode == 0
    s.q("tick")
    assert s.row("quiet")["status"] == "launched", s.row("quiet")
    assert s.row("quiet")["reason"].startswith("ok ")
    assert list(s.live().values()) == ["wt-quiet"]
    assert not s.paused()


def test_launcher_timeout_with_a_live_worker_is_launched(box):
    s = box()
    s.add("slow")
    s.q("tick", LIVENESS_WAIT="60", AGENT_OPS_LAUNCH_TIMEOUT="8")
    row = s.row("slow")
    assert row["status"] == "launched", row
    assert row["reason"].startswith("ok ") and "TimeoutExpired" in row["reason"]
    assert list(s.live().values()) == ["wt-slow"]


def test_limit_with_a_live_worker_is_launched_but_not_done(box):
    s = box(LIMIT)
    s.add("limited")
    s.q("tick")
    row = s.row("limited")
    assert row["status"] == "launched", row
    assert not row["reason"].startswith("ok "), "slot_done must not fire on a limit"
    assert "usage limit" in s.paused()


# ── the slot limit holds ─────────────────────────────────────────────────────


def test_worker_user_variable_cannot_open_the_slot_limit(box):
    s = box()
    # a `ps` that, like the real one, shows our workers only under our own account
    me = getpass.getuser()
    body = SANDBOX_PS.split("\n", 1)[1]
    script(s.bin / "ps", f'[ "$2" = "{me}" ] || {{ echo /sbin/init; exit 0; }}\n{body}')
    del s.env["AGENT_OPS_PS_CMD"]
    for n in range(4):
        s.add(f"job{n}")
    s.q("tick", AGENT_OPS_WORKER_USER="root", AGENT_OPS_MAX_SLOTS="2")
    assert sorted(s.live().values()) == ["wt-job0", "wt-job1"]
    assert [s.row(f"job{n}")["status"] for n in range(4)] == [
        "launched",
        "launched",
        "queued",
        "queued",
    ]


def test_ps_rc1_with_no_output_means_no_processes(box):
    s = box()
    s.add("first")
    s.q("tick", AGENT_OPS_PS_CMD="false")
    assert s.row("first")["status"] == "launched", s.row("first")


def test_ps_error_with_a_message_keeps_every_slot_busy(box):
    s = box()
    s.add("first")
    broken = script(s.bin / "brokenps", "echo 'ps: bad option' >&2\nexit 1\n")
    s.q("tick", AGENT_OPS_PS_CMD=str(broken))
    assert s.row("first")["status"] == "queued"
    assert not s.live()


def test_unseen_worker_process_pauses_the_queue(box):
    s = box(WRAPPER)
    for n in range(4):
        s.add(f"job{n}")
    s.q("tick", AGENT_OPS_MAX_SLOTS="2")
    assert list(s.live().values()) == ["wt-job0"], "a second paid run was started"
    assert "job0" in s.paused()
    assert [s.row(f"job{n}")["status"] for n in range(1, 4)] == ["queued"] * 3
    s.q("tick", AGENT_OPS_MAX_SLOTS="2")  # still paused: nothing new
    assert len(s.live()) == 1


# ── models ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("model", ["haiku", "sonnet", "opus"])
def test_only_cheap_is_accepted_by_default(box, model):
    s = box()
    r = s.add("pricey", model)
    assert r.returncode == 1 and "AGENT_OPS_MODELS" in r.stdout, r.stdout


@pytest.mark.parametrize("model", ["haiku", "opus"])
def test_model_the_owner_enabled_really_starts(box, model):
    s = box()
    assert s.add("chosen", model, AGENT_OPS_MODELS=f"cheap,{model}").returncode == 0
    s.q("tick")
    assert s.row("chosen")["status"] == "launched", s.row("chosen")


def test_the_launchers_cheap_model_id_starts_without_the_flag(box):
    s = box()
    env = {"AGENT_OPS_CHEAP_MODEL": "my-small-model"}
    assert (
        s.add("own", "my-small-model", AGENT_OPS_MODELS="my-small-model").returncode
        == 0
    )
    seen = script(s.bin / "spy", 'echo "flag=${ALLOW_EXPENSIVE:-none}" > "$SPY"\n')
    s.q("tick", AGENT_OPS_RUN_CMD=str(seen), SPY=str(s.tmp / "spy.txt"), **env)
    assert (s.tmp / "spy.txt").read_text() == "flag=none\n"


# ── gh, paths, permissions ───────────────────────────────────────────────────


def test_missing_gh_is_named_in_ls(box):
    s = box()
    s.add("waiting")
    s.q("tick", AGENT_OPS_GH_CMD=str(s.tmp / "no-such-gh"))
    assert s.row("waiting")["status"] == "queued"
    out = s.q("ls").stdout
    assert "gh did not answer" in out, out


def test_noise_on_stderr_does_not_break_gh_json(box):
    s = box()
    script(s.bin / "gh", "echo 'warning: a new release is available' >&2\necho '[]'\n")
    s.add("noisy")
    s.q("tick")
    assert s.row("noisy")["status"] == "launched", s.row("noisy")


def test_tick_from_a_subdirectory_uses_the_git_toplevel(box):
    s = box()
    sub = s.repo / "deep" / "er"
    sub.mkdir(parents=True)
    del s.env["AGENT_OPS_REPO"], s.env["AGENT_OPS_WT_ROOT"]
    s.env["SANDBOX_WTS"] = str(s.tmp)
    s.add("nested")
    s.q("tick", cwd=sub)
    assert s.row("nested")["status"] == "launched", s.row("nested")
    assert (s.tmp / "wt-nested").is_dir()
    s.q("tick", cwd=sub)
    assert "busy " in s.q("stale", cwd=sub).stdout, "the live run was not found"


@pytest.mark.parametrize("entry", ["cli", "dispatcher"])
def test_queue_files_are_private(box, entry):
    s = box()
    old = os.umask(0o002)
    try:
        if entry == "dispatcher":
            subprocess.run(
                ["bash", str(QDIR / "dispatcher.sh")],
                env={**s.env, "DISPATCH_ONCE": "1"},
                cwd=s.tmp,
                capture_output=True,
                timeout=60,
                check=True,
            )
        s.add("private")
        s.q("pause", "look")
    finally:
        os.umask(old)
    assert stat.S_IMODE(s.qdir.stat().st_mode) == 0o700
    modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in s.qdir.iterdir()}
    assert modes and set(modes.values()) == {0o600}, modes


def test_dispatcher_without_flock_fails_loudly(box):
    s = box()
    tools = s.tmp / "tools"
    tools.mkdir()
    for name in ("bash", "mkdir", "dirname", "date", "sleep", "chmod"):
        (tools / name).symlink_to(shutil.which(name))
    (tools / "python3").symlink_to(sys.executable)
    r = subprocess.run(
        [str(tools / "bash"), str(QDIR / "dispatcher.sh")],
        env={**s.env, "PATH": str(tools), "DISPATCH_ONCE": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode != 0, r.stdout
    assert "flock not found" in r.stderr and "already running" not in r.stdout


# ── the shipped tree ─────────────────────────────────────────────────────────


def test_bin_on_pythonpath_does_not_shadow_the_stdlib():
    code = (
        "import asyncio, concurrent.futures.thread, logging.handlers\n"
        "asyncio.run(asyncio.to_thread(print, 'fine'))\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(QDIR), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == 0 and r.stdout == "fine\n", r.stderr


@pytest.mark.parametrize("broken", ["run_worker.sh", "dispatcher.sh"])
def test_ci_shell_syntax_step_checks_every_script(tmp_path, broken):
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    step = ci.split("- name: Shell syntax\n", 1)[1].split("- name:", 1)[0]
    cmd = step.split("run:", 1)[1].strip().lstrip("|").strip()
    cmd = "\n".join(ln.strip() for ln in cmd.splitlines())
    shutil.copytree(ROOT / "bin", tmp_path / "bin")
    (tmp_path / "bin" / broken).write_text("if then\n")
    r = subprocess.run(
        ["bash", "-e", "-c", cmd], cwd=tmp_path, capture_output=True, check=False
    )
    assert r.returncode != 0, f"broken {broken} passed: {cmd}"
