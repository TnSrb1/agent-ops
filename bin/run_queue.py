#!/usr/bin/env python3
"""run_queue.py - one queue of worker runs (CLI + dispatcher logic). Stdlib only.

The queue directory holds tasks.tsv, dispatcher.log, a `paused` flag and lock files.
A row is: prio seq slug model brief after approved status reason (tab separated).
Run it as the human owner of the spend, not as the worker account.

Spend invariant: a row enters the queue only with --approved "<who agreed, where>". Only the
cheap model is accepted unless the owner lists others in AGENT_OPS_MODELS; such a row runs
with ALLOW_EXPENSIVE=1 because the row says so. A usage limit, a launcher that finds no
worker process or a launcher that times out pauses the whole queue until `resume`.

Linux only: liveness is read from /proc, and the dispatcher needs flock.

Configuration (environment; every default is safe for a plain single-user machine):
  AGENT_OPS_QUEUE_DIR     queue directory, kept mode 0700    (default: ~/.agent-ops/queue)
  AGENT_OPS_REPO          main clone, where gh runs          (default: git toplevel of the cwd)
  AGENT_OPS_WT_ROOT       where wt-<slug> worktrees live     (default: parent of the clone)
  AGENT_OPS_BRANCH_PREFIX branch prefix                      (default: worker/)
  AGENT_OPS_BASE_BRANCH   branch for the file_in_main check  (default: main)
  AGENT_OPS_PROC_PREFIX   argv prefix of a worker process    (default: "claude -p")
  AGENT_OPS_MAX_SLOTS     concurrent runs                    (default: 2)
  AGENT_OPS_MODELS        accepted model names               (default: cheap)
  AGENT_OPS_CHEAP_MODEL   model id behind "cheap", as in run_worker.sh (default: claude-haiku-5-5)
  AGENT_OPS_LAUNCH_TIMEOUT seconds to wait for the launcher  (default: 600)
  AGENT_OPS_STALE_MIN     minutes without commits = finished (default: 20)
Commands that can be replaced (tests do):
  AGENT_OPS_RUN_CMD    <cmd> <slug> <model> <brief>          (default: run_worker.sh next to this file)
  AGENT_OPS_PS_CMD     prints argv of the worker's processes (default: `ps -u <you> -o args=`)
  AGENT_OPS_PROCS_CMD  prints "pid<TAB>cwd<TAB>args" lines   (default: ps + /proc)
  AGENT_OPS_GH_CMD     gh with the arguments appended        (default: gh, run in the clone)
  AGENT_OPS_GIT_CMD    git                                   (default: git)
"""

from __future__ import annotations

import fcntl
import getpass
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

QUEUE_DIR = Path(
    os.environ.get("AGENT_OPS_QUEUE_DIR", str(Path.home() / ".agent-ops" / "queue"))
)
TASKS = QUEUE_DIR / "tasks.tsv"
LOG = QUEUE_DIR / "dispatcher.log"
PAUSE = QUEUE_DIR / "paused"
LOCK = QUEUE_DIR / ".tasks.lock"

MODELS = tuple(os.environ.get("AGENT_OPS_MODELS", "cheap").split(","))
# the names run_worker.sh starts without ALLOW_EXPENSIVE
FREE_MODELS = ("cheap", os.environ.get("AGENT_OPS_CHEAP_MODEL") or "claude-haiku-5-5")
STATUSES = ("queued", "launched", "skipped", "failed")
FIELDS = (
    "prio",
    "seq",
    "slug",
    "model",
    "brief",
    "after",
    "approved",
    "status",
    "reason",
)
MAX_SLOTS = int(os.environ.get("AGENT_OPS_MAX_SLOTS", "2"))
LAUNCH_TIMEOUT = int(os.environ.get("AGENT_OPS_LAUNCH_TIMEOUT", "600"))
STALE_MIN = int(os.environ.get("AGENT_OPS_STALE_MIN", "20"))
PROC_PREFIX = os.environ.get("AGENT_OPS_PROC_PREFIX", "claude -p")
LIMIT_RE = re.compile(r"hit your|usage limit", re.IGNORECASE)
NO_PROCESS = "FAIL: no worker process"  # run_worker.sh, when its liveness check fails
# the prefixes are split so that a secret scanner does not flag this file itself
SECRET_RE = re.compile(
    "|".join(
        [
            "sk-" + r"ant[\w-]*",
            "gh" + r"[pous]_[A-Za-z0-9]{10,}",
            "github" + r"_pat_\w+",
            r"\d{8,}:[A-Za-z0-9_-]{30,}",
        ]
    )
)


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def clean(s: str) -> str:
    """One line, no tabs, no secrets: safe for the tsv file and the log."""
    return SECRET_RE.sub("[secret]", re.sub(r"\s+", " ", s)).strip()


