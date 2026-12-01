#!/usr/bin/env python3
"""Score the review by what happened afterwards: reverts, hotfixes, closed PRs, fix rounds.

No model, no paid calls: standard library, the `gh` CLI and a clone with the base branch.

    python3 bin/review_metrics.py --repo OWNER/NAME --days 30 --repo-dir . --base-ref origin/main
    python3 bin/review_metrics.py --repo OWNER/NAME --days 30 --notify-cmd ./notify.sh

Definitions, per window of `--days`:
  merged           PRs with mergedAt in the window.
  reverted         a later commit on the base branch is a revert of the PR: its body holds
                   "This reverts commit <sha>" (the PR's merge commit or one of its commits),
                   or "Reverts #N", or its subject is `Revert "<PR title>"`.
  hotfixed         within 7 days after the merge, a fix PR was merged that REMOVES a non-empty
                   line the PR itself added (same file, same text; line numbers shift between
                   merges, so they are not compared). A fix PR: branch or title starts with
                   fix/hotfix.
  rolled_back      reverted + hotfixed.
  closed_unmerged  closed without a merge in the window.
  fix_rounds       distinct N in commit subjects `fix<N>:` of the PR's own commits.

A comparison across windows is only honest on the same selection of PRs: if you change which
branches are counted, restart the series (see docs/INCIDENTS.md, "a changed selection").
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

HOTFIX_WINDOW = dt.timedelta(days=7)
GH_LIMIT = 1000
MSG_MAX_CHARS = 3800
GENERATED: frozenset[str] = (
    frozenset()
)  # derived files whose edits are not review edits
MIN_LINE_CHARS = 3  # shorter lines (`}`, `});`) are noise

FIX_BRANCH_RE = re.compile(r"(^|/)(hot)?fix[-_/\d]", re.IGNORECASE)
FIX_TITLE_RE = re.compile(r"^\s*(hot)?fix(\(|\d*\s*:|\s|$)", re.IGNORECASE)
FIX_ROUND_RE = re.compile(r"(?:^|\s)fix(\d+)\s*:", re.IGNORECASE)
REVERT_TITLE_RE = re.compile(r'^Revert "(.+)"(?: \(#\d+\))?$')
REVERT_SHA_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
REVERT_PR_RE = re.compile(r"Reverts\s+(?:[\w.-]+/[\w.-]+)?#(\d+)")
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class PR:
    number: int
    title: str
    branch: str
    merged_at: dt.datetime | None
    closed_at: dt.datetime | None
    merge_oid: str | None
    commit_oids: list[str] = field(default_factory=list)
    commit_headlines: list[str] = field(default_factory=list)


@dataclass
class Diff:
    """Non-empty stripped lines of a merge diff, per file."""

    added: dict[str, set[str]] = field(default_factory=dict)
    removed: dict[str, set[str]] = field(default_factory=dict)


@dataclass
class Metrics:
    days: int
    merged: list[PR]
    closed_unmerged: list[PR]
    reverted: set[int]
    hotfixed: dict[int, int]  # PR -> the fix PR that edits its lines
    fix_rounds: dict[int, int]

    @property
    def rolled_back(self) -> set[int]:
        return self.reverted | set(self.hotfixed)


def _parse_time(value: str | None) -> dt.datetime | None:
    return (
        dt.datetime.fromisoformat(
            value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
        )
        if value
        else None
    )


def is_fix_pr(branch: str, title: str) -> bool:
    return bool(FIX_BRANCH_RE.search(branch or "") or FIX_TITLE_RE.search(title or ""))


def fix_rounds(headlines: list[str]) -> int:
    """Distinct N in `fixN:` subjects: four commits `fix1: ...` are one round, not four."""
    return len({m.group(1) for h in headlines if (m := FIX_ROUND_RE.search(h.strip()))})


def is_revert_title(pr: PR, subject: str) -> bool:
    """`Revert "<T>"` or `Revert "<T> (#N)" (#M)`: a squash merge appends ` (#N)`."""
    m = REVERT_TITLE_RE.match(subject.strip())
    if not m:
        return False
    return m.group(1).strip() in {
        pr.title.strip(),
        f"{pr.title.strip()} (#{pr.number})",
    }


def revert_shas(body: str) -> set[str]:
    return {m.group(1).lower() for m in REVERT_SHA_RE.finditer(body or "")}


def is_revert_of(pr: PR, subject: str, body: str) -> bool:
    if is_revert_title(pr, subject):
        return True
    # The body counts only for a revert commit itself: a squash body quotes the PR's inner
    # commits, including its own revert ("This reverts commit <own commit>"): not a revert of the PR.
    if not subject.strip().startswith("Revert"):
        return False
    if any(int(n) == pr.number for n in REVERT_PR_RE.findall(body or "")):
        return True
    oids = ([pr.merge_oid] if pr.merge_oid else []) + pr.commit_oids
    return any(o and o.lower().startswith(s) for s in revert_shas(body) for o in oids)


def _add(bucket: dict[str, set[str]], path: str | None, text: str) -> None:
    line = text.strip()
    if path is None or path in GENERATED or len(line) < MIN_LINE_CHARS:
        return
    bucket.setdefault(path, set()).add(line)


def parse_diff(text: str) -> Diff:
    """`git diff -U0` output -> non-empty added/removed lines per file.

    Inside a hunk a line `--- x` is content (a removed `-- x`), so the line counts of `@@` drive
    the parse: file headers are recognised only outside a hunk.
    """
    d = Diff()
    path: str | None = None
    old_path: str | None = None
    old_left = new_left = 0
    for line in text.splitlines():
        if old_left or new_left:
            if line.startswith("-"):
                old_left -= 1
                _add(d.removed, path, line[1:])
            elif line.startswith("+"):
                new_left -= 1
                _add(d.added, path, line[1:])
            elif line.startswith(" "):
                old_left -= 1
                new_left -= 1
            continue  # "\ No newline at end of file" is skipped
        if line.startswith("diff --git "):
            path = old_path = None
        elif line.startswith("--- "):
            old_path = None if line == "--- /dev/null" else line[4:].removeprefix("a/")
        elif line.startswith("+++ "):
            new = line[4:]
            path = old_path if new == "/dev/null" else new.removeprefix("b/")
        elif (m := HUNK_RE.match(line)) and path is not None:
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_left = int(m.group(4)) if m.group(4) is not None else 1
    return d


def same_content(
    pr_added: dict[str, set[str]], fix_removed: dict[str, set[str]]
) -> bool:
    """The fix PR removes at least one line the PR added (same file, same text)."""
    return any(
        pr_added[f] & fix_removed[f] for f in pr_added.keys() & fix_removed.keys()
    )


def attribute_commits(prs: list[PR]) -> None:
    """A merge train puts earlier branches into the commit list of the next PR. A commit belongs
    to the merged PR whose list it first appeared in (by mergedAt, then number); rounds are
    counted on own commits only. Limit: a foreign commit from a PR before the window stays.
    """
    owner: dict[str, int] = {}
    merged = sorted(
        (p for p in prs if p.merged_at and p.commit_oids),
        key=lambda p: (p.merged_at, p.number),
    )
    for p in merged:
        for oid in p.commit_oids:
            owner.setdefault(oid, p.number)
    for p in merged:
        p.commit_headlines = [
            h
            for oid, h in zip(p.commit_oids, p.commit_headlines)
            if owner.get(oid) == p.number
        ]


def compute_metrics(
    prs: list[PR],
    revert_commits: list[tuple[str, str]],
    diff_of: Callable[[str], Diff],
    now: dt.datetime,
    days: int,
) -> Metrics:
    """Pure: PRs from gh + (subject, body) of base-branch commits + diff_of(merge_oid)."""
    attribute_commits(prs)
    since = now - dt.timedelta(days=days)
    merged = sorted(
        (p for p in prs if p.merged_at and p.merged_at >= since),
        key=lambda p: p.merged_at,
    )
    closed = [
        p for p in prs if p.merged_at is None and p.closed_at and p.closed_at >= since
    ]
    reverted = {
        p.number
        for p in merged
        if any(is_revert_of(p, subj, body) for subj, body in revert_commits)
    }
    diffs = {p.number: diff_of(p.merge_oid) for p in merged if p.merge_oid}
    hotfixed: dict[int, int] = {}
    for p in merged:
        if p.number in reverted or p.number not in diffs:
            continue
        for f in merged:
            if (
                f.number == p.number
                or f.merged_at is None
                or not is_fix_pr(f.branch, f.title)
            ):
                continue
            if not (p.merged_at < f.merged_at <= p.merged_at + HOTFIX_WINDOW):
                continue
            if f.number in diffs and same_content(
                diffs[p.number].added, diffs[f.number].removed
            ):
                hotfixed[p.number] = f.number
                break
    rounds = {p.number: fix_rounds(p.commit_headlines) for p in merged}
    return Metrics(days, merged, closed, reverted, hotfixed, rounds)


def summary_lines(m: Metrics) -> list[str]:
    n, rb = len(m.merged), len(m.rolled_back)
    pct = f"{100 * rb / n:.1f}%" if n else "n/a"
    with_fix = sum(1 for v in m.fix_rounds.values() if v > 0)
    total = sum(m.fix_rounds.values())
    avg = f"{total / n:.2f}" if n else "n/a"
    return [
        f"Window: {m.days} days. Merged PRs: {n}",
        f"Rolled back: {rb} ({pct}): revert {len(m.reverted)}, hotfix within 7 days {len(m.hotfixed)}",
        f"Closed without merge: {len(m.closed_unmerged)}",
        f"Fix rounds: PRs with at least one {with_fix}, rounds in total {total}, per PR {avg}",
    ]


def detail_lines(m: Metrics) -> list[str]:
    out = []
    for p in m.merged:
        tags = []
        if p.number in m.reverted:
            tags.append("revert")
        if p.number in m.hotfixed:
            tags.append(f"hotfix #{m.hotfixed[p.number]}")
        if tags:
            out.append(f"  #{p.number} {p.title[:70]}: {', '.join(tags)}")
    out += [
        f"  #{p.number} closed without merge: {p.title[:70]}" for p in m.closed_unmerged
    ]
    return out


def format_message(m: Metrics) -> str:
    head = [f"review-metrics, last {m.days} days", *summary_lines(m)]
    detail = [x.strip() for x in detail_lines(m)]
    kept, used = [], len("\n".join(head))
    for i, d in enumerate(detail):
        tail = f"\n... and {len(detail) - i} more"
        if used + 1 + len(d) + len(tail) > MSG_MAX_CHARS:
            kept.append(f"... and {len(detail) - i} more")
            break
        kept.append(d)
        used += 1 + len(d)
    return "\n".join(head + kept)


# ---- data collection (gh, git) -------------------------------------------------------


def _run_json(cmd: list[str], run, what: str, timeout: int):
    try:
        proc = run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"review_metrics: {what} ({type(e).__name__})", file=sys.stderr)
        return None
    if proc.returncode != 0:
        print(f"review_metrics: {what} rc={proc.returncode}", file=sys.stderr)
        return None
    try:
        return json.loads(proc.stdout)
    except ValueError:
        print(f"review_metrics: {what} returned no JSON", file=sys.stderr)
        return None


def fetch_prs(repo: str, since: dt.datetime, run=None) -> list[PR] | None:
    run = run or subprocess.run
    cmd = [
        "gh",
        "pr",
        "list",
        "--state",
        "all",
        "--repo",
        repo,
        "--limit",
        str(GH_LIMIT),
    ]
    cmd += ["--search", f"updated:>={since.date().isoformat()}"]
    cmd += ["--json", "number,title,headRefName,mergedAt,closedAt,mergeCommit"]
    raw = _run_json(cmd, run, "gh pr list", 300)
    if raw is None:
        return None
    return [
        PR(
            number=int(r["number"]),
            title=r.get("title") or "",
            branch=r.get("headRefName") or "",
            merged_at=_parse_time(r.get("mergedAt")),
            closed_at=_parse_time(r.get("closedAt")),
            merge_oid=(r.get("mergeCommit") or {}).get("oid"),
        )
        for r in raw
    ]


def fetch_commits(
    repo: str, number: int, run=None
) -> tuple[list[str], list[str]] | None:
    """Commits of a PR branch, one call per PR: nested authors in `gh pr list` hit the GraphQL
    node limit at about 400 PRs."""
    cmd = ["gh", "pr", "view", str(number), "--repo", repo, "--json", "commits"]
    data = _run_json(cmd, run or subprocess.run, f"commits #{number}", 120)
    if not isinstance(data, dict):
        return None
    commits = data.get("commits") or []
    return [c.get("oid", "") for c in commits], [
        c.get("messageHeadline", "") for c in commits
    ]


def git_log_reverts(
    repo_dir: Path, base_ref: str, since: dt.datetime
) -> list[tuple[str, str]]:
    cmd = ["git", "-C", str(repo_dir), "log", base_ref, f"--since={since.isoformat()}"]
    cmd += ["--format=%s%x1f%b%x1e"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if proc.returncode != 0:
        print(f"review_metrics: git log rc={proc.returncode}", file=sys.stderr)
        return []
    out = []
    for rec in proc.stdout.split("\x1e"):
        if "\x1f" in rec:
            subj, _, body = rec.partition("\x1f")
            out.append((subj.strip(), body))
    return out


def make_diff_of(repo_dir: Path) -> Callable[[str | None], Diff]:
    cache: dict[str, Diff] = {}

    def diff_of(oid: str | None) -> Diff:
        if not oid:
            return Diff()
        if oid not in cache:
            proc = subprocess.run(
                ["git", "-C", str(repo_dir), "diff", "-U0", f"{oid}^1", oid],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode != 0:
                print(f"review_metrics: diff {oid[:8]} unreadable", file=sys.stderr)
            cache[oid] = parse_diff(proc.stdout) if proc.returncode == 0 else Diff()
        return cache[oid]

    return diff_of


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True, help="OWNER/NAME")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument(
        "--repo-dir", type=Path, default=Path.cwd(), help="a clone with the base branch"
    )
    ap.add_argument("--base-ref", default="origin/main")
    ap.add_argument(
        "--notify-cmd", default=None, help="command; the summary is its last argument"
    )
    args = ap.parse_args(argv)

    now = dt.datetime.now(dt.UTC)
    since = now - dt.timedelta(days=args.days)
    fetch = subprocess.run(
        ["git", "-C", str(args.repo_dir), "fetch", "-q", "origin"],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if fetch.returncode != 0:
        print(
            "review_metrics: git fetch failed, using the local base ref",
            file=sys.stderr,
        )
    prs = fetch_prs(args.repo, since)
    if prs is None:
        return 1
    for p in prs:
        if p.merged_at or p.closed_at:
            got = fetch_commits(args.repo, p.number)
            if got is not None:
                p.commit_oids, p.commit_headlines = got
    m = compute_metrics(
        prs,
        git_log_reverts(args.repo_dir, args.base_ref, since),
        make_diff_of(args.repo_dir),
        now,
        args.days,
    )
    print("\n".join(summary_lines(m)))
    details = detail_lines(m)
    if details:
        print("Details:")
        print("\n".join(details))
    if args.notify_cmd:
        try:
            proc = subprocess.run(
                [*args.notify_cmd.split(), format_message(m)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            print(
                f"review_metrics: notify failed ({type(e).__name__})", file=sys.stderr
            )
            return 1
        if proc.returncode != 0:
            print(f"review_metrics: notify rc={proc.returncode}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
