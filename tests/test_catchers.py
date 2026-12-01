"""Tests for bin/pr_watch.py, bin/rule_checklist.py, bin/review_metrics.py, bin/feature_map.py.
No network: gh is replaced by a function, git runs on a throwaway repository."""

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "bin" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pw = load("pr_watch")
rc = load("rule_checklist")
rm = load("review_metrics")
fm = load("feature_map")

NOW = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.UTC)


# ---------------------------------------------------------------- pr_watch


def pr(n, sha="a" * 40, **kw):
    base = {
        "number": n,
        "title": f"t{n}",
        "headRefName": "worker/x",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "updatedAt": "2026-11-28T11:00:00Z",
        "headRefOid": sha,
    }
    base.update(kw)
    return base


def sigs(prs, **kw):
    args = {"now": NOW, "stale_hours": 24, "branch_prefix": "worker/"}
    args.update(kw)
    return [(s.number, s.kind) for s in pw.find_signals(prs, **args)]


def test_conflict_is_a_signal_and_unknown_is_not():
    assert sigs([pr(1, mergeable="CONFLICTING"), pr(2, mergeable="UNKNOWN")]) == [
        (1, "conflict")
    ]


def test_forgotten_draft_only_on_worker_branches_after_the_threshold():
    old = "2026-11-26T11:00:00Z"
    prs = [
        pr(1, isDraft=True, updatedAt=old),
        pr(2, isDraft=True, updatedAt=old, headRefName="human/x"),
        pr(3, isDraft=True),
        pr(4, isDraft=False, updatedAt=old),
    ]
    assert sigs(prs) == [(1, "idle")]


def test_stale_approval_rules():
    head = "b" * 40
    prs = [pr(n, sha=head) for n in (1, 2, 3, 4, 5)]
    approvals = {"1": head, "2": "c" * 40, "3": "c" * 40, "4": "c" * 40}
    got = sigs(
        prs,
        approvals=approvals,
        stale_files={"1", "5"},
        blocked={"4"},
        admits=lambda approved, h: True if approved == "c" * 40 and h == head else None,
    )
    # 1: approved on the current head, an old stale_1 does not count; 2,3: admitted;
    # 4: blocked; 5: stale file and no approval line -> signal
    assert got == [(5, "stale_approval")]
    assert sigs(prs[1:2], approvals=approvals, admits=lambda a, h: False) == [
        (2, "stale_approval")
    ]
    assert sigs(prs[1:2], approvals=approvals, admits=lambda a, h: None) == []
    assert sigs(prs[1:2], approvals=None) == []


def test_min_pr_skips_old_numbers():
    assert sigs([pr(5, mergeable="CONFLICTING")], min_pr=10) == []


def test_debounce_by_sha_and_state_cleanup():
    s = pw.keys_of(
        pw.find_signals(
            [pr(1, mergeable="CONFLICTING")], now=NOW, stale_hours=1, branch_prefix="x"
        )
    )
    new, state = pw.advance_state(s, set())
    assert new == s and state == s
    new, state = pw.advance_state(s, state)
    assert new == set()
    new, state = pw.advance_state(set(), state)
    assert state == set()


def test_message_is_cut_by_lines_within_the_limit():
    many = [pw.Signal(i, "conflict", "a", "x" * 200) for i in range(300)]
    text = pw.format_message(many, "o/r")
    assert len(text) <= pw.MSG_MAX_CHARS
    assert text.splitlines()[-1].startswith("... and ")
    assert "o/r#0" in text


def git(cwd, *args, env=None):
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()