def private_dir() -> None:
    """The queue holds approvals and brief paths: readable by its owner only."""
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    if QUEUE_DIR.stat().st_mode & 0o077:
        QUEUE_DIR.chmod(0o700)


def private_opener(path: str, flags: int) -> int:
    fd = os.open(path, flags, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def log(msg: str) -> None:
    private_dir()
    with open(LOG, "a", encoding="utf-8", opener=private_opener) as f:
        f.write(f"{now()} {clean(msg)}\n")


# ───────────────────────── storage ─────────────────────────


@contextmanager
def locked():
    """Exclusive flock for the whole read -> change -> write."""
    private_dir()
    with open(LOCK, "a+", opener=private_opener) as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


def load() -> list[dict]:
    if not TASKS.exists():
        return []
    rows = []
    for line in TASKS.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        p = line.split("\t")
        p += [""] * (len(FIELDS) - len(p))
        r = dict(zip(FIELDS, p[: len(FIELDS)]))
        r["prio"], r["seq"] = int(r["prio"]), int(r["seq"])
        rows.append(r)
    return rows


def save(rows: list[dict]) -> None:
    """tmp + rename: a reader sees either the old file or the new one, whole."""
    tmp = QUEUE_DIR / f".tasks.tmp.{os.getpid()}"
    body = "# " + "\t".join(FIELDS) + "\n"
    body += "".join(
        "\t".join(clean(str(r[k])) if k != "brief" else str(r[k]) for k in FIELDS)
        + "\n"
        for r in rows
    )
    with open(tmp, "w", encoding="utf-8", opener=private_opener) as f:
        f.write(body)
    os.replace(tmp, TASKS)


def order(rows: list[dict]) -> list[dict]:
    return sorted(
        (r for r in rows if r["status"] == "queued"),
        key=lambda r: (r["prio"], r["seq"]),
    )


def find(rows: list[dict], slug: str, status: str | None = None) -> dict | None:
    for r in rows:
        if r["slug"] == slug and (status is None or r["status"] == status):
            return r
    return None


def set_row(slug: str, expect: str, seq: int | None = None, **kw: str) -> bool:
    """Update a row (by seq when given) that is in the expected status. False: no such row."""
    with locked():
        rows = load()
        r = next(
            (
                x
                for x in rows
                if x["slug"] == slug
                and x["status"] == expect
                and (seq is None or x["seq"] == seq)
            ),
            None,
        )
        if r is None:
            return False
        r.update(kw)
        save(rows)
        return True


def claim(r: dict) -> str:
    """queued -> launched under one lock, together with the pause check.
    'ok' | 'pause' | 'gone' (the row was removed or taken). No network inside."""
    with locked():
        if PAUSE.exists():
            return "pause"
        rows = load()
        row = next(
            (x for x in rows if x["seq"] == r["seq"] and x["slug"] == r["slug"]), None
        )
        if row is None or row["status"] != "queued":
            return "gone"
        row["status"], row["reason"] = "launched", "start " + now()
        save(rows)
        return "ok"


# ───────────────────────── the outside world ─────────────────────────


def sh(argv: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    """(rc, stdout, stderr). Kept apart: a warning on stderr must not break JSON on stdout."""
    try:
        p = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, cwd=cwd, check=False
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", type(e).__name__


def repo() -> str:
    """The same default as run_worker.sh: the toplevel of the clone we stand in."""
    given = os.environ.get("AGENT_OPS_REPO")
    if given:
        return given
    rc, out, _ = sh(["git", "rev-parse", "--show-toplevel"])
    return out.strip() if rc == 0 and out.strip() else os.getcwd()


def prefix() -> str:
    return os.environ.get("AGENT_OPS_BRANCH_PREFIX", "worker/")


def gh(*args: str) -> tuple[int, str]:
    cmd = os.environ.get("AGENT_OPS_GH_CMD")
    if cmd:
        rc, out, _ = sh(shlex.split(cmd) + list(args))
    else:
        rc, out, _ = sh(["gh", *args], cwd=repo())
    return rc, out


def git(*args: str) -> tuple[int, str]:
    cmd = os.environ.get("AGENT_OPS_GIT_CMD")
    rc, out, _ = sh((shlex.split(cmd) if cmd else ["git"]) + list(args))
    return rc, out


def no_processes(rc: int, out: str, err: str) -> bool:
    """`ps -u <user>` exits 1 and says nothing when the user has no processes."""
    return rc == 1 and not out.strip() and not err.strip()


def slots_used() -> int:
    cmd = os.environ.get("AGENT_OPS_PS_CMD")
    argv = shlex.split(cmd) if cmd else ["ps", "-u", getpass.getuser(), "-o", "args="]
    rc, out, err = sh(argv)
    if no_processes(rc, out, err):
        return 0
    if rc != 0:
        log(f"ps rc={rc}: counting every slot as busy ({MAX_SLOTS})")
        return MAX_SLOTS
    return sum(1 for ln in out.splitlines() if ln.startswith(PROC_PREFIX))


class ProcsError(Exception):
    """The process list was not obtained: that is UNKNOWN, not "no processes"."""


def own_procs() -> str:
    """ "pid<TAB>cwd<TAB>args" lines for the processes of the current user."""
    if not os.path.exists("/proc/self/cwd"):
        log("no /proc: processes unknown, launch and release cancelled")
        raise ProcsError("no /proc")
    rc, out, err = sh(["ps", "-u", getpass.getuser(), "-o", "pid="])
    if no_processes(rc, out, err):
        return ""
    if rc != 0:
        log(f"procs rc={rc}: processes unknown, launch and release cancelled")
        raise ProcsError(f"procs rc={rc}")
    lines = []
    for pid in out.split():
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
            args = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:  # the process ended between ps and here
            continue
        text = args.replace(b"\0", b" ").decode(errors="replace").replace("\n", " ")
        lines.append(f"{pid}\t{cwd}\t{text}")
    return "\n".join(lines)


def procs() -> list[tuple[int, str, str]]:
    cmd = os.environ.get("AGENT_OPS_PROCS_CMD")
    if cmd:
        rc, out, _ = sh(shlex.split(cmd))
        if rc != 0:
            log(f"procs rc={rc}: processes unknown, launch and release cancelled")
            raise ProcsError(f"procs rc={rc}")
    else:
        out = own_procs()
    res = []
    for ln in out.splitlines():
        p = ln.split("\t", 2)
        if len(p) == 3 and p[0].strip().isdigit():
            res.append((int(p[0]), p[1], p[2]))
    return res


def wt_root() -> str:
    return os.environ.get("AGENT_OPS_WT_ROOT") or os.path.dirname(repo().rstrip("/"))


def wt(slug: str) -> str:
    return f"{wt_root()}/wt-{slug}"


def live_pid(slug: str) -> int | None:
    w = wt(slug)
    for pid, cwd, args in procs():
        if cwd == w and args.startswith(PROC_PREFIX):
            return pid
    return None


def prs(slug: str) -> list[dict] | None:
    """PRs of the branch <prefix><slug>: a list of {number,state}, or None when gh fails."""
    rc, out = gh(
        "pr",
        "list",
        "--head",
        f"{prefix()}{slug}",
        "--state",
        "all",
        "--json",
        "number,state",
        "--limit",
        "20",
    )
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


# ───────────────────────── after ─────────────────────────


def after_ok(cond: str, rows: list[dict]) -> tuple[bool, str]:
    if cond in ("", "-"):
        return True, ""
    kind, _, arg = cond.partition(":")
    if kind == "pr_merged" and arg.isdigit():
        rc, out = gh("pr", "view", arg, "--json", "state", "-q", ".state")
        if rc != 0:
            log(f"after {cond}: gh rc={rc}, condition not met")
            return False, f"{cond}: gh error"
        return out.strip() == "MERGED", f"waits for {cond}"
    if kind == "file_in_main" and arg:
        base = os.environ.get("AGENT_OPS_BASE_BRANCH", "main")
        rc, out = gh(
            "api", f"repos/{{owner}}/{{repo}}/contents/{arg}?ref={base}", "--silent"
        )
        if rc != 0:
            log(f"after {cond}: gh rc={rc}, condition not met")
        return rc == 0, f"waits for {cond}"
    if kind == "slug_done" and arg:
        mine = [x for x in rows if x["slug"] == arg]
        r = max(mine, key=lambda x: x["seq"]) if mine else None
        if r is None or r["status"] != "launched" or not r["reason"].startswith("ok "):
            return False, f"waits for {cond}"
        try:
            alive = live_pid(arg) is not None
        except ProcsError:
            return False, f"waits for {cond}: processes unknown (procs rc!=0)"
        return not alive, f"waits for {cond}"
    return False, f"unknown after: {cond}"


# ───────────────────────── commands ─────────────────────────

USAGE_ADD = 'usage: run_queue.py add <slug> <model> <brief> [--prio 0|1|2] [--after C] --approved "who agreed, where"'


def cmd_add(a: list[str]) -> int:
    pos, opt, i = [], {"prio": "1", "after": "-", "approved": ""}, 0
    while i < len(a):
        if a[i] in ("--prio", "--after", "--approved") and i + 1 < len(a):
            opt[a[i][2:]] = a[i + 1]
            i += 2
        else:
            pos.append(a[i])
            i += 1
    if len(pos) != 3:
        print(USAGE_ADD)
        return 2
    slug, model, brief = pos
    if not opt["approved"].strip():
        print(
            'FAIL: --approved "who agreed, where" is required '
            "(nothing enters the queue without a spend approval)"
        )
        return 1
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
        print("FAIL: slug is [a-z0-9-] only and does not start with '-'")
        return 1
    if re.search(r"[\x00-\x1f\x7f\x85  ]", brief):
        print("FAIL: the brief path contains a newline, tab or control character")
        return 1
    if model not in MODELS:
        print(
            f"FAIL: model must be one of {'|'.join(MODELS)} "
            "(the owner enables others by listing them in AGENT_OPS_MODELS)"
        )
        return 1
    if opt["prio"] not in ("0", "1", "2"):
        print("FAIL: prio is 0|1|2")
        return 1
    if opt["after"] not in ("-", "") and not re.fullmatch(
        r"(pr_merged:\d+|file_in_main:\S+|slug_done:[a-z0-9-]+)", opt["after"]
    ):
        print(
            "FAIL: after is pr_merged:<N> | file_in_main:<path> | slug_done:<slug> | -"
        )
        return 1
    with locked():
        rows = load()
        if find(rows, slug, "queued"):
            print(f"FAIL: {slug} is already queued")
            return 1
        seq = max((r["seq"] for r in rows), default=0) + 1
        rows.append(
            {
                "prio": int(opt["prio"]),
                "seq": seq,
                "slug": slug,
                "model": model,
                "brief": os.path.abspath(brief),
                "after": opt["after"],
                "approved": opt["approved"],
                "status": "queued",
                "reason": "",
            }
        )
        save(rows)
    log(f"add {slug} {model} prio={opt['prio']} after={opt['after']} seq={seq}")
    print(f"OK {slug} seq={seq} prio={opt['prio']}")
    return 0


def next_candidate(rows: list[dict]) -> tuple[dict | None, dict[str, str]]:
    """The first by (prio, seq) whose after is met; why = why the others wait."""
    why: dict[str, str] = {}
    for r in order(rows):
        ok, w = after_ok(r["after"], rows)
        if ok:
            return r, why
        why[r["slug"]] = w
    return None, why


def cmd_ls(_: list[str]) -> int:
    rows = load()
    paused = PAUSE.read_text().strip() if PAUSE.exists() else None
    used = slots_used()
    print(
        f"slots: {used}/{MAX_SLOTS}  paused: {'YES - ' + paused if paused is not None else 'no'}"
    )
    nxt, why = next_candidate(rows)
    for n, r in enumerate(order(rows), 1):
        if r is nxt:
            if paused is not None:
                note = "NEXT (paused)"
            elif used >= MAX_SLOTS:
                note = "NEXT (no free slot)"
            else:
                note = "NEXT"
        else:
            note = why.get(r["slug"]) or "waits its turn"
        if r["reason"]:  # why the last pass could not start it
            note += f" - {r['reason']}"
        print(
            f"{n:>2}. p{r['prio']} #{r['seq']:<4} {r['slug']:<28} {r['model']:<6} after={r['after']:<22} {note}"
        )
    for r in rows:
        if r["status"] != "queued":
            reason = r["reason"]
            if r["status"] == "launched" and reason.startswith("start"):
                reason = "start not confirmed (" + reason + ")"
            print(f"    {r['status']:<8} {r['slug']:<28} {reason[:80]}")
    return 0


def cmd_prio(a: list[str]) -> int:
    if len(a) != 2 or a[1] not in ("0", "1", "2"):
        print("usage: run_queue.py prio <slug> <0|1|2>")
        return 2
    with locked():
        rows = load()
        r = find(rows, a[0], "queued")
        if not r:
            print(f"FAIL: {a[0]} is not queued")
            return 1
        r["prio"] = int(a[1])
        save(rows)
    log(f"prio {a[0]}={a[1]}")
    return 0


def cmd_before(a: list[str]) -> int:
    if len(a) != 2:
        print("usage: run_queue.py before <slug> <other>")
        return 2
    if a[0] == a[1]:
        print("FAIL: slug and other are the same")
        return 1
    with locked():
        rows = load()
        r, o = find(rows, a[0], "queued"), find(rows, a[1], "queued")
        if not r or not o:
            print("FAIL: both slugs must be queued")
            return 1
        r["prio"] = o["prio"]
        seqs = sorted(x["seq"] for x in order(rows))
        seq_order = [x for x in order(rows) if x is not r]
        seq_order.insert(seq_order.index(o), r)
        for x, s in zip(seq_order, seqs):
            x["seq"] = s
        save(rows)
    log(f"before {a[0]} < {a[1]}")
    return 0


def cmd_drop(a: list[str]) -> int:
    if not a:
        print("usage: run_queue.py drop <slug> [reason]")
        return 2
    with locked():
        rows = load()
        r = find(rows, a[0], "queued")
        if not r:
            print(f"FAIL: {a[0]} is not queued")
            return 1
        r["status"], r["reason"] = (
            "skipped",
            "dropped: " + (" ".join(a[1:]) or "no reason"),
        )
        save(rows)
    log(f"drop {a[0]} {' '.join(a[1:])}")
    return 0


def cmd_pause(a: list[str]) -> int:
    private_dir()
    with open(PAUSE, "w", encoding="utf-8", opener=private_opener) as f:
        f.write(clean(" ".join(a)) or "no reason")
    log(f"pause {' '.join(a)}")
    return 0


def cmd_resume(_: list[str]) -> int:
    PAUSE.unlink(missing_ok=True)
    log("resume")
    return 0


# ───────────────────────── dispatcher ─────────────────────────


def run_cmd() -> str:
    return os.environ.get("AGENT_OPS_RUN_CMD") or str(
        Path(__file__).resolve().parent / "run_worker.sh"
    )


def postpone(r: dict, why: str) -> bool:
    """The row stays queued and `ls` shows why. False: end this pass."""
    set_row(r["slug"], "queued", r["seq"], reason=why)
    log(f"{r['slug']}: {why} (stays queued)")
    return False


def launch(r: dict) -> bool:
    """Try to start one row. False: nothing changed, end this pass."""
    slug, seq = r["slug"], r["seq"]
    brief = Path(r["brief"])
    if not brief.is_file() or brief.stat().st_size <= 200:
        if set_row(
            slug, "queued", seq, status="failed", reason="brief missing or <=200 bytes"
        ):
            log(f"{slug}: failed, brief {brief}")
        else:
            log(f"{slug}: seq={seq} is no longer queued, brief failure not recorded")
        return True
    try:
        alive = live_pid(slug)
    except ProcsError as e:
        return postpone(r, f"start postponed: liveness unknown, {e}")
    if alive:
        if set_row(
            slug,
            "queued",
            seq,
            status="skipped",
            reason="slug already running (live process)",
        ):
            log(f"{slug}: skipped, already running")
        return True
    found = prs(slug)
    if found is None:
        return postpone(
            r,
            "start postponed: gh did not answer (installed? logged in? a GitHub clone?)",
        )
    if any(p.get("state") == "MERGED" for p in found):
        if set_row(
            slug,
            "queued",
            seq,
            status="skipped",
            reason=f"PR of branch {prefix()}{slug} is already MERGED",
        ):
            log(f"{slug}: skipped, PR MERGED")
        return True
    # claim under the lock together with the pause check; no network command until the run command
    got = claim(r)
    if got != "ok":
        log(f"{slug}: seq={seq} start cancelled ({got}): row removed or paused")
        return False
    run_launcher(r)
    return True


def run_launcher(r: dict) -> None:
    slug, seq = r["slug"], r["seq"]
    env = dict(os.environ, AGENT_OPS_REPO=repo(), AGENT_OPS_WT_ROOT=wt_root())
    if r["model"] not in FREE_MODELS:
        env["ALLOW_EXPENSIVE"] = "1"
    timed_out = False
    try:
        p = subprocess.run(
            shlex.split(run_cmd()) + [slug, r["model"], r["brief"]],
            capture_output=True,
            text=True,
            timeout=LAUNCH_TIMEOUT,
            env=env,
            check=False,
        )
        rc, out = p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        rc, out, timed_out = 124, f"TimeoutExpired after {LAUNCH_TIMEOUT}s", True
    except (OSError, subprocess.SubprocessError) as e:
        rc, out = 127, type(e).__name__
    tail = clean(out)[-300:]
    limit = bool(LIMIT_RE.search(out))
    if limit:
        cmd_pause([f"usage limit while starting {slug}"])
        log(f"{slug}: usage limit in the output, auto-pause")
    if rc == 0:
        ok = set_row(slug, "launched", seq, reason="ok " + now())
        log(f"{slug}: launched ({r['model']})")
    else:
        # The launcher's exit code is not the worker's state: look for the process.
        try:
            pid, unknown = live_pid(slug), False
        except ProcsError:
            pid, unknown = None, True
        if pid:
            # "ok " lets slug_done: fire once the process ends; a run that hit the limit must not
            mark = "limit" if limit else "ok"
            reason = (
                f"{mark} {now()} (worker pid={pid} alive, launcher rc={rc}: {tail})"
            )
            ok = set_row(slug, "launched", seq, reason=reason)
            log(f"{slug}: launcher rc={rc} but worker pid={pid} is alive: launched")
        elif unknown:
            reason = f"unconfirmed: processes unknown, launcher rc={rc}: {tail}"
            ok = set_row(slug, "launched", seq, reason=reason)
            log(f"{slug}: {reason}")
        else:
            ok = set_row(
                slug, "launched", seq, status="failed", reason=f"rc={rc}: {tail}"
            )
            log(f"{slug}: failed rc={rc}: {tail}")
        # A paid process may be running where the slot count cannot see it: stop here.
        if not limit and (timed_out or unknown or NO_PROCESS in out):
            cmd_pause(
                [f"start of {slug} not confirmed: check for its process, then resume"]
            )
            log(f"{slug}: start not confirmed, auto-pause")
    if not ok:
        log(f"{slug}: seq={seq} run result not recorded, the row is not launched")


def cmd_tick(_: list[str]) -> int:
    if PAUSE.exists():
        log(f"tick: paused ({PAUSE.read_text().strip()})")
        return 0
    for _i in range(len(load()) + 1):
        if slots_used() >= MAX_SLOTS:
            return 0
        rows = load()
        r, _why = next_candidate(rows)
        if r is None or not launch(r) or PAUSE.exists():
            return 0
    return 0


# ───────────────────────── slot watch ─────────────────────────


def stale_state(r: dict) -> tuple[bool, str, int | None]:
    slug = r["slug"]
    try:
        pid = live_pid(slug)
        if pid is None:
            return False, "no process", None
        w = wt(slug)
        busy = [
            a
            for p, cwd, a in procs()
            if (cwd == w or cwd.startswith(w + "/"))
            and re.search(r"gate\.sh|gate_lock|pytest", a)
        ]
    except ProcsError:
        return False, "processes unknown (procs rc!=0), not releasing", None
    if busy:
        return False, "gate or pytest running or waiting: " + clean(busy[0])[:60], pid
    found = prs(slug)
    if not found:
        return False, "no PR (or gh did not answer)", pid
    rc, _ = git("-C", w, "cat-file", "-e", f"HEAD:docs/reports/REPORT_{slug}.md")
    if rc != 0:
        return False, "no REPORT in the branch", pid
    rc, out = git("-C", w, "log", "-1", "--format=%ct")
    if rc != 0 or not out.strip().isdigit():
        return False, "commit time unknown", pid
    age = (time.time() - int(out.strip())) / 60
    if age < STALE_MIN:
        return False, f"last commit {age:.0f} min ago (<{STALE_MIN})", pid
    return (
        True,
        f"PR exists, REPORT exists, no commits for {age:.0f} min, no gate/pytest",
        pid,
    )


def cmd_stale(a: list[str]) -> int:
    rows = [r for r in load() if r["status"] == "launched"]
    for r in rows:
        ok, why, pid = stale_state(r)
        if pid is None:
            continue
        print(f"{'STALE' if ok else 'busy '} {r['slug']} pid={pid}: {why}")
        if ok and "--log" in a:
            log(f"stale: {r['slug']} pid={pid}: {why}")
        if ok and os.environ.get("STALE_KILL") == "1":
            w = wt(r["slug"])
            _, st = git("-C", w, "status", "--porcelain", "--untracked-files=no")
            _, head = git("-C", w, "rev-parse", "HEAD")
            _, rem = git(
                "-C", w, "ls-remote", "origin", f"refs/heads/{prefix()}{r['slug']}"
            )
            if st.strip() == "" and head.strip() and rem.split()[:1] == [head.strip()]:
                os.kill(pid, signal.SIGTERM)  # by pid only, never by pattern
                log(f"stale: kill pid={pid} {r['slug']}")
                print(f"KILLED pid={pid}")
            else:
                log(f"stale: {r['slug']} kill cancelled, tree dirty or HEAD != origin")
                print("kill cancelled: tree dirty or HEAD != origin")
    return 0


COMMANDS = {
    "add": cmd_add,
    "ls": cmd_ls,
    "prio": cmd_prio,
    "before": cmd_before,
    "drop": cmd_drop,
    "pause": cmd_pause,
    "resume": cmd_resume,
    "tick": cmd_tick,
    "stale": cmd_stale,
}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(
            "usage: run_queue.py add|ls|prio|before|drop|pause|resume|stale  (tick is for dispatcher.sh)"
        )
        return 2
    return COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
