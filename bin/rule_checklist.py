#!/usr/bin/env python3
"""A checklist of your own rules, selected by the diff.

    python3 bin/rule_checklist.py --registry docs/rule_checklist.example.json --base origin/main
    python3 bin/rule_checklist.py --registry R.json --diff-file change.diff
    python3 bin/rule_checklist.py --registry R.json --verify --rules-dir rules/

A registry is a JSON list. Each entry: `id`, `source` ("file:line" of the rule), `quote` (a
substring of the rule, found by --verify), `origin` (the incident), `check` (what the reviewer
verifies) and `trigger`:

  {"paths": [regex, ...]}   fires when a CHANGED FILE NAME matches any regex
  {"added": [regex, ...]}   fires when an ADDED LINE matches any regex
  both given                both must hold (a file under the mask AND a line with the sign)
  null                      a process rule: a diff cannot detect it, it is never printed

Output lists only the fired entries. It informs, it does not block: exit 0 even on a hit.
`--verify` is the guard of the registry itself (schema, regexes compile, every quote still
exists in its source file, and with `--marker` every marker line in `--rules-dir` is covered):
exit 1 on a hole. A registry nobody verifies rots into a list of rules that no longer exist.

Standard library only (JSON, not YAML).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REQUIRED_KEYS = ("id", "source", "quote", "origin", "check", "trigger")


def load_registry(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise TypeError(f"{path}: the root must be a list of entries")
    return data


def parse_diff(text: str) -> tuple[list[str], list[str]]:
    """(changed files, added lines) from a unified diff."""
    files: list[str] = []
    added: list[str] = []
    for line in text.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(\S+) b/(\S+)", line)
            if m and m.group(2) not in files:
                files.append(m.group(2))
        elif line.startswith(("+++ ", "--- ")):
            continue
        elif line.startswith("+"):
            added.append(line[1:])
    return files, added


def git_diff(base: str, head: str, cwd: Path) -> str:
    # base...head is from the merge base, like a PR: it does not drag in the base's own changes
    proc = subprocess.run(
        ["git", "diff", "-U0", "--no-color", f"{base}...{head}"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def _any_match(patterns: list[str], values: list[str]) -> bool:
    return any(re.search(p, v) for p in patterns for v in values)


def triggered(entry: dict, files: list[str], added: list[str]) -> bool:
    trig = entry.get("trigger")
    if not trig:
        return False
    paths = trig.get("paths") or []
    adds = trig.get("added") or []
    if not paths and not adds:
        return False
    if paths and not _any_match(paths, files):
        return False
    return not (adds and not _any_match(adds, added))


def select(entries: list[dict], files: list[str], added: list[str]) -> list[dict]:
    return [e for e in entries if triggered(e, files, added)]


def validate(entries: list[dict]) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    for e in entries:
        eid = e.get("id", "<no id>")
        problems += [f"{eid}: missing field {k}" for k in REQUIRED_KEYS if k not in e]
        if eid in seen:
            problems.append(f"{eid}: duplicate id")
        seen.add(eid)
        trig = e.get("trigger")
        if trig is None:
            continue
        if not isinstance(trig, dict) or not (trig.get("paths") or trig.get("added")):
            problems.append(f"{eid}: trigger must be null or hold paths/added")
            continue
        for key in ("paths", "added"):
            for pat in trig.get(key) or []:
                try:
                    re.compile(pat)
                except re.error as exc:
                    problems.append(f"{eid}: bad regex in {key}: {pat!r} ({exc})")
    return problems


def verify_coverage(
    entries: list[dict], root: Path, rules_dir: Path | None, marker: str | None
) -> list[str]:
    """Every quote is still in its source file; with a marker, every marker line is covered."""
    problems: list[str] = []
    by_file: dict[str, int] = {}
    for e in entries:
        src = str(e.get("source", "")).rsplit(":", 1)[0]
        by_file[src] = by_file.get(src, 0) + 1
        path = root / src
        if not path.is_file():
            problems.append(f"{e.get('id')}: no file {src}")
        elif str(e.get("quote", "")) not in path.read_text(encoding="utf-8"):
            problems.append(f"{e.get('id')}: quote not found in {src}")
    if rules_dir and marker:
        for path in sorted(rules_dir.glob("*.md")):
            rel = str(path.relative_to(root))
            lines = sum(
                1
                for ln in path.read_text(encoding="utf-8").splitlines()
                if marker in ln
            )
            if lines != by_file.get(rel, 0):
                problems.append(
                    f"{rel}: {lines} marker line(s), {by_file.get(rel, 0)} registry entries"
                )
    return problems


def render(hits: list[dict], total: int, nulls: int, label: str) -> str:
    out = [
        (
            f"rule_checklist {label}: fired {len(hits)} of {total} "
            f"({nulls} process rule(s) have no diff trigger: the reviewer checks them)"
        )
    ]
    for e in hits:
        out.append(f"- {e['id']} [{e['source']}] {e['check']}")
        out.append(f'    rule: "{e["quote"]}" | origin: {e["origin"]}')
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--registry", required=True)
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--repo-dir", type=Path, default=Path.cwd())
    ap.add_argument("--diff-file", help="a ready unified diff instead of git")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--rules-dir", type=Path, default=None)
    ap.add_argument(
        "--marker", default=None, help="line marker that makes a rule, e.g. '!!'"
    )
    args = ap.parse_args(argv)

    entries = load_registry(Path(args.registry))
    if args.verify:
        problems = validate(entries) + verify_coverage(
            entries, args.repo_dir.resolve(), args.rules_dir, args.marker
        )
        print("\n".join(problems))
        print(
            f"rule_checklist --verify: {len(entries)} entries, {len(problems)} problem(s)"
        )
        return 1 if problems else 0

    if args.diff_file:
        text = Path(args.diff_file).read_text(encoding="utf-8")
        label = f"diff-file {args.diff_file}"
    else:
        text = git_diff(args.base, args.head, args.repo_dir)
        label = f"{args.base}...{args.head}"
    files, added = parse_diff(text)
    nulls = sum(1 for e in entries if not e.get("trigger"))
    print(render(select(entries, files, added), len(entries), nulls, label))
    return 0


if __name__ == "__main__":
    sys.exit(main())