def commit(cwd, name, author, msg="m"):
    (cwd / name).write_text(name)
    git(cwd, "add", name)
    git(
        cwd, "-c", f"user.name={author}", "-c", "user.email=a@b.c", "commit", "-qm", msg
    )
    return git(cwd, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_admission_rule_on_a_real_repository(repo):
    approved = commit(repo, "a", "Boss Person")
    mine = commit(repo, "b", "Boss Person")
    other = commit(repo, "c", "Some Worker")
    admits = pw.make_admits(repo, frozenset({"Boss Person"}))
    assert admits(approved, mine) is True
    assert admits(approved, other) is False  # a worker commit after the approval
    assert admits("f" * 40, other) is None  # an object the clone does not know
    git(repo, "checkout", "-q", "-b", "side", approved)
    forced = commit(repo, "d", "Boss Person")
    assert admits(mine, forced) is False  # not an ancestor: force-push


def test_approvals_directory(tmp_path):
    (tmp_path / "approve_1").write_text("abc\n")
    (tmp_path / "stale_2").write_text("merge failed: text, not a sha")
    (tmp_path / "block_3").write_text("")
    (tmp_path / "noise").write_text("")
    approvals, stale = pw.load_approvals(tmp_path)
    assert approvals == {"1": "abc"} and stale == {"2"}
    assert pw.blocked_numbers(tmp_path) == {"3"}
    assert pw.load_approvals(tmp_path / "missing") is None
    assert pw.load_approvals(None) is None


class Proc:
    def __init__(self, out="", rc=0):
        self.stdout, self.stderr, self.returncode = out, "", rc


def test_fetch_failures_are_quiet():
    assert pw.fetch_prs("o/r", run=lambda *a, **k: Proc(rc=1)) is None
    assert pw.fetch_prs("o/r", run=lambda *a, **k: Proc("not json")) is None
    assert pw.fetch_prs("o/r", run=lambda *a, **k: Proc('{"a":1}')) is None
    assert pw.fetch_prs("o/r", run=lambda *a, **k: Proc("[]")) == []


def test_main_sends_once_then_is_silent_and_heartbeat_speaks(
    tmp_path, monkeypatch, capsys
):
    prs = [pr(1, mergeable="CONFLICTING")]
    monkeypatch.setattr(pw, "fetch_prs", lambda repo: prs)
    state = tmp_path / "s.json"
    argv = ["--repo", "o/r", "--state", str(state), "--heartbeat-hours", "6"]
    assert pw.main(argv, now=NOW) == 0
    assert "conflict with the base branch" in capsys.readouterr().out
    # same signal an hour later: no new signal, heartbeat not due (message was just sent)
    assert pw.main(argv, now=NOW + dt.timedelta(hours=1)) == 0
    out = capsys.readouterr().out
    assert "no new signals" in out and "alive" not in out
    # seven hours after the last message: silence is broken by "alive"
    assert pw.main(argv, now=NOW + dt.timedelta(hours=7)) == 0
    assert (
        "pr-watch: alive, 1 open PR(s), 1 active signal(s)" in capsys.readouterr().out
    )


def test_failed_send_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(pw, "fetch_prs", lambda repo: [pr(1, mergeable="CONFLICTING")])
    monkeypatch.setattr(pw, "send", lambda text, cmd, run=None: False)
    state = tmp_path / "s.json"
    pw.main(["--repo", "o/r", "--state", str(state)], now=NOW)
    keys, _ = pw.load_state(state)
    assert keys == set()  # not recorded: the next run repeats the message


def test_notify_command_gets_the_text_as_last_argument(tmp_path):
    out = tmp_path / "got.txt"
    script = tmp_path / "n.sh"
    script.write_text(f'#!/bin/sh\nprintf "%s" "$1" > {out}\n')
    assert pw.send("hello", f"sh {script}") is True
    assert out.read_text() == "hello"
    assert pw.send("x", "/nonexistent/cmd") is False


# ---------------------------------------------------------------- rule_checklist

DIFF = """diff --git a/migrations/001.sql b/migrations/001.sql
--- /dev/null
+++ b/migrations/001.sql
@@ -0,0 +1 @@
+CREATE TABLE t (id int);
diff --git a/web/a.html b/web/a.html
--- a/web/a.html
+++ b/web/a.html
@@ -1 +1 @@
+<button onclick="go()">x</button>
"""


def reg(tmp_path):
    return rc.load_registry(ROOT / "docs" / "rule_checklist.example.json")


def test_example_registry_selects_by_path_and_added_line(tmp_path):
    entries = reg(tmp_path)
    files, added = rc.parse_diff(DIFF)
    assert files == ["migrations/001.sql", "web/a.html"]
    assert sorted(e["id"] for e in rc.select(entries, files, added)) == [
        "DB-01",
        "UI-01",
    ]


def test_both_blocks_must_hold_and_process_rules_never_fire():
    entry = {"trigger": {"paths": ["^a/"], "added": ["boom"]}}
    assert not rc.triggered(entry, ["a/x"], ["calm"])  # path only
    assert not rc.triggered(entry, ["b/x"], ["boom"])  # line only
    assert rc.triggered(entry, ["a/x"], ["a boom"])
    assert not rc.triggered({"trigger": None}, ["a/x"], ["boom"])
    assert not rc.triggered({"trigger": {}}, ["a/x"], ["boom"])


def test_example_registry_verifies_against_its_source():
    entries = rc.load_registry(ROOT / "docs" / "rule_checklist.example.json")
    assert rc.validate(entries) == []
    assert rc.verify_coverage(entries, ROOT, None, None) == []


def test_verify_finds_each_kind_of_hole(tmp_path):
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "r.md").write_text("!! one\n!! two\nplain\n")
    entries = [
        {
            "id": "A",
            "source": "rules/r.md:1",
            "quote": "one",
            "origin": "o",
            "check": "c",
            "trigger": None,
        },
        {
            "id": "A",
            "source": "rules/r.md:2",
            "quote": "gone",
            "origin": "o",
            "check": "c",
            "trigger": {"added": ["("]},
        },
        {
            "id": "B",
            "source": "rules/none.md:1",
            "quote": "x",
            "origin": "o",
            "check": "c",
            "trigger": {},
        },
        {"id": "C", "trigger": None},
    ]
    problems = "\n".join(
        rc.validate(entries)
        + rc.verify_coverage(entries, tmp_path, tmp_path / "rules", "!!")
    )
    for needle in (
        "A: duplicate id",
        "bad regex",
        "B: trigger must be null",
        "C: missing field source",
        "A: quote not found",
        "B: no file rules/none.md",
    ):
        assert needle in problems
    # rules/r.md has 2 marker lines and 2 registry entries (both A): covered; none.md absent
    assert "marker line" not in problems


