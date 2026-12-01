#!/usr/bin/env python3
"""Watch open pull requests: a conflict, a stale approval, a forgotten draft.

No model, no paid calls: standard library, the `gh` CLI and your own notify command.

    python3 bin/pr_watch.py --repo OWNER/NAME --dry-run
    python3 bin/pr_watch.py --repo OWNER/NAME --approvals DIR --notify-cmd ./notify.sh

Signals, per PR:
  conflict        mergeable == CONFLICTING (UNKNOWN is not a signal: the host computes it lazily)
  stale_approval  the approval no longer matches the head. `--approvals DIR` holds files
                  `approve_<N>` (one line: the approved sha), `stale_<N>` (the merge train moved
                  the approval aside), `block_<N>` (the train skips this PR: no signal).
                  A different head is still fine when the approved sha is an ancestor of the head
                  and every commit after it is by a trusted author (`--trusted-author`, repeatable)
                  or is a merge commit: that is the train's own admission rule.
                  An sha the clone does not know is no signal; a line goes to stderr.
  idle            a draft on a worker branch (`--branch-prefix`) with no update for `--stale-hours`.

Debounce: the key is (PR, signal, head sha), not the file content. A message goes out only for
keys that were not in the state file; a signal that disappears leaves the state.

Heartbeat: a watchdog that only speaks on trouble cannot be told from a dead one. With
`--heartbeat-hours N` a one-line "alive" message goes out when nothing else was sent for N hours.

The notify command gets the message text as its last argument. Without `--notify-cmd` the
message is printed. Exit code is always 0 on a gh/network failure (the next run retries).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

GH_FIELDS = "number,title,headRefName,isDraft,mergeable,updatedAt,headRefOid"
GH_LIMIT = 500  # `gh pr list` returns 30 by default
MSG_MAX_CHARS = 3800  # most chat services cut near 4096
TITLE_MAX = 80
LABELS = {
    "conflict": "conflict with the base branch",
    "stale_approval": "approval is stale (head moved)",
    "idle": "draft without movement",
}
APPROVE_RE = re.compile(r"^(approve|stale)_(\d+)$")
BLOCK_RE = re.compile(r"^block_(\d+)$")

Key = tuple[int, str, str]
Admits = Callable[[str, str], "bool | None"]


class Signal(NamedTuple):
    number: int
    kind: str
    sha: str
    title: str


def _parse_time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(
        value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
    )


def find_signals(
    prs: list[dict],
    *,
    now: dt.datetime,
    stale_hours: float,
    branch_prefix: str,
    min_pr: int = 1,
    approvals: dict[str, str] | None = None,
    stale_files: frozenset[str] | set[str] = frozenset(),
    blocked: frozenset[str] | set[str] = frozenset(),
    admits: Admits | None = None,
) -> list[Signal]:
    """Pure function: `gh pr list --json` output -> signals.

    approvals=None switches stale_approval off. admits(approved, head) is True (the train still
    admits it), False (it would not) or None (cannot tell: no signal). admits=None means any
    difference is a signal.
    """
    out: list[Signal] = []
    for pr in prs:
        number = int(pr["number"])
        if number < min_pr:
            continue
        sha, title = pr["headRefOid"], pr["title"]
        if pr.get("mergeable") == "CONFLICTING":
            out.append(Signal(number, "conflict", sha, title))
        if approvals is not None and str(number) not in blocked:
            approved = approvals.get(str(number))
            if approved == sha:
                pass  # approved on the current head: an old stale_<N> does not count
            elif str(number) in stale_files:
                out.append(Signal(number, "stale_approval", sha, title))
            elif approved is not None:
                verdict = admits(approved, sha) if admits is not None else False
                if verdict is False:
                    out.append(Signal(number, "stale_approval", sha, title))
        if pr.get("isDraft") and str(pr["headRefName"]).startswith(branch_prefix):
            age_h = (now - _parse_time(pr["updatedAt"])).total_seconds() / 3600
            if age_h > stale_hours:
                out.append(Signal(number, "idle", sha, title))
    return sorted(out, key=lambda s: (s.number, s.kind))


def advance_state(active: set[Key], prev: set[Key]) -> tuple[set[Key], set[Key]]:
    """(keys to announce, new state). Signals that went away drop out of the state."""
    return active - prev, set(active)


def keys_of(signals: list[Signal]) -> set[Key]:
    return {(s.number, s.kind, s.sha) for s in signals}


def format_message(signals: list[Signal], repo: str) -> str:
    """Cut by whole lines so the tail line fits: header + lines + "... and N more" <= limit."""
    header = f"pr-watch: {len(signals)} signal(s)"
    lines = [
        f"- {LABELS[s.kind]}: {s.title[:TITLE_MAX]} {repo}#{s.number}" for s in signals
    ]
    reserve = len(f"\n... and {len(lines)} more")
    kept, used = [header], len(header)
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        if used + 1 + len(line) + (0 if last else reserve) > MSG_MAX_CHARS:
            kept.append(f"... and {len(lines) - i} more")
            break
        kept.append(line)
        used += 1 + len(line)
    return "\n".join(kept)


def load_state(path: Path) -> tuple[set[Key], str | None]:
    """(keys, ISO time of the last message). A missing or broken file is an empty state."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):  # bare list of keys
            return {(int(n), str(k), str(s)) for n, k, s in raw}, None
        keys = {(int(n), str(k), str(s)) for n, k, s in raw["keys"]}
        return keys, raw.get("last_message")
    except (OSError, ValueError, TypeError, KeyError):
        return set(), None


