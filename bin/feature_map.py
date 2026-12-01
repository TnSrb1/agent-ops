#!/usr/bin/env python3
"""A feature map for a gate step: what a user can do on each screen, before and after a change.

A review rule such as "never remove a function without the owner's word" needs a fact to rest on:
which buttons, action links, forms, details blocks and elements with an id exist on a screen in
the base and in the head. This tool extracts that list from rendered HTML (standard library
parser) and compares two maps. A function that disappeared is a signal for the review.

What is extracted, per page:
  link     `<a href>` with text (digits in the href become N)
  button   `<button>` and `<input type=submit|button>` with text (+ formaction)
  form     `<form>`: method and action
  details  a `<details>` block, by the text of its `<summary>`
  block    any element with an `id` (digits and long hex become N)
  data     the NAME of a `data-*` attribute (values are dynamic)

THE RENDER IS YOURS, AND THAT IS THE HONEST LIMIT. This tool does not start your application.
You give it `--render-cmd`: a command that writes one `.html` file per screen into the directory
named in `$FEATURE_MAP_OUT` (optional `statuses.json`: {"path.html": 200}; optional
`skipped.json`: {"screen": "why it was not rendered"}). `check` runs it twice with the SAME
data, once in a copy of the base ref and once in the current tree, and compares. Everything the
map says depends on how faithfully that command renders: stable fixture data, frozen time and
no random ids, otherwise every run differs. A screen the command did not render is not covered,
and "no function lost" only means "none lost among the covered screens". `check` always prints
the coverage line for this reason.

  feature_map.py snapshot --pages-dir DIR [--out map.json]
  feature_map.py compare  --base base.json --head head.json [--mode observe|enforce]
  feature_map.py check    --base-ref REF --render-cmd "python3 render.py" [--mode ...]

Modes (`--mode`, or env FEATURE_MAP_MODE; default `observe`):
  observe  losses are printed, exit 0: the step watches and never fails the gate
  enforce  a loss is exit 1; a map that could not be taken is exit 3
A step that did not run prints "NOT EXECUTED: <reason>" and is never reported as "nothing lost".
Start in `observe`, read the output for a few weeks, then decide about `enforce`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

SCHEMA = 1
_NUM = re.compile(r"\d+")
_HEXID = re.compile(r"[0-9a-fA-F]{8,}")


def norm(text: str) -> str:
    """Collapse spaces, digits -> N (counters and ids do not make a function \"different\")."""
    flat = " ".join(text.split())
    return _NUM.sub("N", flat)[:80]


def norm_id(value: str) -> str:
    return _NUM.sub("N", _HEXID.sub("N", value.strip()))


@dataclass
class _Open:
    tag: str
    kind: str
    target: str
    text: list[str] = field(default_factory=list)


class _Collector(HTMLParser):
    """Collects the functions of a screen from HTML. Result: ``items``, a set of keys."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: set[str] = set()
        self._stack: list[_Open] = []

    def _emit(self, kind: str, label: str, target: str) -> None:
        self.items.add(f"{kind}|{label}|{target}")

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if a.get("id"):
            self._emit("block", "#" + norm_id(a["id"]), "")
        for name in a:
            if name.startswith("data-"):
                self._emit("data", name, "")
        if tag == "form":
            self._emit(
                "form",
                a.get("method", "get").upper() or "GET",
                norm(a.get("action", "")) or "(self)",
            )
        elif tag == "input" and a.get("type", "").lower() in {"submit", "button"}:
            label = norm(a.get("value", "")) or "(no text)"
            self._emit("button", label, norm(a.get("formaction", "")))
        elif tag == "a" and a.get("href"):
            self._stack.append(_Open("a", "link", norm(a["href"])))
        elif tag == "button":
            self._stack.append(_Open("button", "button", norm(a.get("formaction", ""))))
        elif tag == "summary":
            self._stack.append(_Open("summary", "details", ""))

    def handle_data(self, data):
        if self._stack:
            self._stack[-1].text.append(data)

    def handle_endtag(self, tag):
        # close the nearest open element with the same tag (a stack)
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i].tag == tag:
                item = self._stack.pop(i)
                label = norm("".join(item.text)) or "(no text)"
                self._emit(item.kind, label, item.target)
                return


def extract_functions(html: str) -> set[str]:
    """Set of keys ``kind|label|target`` of the functions a page offers."""
    collector = _Collector()
    collector.feed(html)
    collector.close()
    return collector.items


def compare(base: dict, head: dict) -> tuple[list[str], list[str]]:
    """Compare two maps ``{page: {"status", "functions"}}``.

    Returns (missing, added): lines ``page :: key``. A page that answered 200 in the base and
    does not in the head gives ``page :: <screen unavailable: ...>``.
    """
    missing: list[str] = []
    added: list[str] = []
    for page, b in sorted(base.get("pages", {}).items()):
        h = head.get("pages", {}).get(page)
        if h is None or (b.get("status") == 200 and h.get("status") != 200):
            if b.get("status") == 200:
                now = h.get("status") if h else "no page"
                missing.append(f"{page} :: <screen unavailable: {now}>")
            continue
        bf, hf = set(b.get("functions", [])), set(h.get("functions", []))
        missing += [f"{page} :: {k}" for k in sorted(bf - hf)]
        added += [f"{page} :: {k}" for k in sorted(hf - bf)]
    for page in sorted(set(head.get("pages", {})) - set(base.get("pages", {}))):
        added.append(f"{page} :: <new screen>")
    return missing, added


def snapshot(pages_dir: Path) -> dict:
    """Directory of rendered pages -> map. Page key: the relative path of the .html file."""
    statuses: dict = {}
    sp = pages_dir / "statuses.json"
    if sp.is_file():
        statuses = json.loads(sp.read_text(encoding="utf-8"))
    skipped: dict = {}
    kp = pages_dir / "skipped.json"
    if kp.is_file():
        skipped = json.loads(kp.read_text(encoding="utf-8"))
    pages: dict = {}
    for path in sorted(pages_dir.rglob("*.html")):
        rel = path.relative_to(pages_dir).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        pages[rel] = {
            "status": statuses.get(rel, 200),
            "functions": sorted(extract_functions(text)),
        }
    for rel, status in statuses.items():  # a screen that answered but wrote no file
        pages.setdefault(rel, {"status": status, "functions": []})
    return {"schema": SCHEMA, "pages": pages, "skipped": skipped}


def coverage(fmap: dict) -> tuple[int, int, list[str]]:
    """(covered, total, not covered with the reason). Covered: status 200."""
    pages = fmap.get("pages", {})
    bad = [
        f"{p} [{v.get('status')}]"
        for p, v in sorted(pages.items())
        if v.get("status") != 200
    ]
    bad += [
        f"{p} [not rendered: {why}]"
        for p, why in sorted(fmap.get("skipped", {}).items())
    ]
    total = len(pages) + len(fmap.get("skipped", {}))
    return total - len(bad), total, bad


def exit_code(missing: list[str], mode: str) -> int:
    return 1 if (missing and mode == "enforce") else 0


def not_executed(mode: str, reason: str) -> int:
    """The step did not run (no base, the render failed): not "nothing lost"."""
    print(f"NOT EXECUTED: {reason}")
    return 0 if mode == "observe" else 3


def report(base: dict, head: dict, mode: str, label: str) -> int:
    missing, added = compare(base, head)
    print(f"feature_map check ({label}, mode={mode})")
    cov, total, bad = coverage(head)
    print(
        f"  covered {cov} of {total} screens; not covered: "
        + ("; ".join(bad) or "none")
    )
    for line in added:
        print(f"  + added: {line}")
    for line in missing:
        print(f"  - LOST: {line}")
    if not missing:
        print(f"  nothing lost (among {cov} covered screens)")
    return exit_code(missing, mode)


def render_tree(root: Path, render_cmd: str) -> dict:
    """Run the render command with `root` as the working directory; return the map."""
    out = Path(tempfile.mkdtemp(prefix="fmap_out_"))
    try:
        env = {**os.environ, "FEATURE_MAP_OUT": str(out)}
        proc = subprocess.run(
            render_cmd,
            shell=True,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        if proc.returncode != 0:
            raise RenderFailed(f"render command rc={proc.returncode} in {root.name}")
        return snapshot(out)
    finally:
        shutil.rmtree(out, ignore_errors=True)


class RenderFailed(Exception):
    pass


def cmd_check(args) -> int:
    mode = args.mode or os.environ.get("FEATURE_MAP_MODE", "observe")
    if mode not in {"observe", "enforce"}:
        print(f"feature_map: mode must be observe|enforce, not {mode!r}")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="fmap_base_"))
    try:
        archive = subprocess.run(
            ["git", "-C", args.repo_dir, "archive", args.base_ref],
            capture_output=True,
            check=False,
        )
        if archive.returncode != 0:
            return not_executed(mode, f"no base ref {args.base_ref}")
        subprocess.run(["tar", "-x", "-C", str(tmp)], input=archive.stdout, check=True)
        try:
            head = render_tree(Path(args.repo_dir), args.render_cmd)
            base = render_tree(tmp, args.render_cmd)
        except (RenderFailed, subprocess.TimeoutExpired, OSError) as exc:
            return not_executed(mode, str(exc) or type(exc).__name__)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return report(base, head, mode, f"base={args.base_ref}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--pages-dir", required=True)
    s.add_argument("--out", default=None)
    c = sub.add_parser("compare")
    c.add_argument("--base", required=True)
    c.add_argument("--head", required=True)
    c.add_argument("--mode", choices=["observe", "enforce"], default=None)
    k = sub.add_parser("check")
    k.add_argument("--base-ref", required=True)
    k.add_argument("--render-cmd", required=True)
    k.add_argument("--repo-dir", default=".")
    k.add_argument("--mode", choices=["observe", "enforce"], default=None)
    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        text = json.dumps(snapshot(Path(args.pages_dir)), indent=1, sort_keys=True)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            print(text)
        return 0
    if args.cmd == "compare":
        mode = args.mode or os.environ.get("FEATURE_MAP_MODE", "observe")
        base = json.loads(Path(args.base).read_text(encoding="utf-8"))
        head = json.loads(Path(args.head).read_text(encoding="utf-8"))
        return report(base, head, mode, "compare")
    return cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