def test_marker_coverage_counts_lines(tmp_path):
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "r.md").write_text("!! one\n!! two\n")
    entries = [
        {
            "id": "A",
            "source": "rules/r.md:1",
            "quote": "one",
            "origin": "o",
            "check": "c",
            "trigger": None,
        }
    ]
    problems = rc.verify_coverage(entries, tmp_path, tmp_path / "rules", "!!")
    assert problems == ["rules/r.md: 2 marker line(s), 1 registry entries"]


def test_cli_prints_hits_and_verify_exit_codes(tmp_path, capsys):
    d = tmp_path / "x.diff"
    d.write_text(DIFF)
    registry = str(ROOT / "docs" / "rule_checklist.example.json")
    assert rc.main(["--registry", registry, "--diff-file", str(d)]) == 0
    out = capsys.readouterr().out
    assert "fired 2 of 4" in out and "1 process rule(s)" in out and "DB-01" in out
    assert rc.main(["--registry", registry, "--verify", "--repo-dir", str(ROOT)]) == 0
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"id": "Z"}]))
    assert (
        rc.main(["--registry", str(bad), "--verify", "--repo-dir", str(tmp_path)]) == 1
    )


def test_git_diff_is_taken_from_the_merge_base(repo):
    commit(repo, "a", "x")
    git(repo, "checkout", "-q", "-b", "feat")
    commit(repo, "mine.html", "x")
    git(repo, "checkout", "-q", "main")
    commit(repo, "theirs.html", "x")
    files, _ = rc.parse_diff(rc.git_diff("main", "feat", repo))
    assert files == ["mine.html"]


# ---------------------------------------------------------------- review_metrics


def mk(n, title="feat", branch="worker/x", merged="2026-11-20T00:00:00Z", **kw):
    return rm.PR(
        n, title, branch, rm._parse_time(merged), None, kw.pop("oid", f"{n:040x}"), **kw
    )


def test_fix_round_counting():
    heads = ["feat: a", "x fix1: t", "x fix1: u", "fix2: v", "prefix2: not a round"]
    assert rm.fix_rounds(heads) == 2
    assert rm.fix_rounds([]) == 0


@pytest.mark.parametrize(
    "branch,title,want",
    [
        ("worker/fix-x", "t", True),
        ("hotfix/x", "t", True),
        ("worker/x", "fix(scope): t", True),
        ("worker/x", "fix1: t", True),
        ("worker/x", "prefix: t", False),
        ("worker/feature", "Fixture data", False),
    ],
)
def test_is_fix_pr(branch, title, want):
    assert rm.is_fix_pr(branch, title) is want


def test_revert_detection_three_ways_and_the_squash_body_trap():
    p = mk(7, title="Add thing", commit_oids=["abcdef1234567" + "0" * 27])
    assert rm.is_revert_of(p, 'Revert "Add thing (#7)"', "")
    assert rm.is_revert_of(p, 'Revert "Add thing"', "")
    assert rm.is_revert_of(p, "Revert something", "Reverts #7")
    assert rm.is_revert_of(p, "Revert something", "This reverts commit abcdef1")
    assert not rm.is_revert_of(p, "Revert something", "Reverts #8")
    # the squash body of a PR quotes its own inner revert: not a revert of the PR
    assert not rm.is_revert_of(p, "Add thing (#7)", "This reverts commit abcdef1")