def save_state(path: Path, keys: set[Key], last_message: str | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"keys": sorted([list(k) for k in keys]), "last_message": last_message}
    path.write_text(json.dumps(doc, indent=1), encoding="utf-8")


def blocked_numbers(directory: Path | None) -> frozenset[str]:
    if directory is None:
        return frozenset()
    try:
        names = os.listdir(directory)
    except OSError:
        return frozenset()
    return frozenset(m.group(1) for n in names if (m := BLOCK_RE.match(n)))


def load_approvals(
    directory: Path | None,
) -> tuple[dict[str, str], frozenset[str]] | None:
    """Train directory -> (approve_<N> sha, set of N that have stale_<N>); None = signal off.

    The content of stale_<N> is not parsed: it may be an error text, not a sha.
    """
    if directory is None:
        return None
    try:
        names = sorted(os.listdir(directory))
    except OSError as e:
        print(f"approvals: {type(e).__name__}: stale_approval switched off")
        return None
    approvals: dict[str, str] = {}
    stale: set[str] = set()
    for name in names:
        m = APPROVE_RE.match(name)
        if not m:
            continue
        kind, num = m.groups()
        if kind == "stale":
            stale.add(num)
            continue
        try:
            approvals[num] = (directory / name).read_text(encoding="utf-8").strip()
        except OSError as e:
            print(f"approvals: {name} unreadable ({type(e).__name__}), skipped")
    return approvals, frozenset(stale)


def make_admits(repo_dir: Path, trusted: frozenset[str]) -> Admits:
    """The train's admission rule: approved sha is an ancestor of head, and each commit after
    it is by a trusted author or is a merge commit. None when git cannot tell."""

    def admits(approved: str, head: str) -> bool | None:
        def git(*args: str) -> subprocess.CompletedProcess | None:
            try:
                return subprocess.run(
                    ["git", "-C", str(repo_dir), *args],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as e:
                print(f"pr_watch: git failed ({type(e).__name__})", file=sys.stderr)
                return None

        anc = git("merge-base", "--is-ancestor", approved, head)
        if anc is None:
            return None
        if anc.returncode == 1:
            return False  # force-push or rebase
        if anc.returncode != 0:
            print(f"pr_watch: {approved[:8]}..{head[:8]} unchecked", file=sys.stderr)
            return None
        log = git("log", "--format=%H%x09%an%x09%P", f"{approved}..{head}")
        if log is None or log.returncode != 0:
            return None
        for line in log.stdout.splitlines():
            _sha, _, rest = line.partition("\t")
            author, _, parents = rest.partition(
                "\t"
            )  # a name may hold a space: split on tabs
            if author in trusted or len(parents.split()) > 1:
                continue
            return False
        return True

    return admits


def fetch_prs(repo: str, run=None) -> list[dict] | None:
    run = run or subprocess.run
    cmd = ["gh", "pr", "list", "--state", "open", "--repo", repo]
    cmd += ["--limit", str(GH_LIMIT), "--json", GH_FIELDS]
    try:
        proc = run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"pr_watch: gh failed ({type(e).__name__})", file=sys.stderr)
        return None
    if proc.returncode != 0:
        print(f"pr_watch: gh rc={proc.returncode}", file=sys.stderr)
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        print("pr_watch: gh returned no JSON", file=sys.stderr)
        return None
    return data if isinstance(data, list) else None