def test_parse_diff_keeps_content_that_looks_like_a_header():
    text = (
        "diff --git a/f.sql b/f.sql\n--- a/f.sql\n+++ b/f.sql\n@@ -3 +3 @@\n"
        "--- removed comment\n+++ added plus\n"
        "diff --git a/g.txt b/g.txt\n--- a/g.txt\n+++ b/g.txt\n@@ -0,0 +1,2 @@\n+x\n+real line\n"
    )
    d = rm.parse_diff(text)
    assert d.removed == {"f.sql": {"-- removed comment"}}
    assert d.added == {
        "f.sql": {"++ added plus"},
        "g.txt": {"real line"},
    }  # "x" is under 3 chars


def test_rounds_are_counted_on_own_commits_only():
    a = mk(
        1,
        merged="2026-11-10T00:00:00Z",
        commit_oids=["o1", "o2"],
        commit_headlines=["feat", "fix1: a"],
    )
    b = mk(
        2,
        merged="2026-11-11T00:00:00Z",
        commit_oids=["o1", "o2", "o3"],
        commit_headlines=["feat", "fix1: a", "feat b"],
    )
    rm.attribute_commits([a, b])
    assert rm.fix_rounds(a.commit_headlines) == 1
    assert rm.fix_rounds(b.commit_headlines) == 0  # the train carried a's round into b


def metrics(prs, reverts, diffs):
    return rm.compute_metrics(
        prs, reverts, lambda oid: diffs.get(oid, rm.Diff()), NOW, 30
    )


def test_hotfix_is_a_fix_pr_removing_a_line_the_pr_added_within_a_week():
    p = mk(1, merged="2026-11-20T00:00:00Z")
    f = mk(2, title="fix(x): y", merged="2026-11-22T00:00:00Z")
    late = mk(3, title="fix: z", merged="2026-11-29T00:00:00Z")
    other = mk(4, title="feature", merged="2026-11-21T00:00:00Z")
    diffs = {
        p.merge_oid: rm.Diff(added={"a.py": {"bug = 1"}}),
        f.merge_oid: rm.Diff(removed={"a.py": {"bug = 1"}}),
        late.merge_oid: rm.Diff(removed={"a.py": {"bug = 1"}}),
        other.merge_oid: rm.Diff(removed={"a.py": {"bug = 1"}}),
    }
    m = metrics([p, f, other], [], diffs)
    assert m.hotfixed == {1: 2}  # the feature PR (4) is not a fix PR
    assert m.rolled_back == {1}
    m = metrics([p, late], [], diffs)
    assert m.hotfixed == {}  # outside seven days
    diffs[f.merge_oid] = rm.Diff(removed={"b.py": {"bug = 1"}})
    assert metrics([p, f], [], diffs).hotfixed == {}  # other file


def test_revert_wins_over_hotfix_and_summary_is_literal():
    p = mk(1, title="Add")
    f = mk(2, title="fix: x", merged="2026-11-21T00:00:00Z")
    diffs = {
        p.merge_oid: rm.Diff(added={"a": {"line1"}}),
        f.merge_oid: rm.Diff(removed={"a": {"line1"}}),
    }
    closed = rm.PR(
        9, "dropped", "worker/z", None, rm._parse_time("2026-11-25T00:00:00Z"), None
    )
    m = metrics([p, f, closed], [('Revert "Add"', "")], diffs)
    assert m.reverted == {1} and m.hotfixed == {}
    assert rm.summary_lines(m) == [
        "Window: 30 days. Merged PRs: 2",
        "Rolled back: 1 (50.0%): revert 1, hotfix within 7 days 0",
        "Closed without merge: 1",
        "Fix rounds: PRs with at least one 0, rounds in total 0, per PR 0.00",
    ]
    assert rm.detail_lines(m) == [
        "  #1 Add: revert",
        "  #9 closed without merge: dropped",
    ]


def test_empty_window_has_no_division_by_zero():
    assert "n/a" in rm.summary_lines(metrics([], [], {}))[1]


def test_message_fits_the_limit():
    prs = [mk(i, title="t" * 70, merged="2026-11-20T00:00:00Z") for i in range(1, 400)]
    m = metrics(prs, [(f'Revert "{p.title}"', "") for p in prs[:1]], {})
    m.reverted = {p.number for p in prs}
    assert len(rm.format_message(m)) <= rm.MSG_MAX_CHARS


def test_review_metrics_on_a_real_repository(repo):
    commit(repo, "a", "x")
    base = commit(repo, "b", "x", "Add b (#5)")
    git(
        repo, "-c", "user.name=x", "-c", "user.email=a@b.c", "revert", "--no-edit", base
    )  # "This reverts commit <base>"
    log = rm.git_log_reverts(repo, "main", dt.datetime(2000, 1, 1, tzinfo=dt.UTC))
    p = mk(5, title="Add b", oid=base)
    assert metrics([p], log, {}).reverted == {5}
    d = rm.make_diff_of(repo)(base)
    assert (
        d.added == {} or "b" in d.added
    )  # one-char lines are noise; the call must not fail