def send(text: str, notify_cmd: str | None, run=None) -> bool:
    if not notify_cmd:
        print(text)
        return True
    run = run or subprocess.run
    try:
        proc = run(
            [*notify_cmd.split(), text], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"pr_watch: notify failed ({type(e).__name__})", file=sys.stderr)
        return False
    return proc.returncode == 0


def heartbeat_due(last: str | None, now: dt.datetime, hours: float) -> bool:
    if hours <= 0:
        return False
    if not last:
        return True
    return (now - _parse_time(last)).total_seconds() / 3600 >= hours


def main(argv: list[str] | None = None, *, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True, help="OWNER/NAME")
    ap.add_argument("--branch-prefix", default="worker/")
    ap.add_argument("--min-pr", type=int, default=1)
    ap.add_argument("--stale-hours", type=float, default=24.0)
    ap.add_argument("--state", type=Path, default=Path("pr_watch_state.json"))
    ap.add_argument("--approvals", type=Path, default=None)
    ap.add_argument(
        "--repo-dir", type=Path, default=Path.cwd(), help="clone for git log"
    )
    ap.add_argument("--trusted-author", action="append", default=[])
    ap.add_argument(
        "--notify-cmd", default=None, help="command; the text is its last argument"
    )
    ap.add_argument("--heartbeat-hours", type=float, default=0.0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    prs = fetch_prs(args.repo)
    if prs is None:
        return 0
    loaded = load_approvals(args.approvals)
    now = now or dt.datetime.now(dt.UTC)
    signals = find_signals(
        prs,
        now=now,
        stale_hours=args.stale_hours,
        branch_prefix=args.branch_prefix,
        min_pr=args.min_pr,
        approvals=loaded[0] if loaded else None,
        stale_files=loaded[1] if loaded else frozenset(),
        blocked=blocked_numbers(args.approvals) if loaded else frozenset(),
        admits=(
            make_admits(args.repo_dir, frozenset(args.trusted_author))
            if loaded
            else None
        ),
    )
    prev, last = load_state(args.state)
    to_alert, next_state = advance_state(keys_of(signals), prev)
    iso = now.isoformat()

    if to_alert:
        fresh = [s for s in signals if (s.number, s.kind, s.sha) in to_alert]
        text = format_message(fresh, args.repo)
        if args.dry_run:
            print(text)
            print("pr_watch: dry-run, nothing sent, state untouched")
            return 0
        if send(text, args.notify_cmd):
            save_state(args.state, next_state, iso)
            print(f"pr_watch: sent {len(fresh)} signal(s)")
        else:  # not recorded: the next run repeats the message
            save_state(args.state, next_state - to_alert, last)
        return 0

    print(f"pr_watch: no new signals (active {len(signals)})")
    if args.dry_run:
        return 0
    if heartbeat_due(last, now, args.heartbeat_hours):
        text = (
            f"pr-watch: alive, {len(prs)} open PR(s), {len(signals)} active signal(s)"
        )
        if send(text, args.notify_cmd):
            last = iso
    save_state(args.state, next_state, last)
    return 0


if __name__ == "__main__":
    sys.exit(main())