# ---------------------------------------------------------------- feature_map

PAGE = """<h1 id="top">x</h1><a href="/item/12">Open 3 items</a>
<form method="post" action="/save"><button>Save</button><input type="submit" value="Go"></form>
<details><summary>More</summary><p>t</p></details><div data-x="1" id="row-7f3a9c1b2d"></div>"""


def test_extract_functions_literal():
    assert fm.extract_functions(PAGE) == {
        "block|#top|",
        "block|#row-N|",
        "data|data-x|",
        "link|Open N items|/item/N",
        "form|POST|/save",
        "button|Save|",
        "button|Go|",
        "details|More|",
    }


def snap(pages, statuses=None, skipped=None):
    return {
        "pages": {
            k: {"status": (statuses or {}).get(k, 200), "functions": sorted(v)}
            for k, v in pages.items()
        },
        "skipped": skipped or {},
    }


def test_compare_reports_lost_added_and_vanished_screens():
    base = snap({"a.html": {"x", "y"}, "b.html": {"z"}, "c.html": {"w"}})
    head = snap(
        {"a.html": {"x", "n"}, "c.html": {"w"}, "d.html": set()},
        statuses={"c.html": 500},
    )
    missing, added = fm.compare(base, head)
    assert missing == [
        "a.html :: y",
        "b.html :: <screen unavailable: no page>",
        "c.html :: <screen unavailable: 500>",
    ]
    assert added == ["a.html :: n", "d.html :: <new screen>"]


def test_snapshot_reads_pages_statuses_and_skipped(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "p.html").write_text('<a href="/x">Go</a>')
    (tmp_path / "statuses.json").write_text(json.dumps({"gone.html": 404}))
    (tmp_path / "skipped.json").write_text(json.dumps({"/item/{id}": "needs an id"}))
    s = fm.snapshot(tmp_path)
    assert s["pages"]["sub/p.html"] == {"status": 200, "functions": ["link|Go|/x"]}
    assert s["pages"]["gone.html"] == {"status": 404, "functions": []}
    assert fm.coverage(s) == (
        1,
        3,
        ["gone.html [404]", "/item/{id} [not rendered: needs an id]"],
    )


def test_exit_codes_per_mode(capsys):
    assert fm.exit_code(["x"], "observe") == 0
    assert fm.exit_code(["x"], "enforce") == 1
    assert fm.exit_code([], "enforce") == 0
    assert fm.not_executed("observe", "no docker") == 0
    assert fm.not_executed("enforce", "no docker") == 3
    assert "NOT EXECUTED: no docker" in capsys.readouterr().out


RENDER = (
    "python3 -c \"import os,pathlib;o=pathlib.Path(os.environ['FEATURE_MAP_OUT']);"
    "t=pathlib.Path('page.txt').read_text();(o/'a.html').write_text(t)\""
)


def test_check_end_to_end_observe_and_enforce(repo, capsys):
    (repo / "page.txt").write_text('<a href="/a">Keep</a><button>Delete</button>')
    git(repo, "add", "page.txt")
    git(repo, "-c", "user.name=x", "-c", "user.email=a@b.c", "commit", "-qm", "base")
    (repo / "page.txt").write_text('<a href="/a">Keep</a>')  # the head lost a button
    args = [
        "check",
        "--base-ref",
        "HEAD",
        "--render-cmd",
        RENDER,
        "--repo-dir",
        str(repo),
    ]
    assert fm.main(args + ["--mode", "observe"]) == 0
    out = capsys.readouterr().out
    assert "- LOST: a.html :: button|Delete|" in out and "covered 1 of 1 screens" in out
    assert fm.main(args + ["--mode", "enforce"]) == 1
    capsys.readouterr()
    assert (
        fm.main(
            [
                "check",
                "--base-ref",
                "nope",
                "--render-cmd",
                RENDER,
                "--repo-dir",
                str(repo),
            ]
        )
        == 0
    )
    assert "NOT EXECUTED: no base ref nope" in capsys.readouterr().out
    broken = [
        "check",
        "--base-ref",
        "HEAD",
        "--render-cmd",
        "exit 3",
        "--repo-dir",
        str(repo),
        "--mode",
        "enforce",
    ]
    assert fm.main(broken) == 3
    assert "NOT EXECUTED: render command rc=3" in capsys.readouterr().out
