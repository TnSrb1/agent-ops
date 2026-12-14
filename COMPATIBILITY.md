# Compatibility

What was actually run, not what should work.

| Component | Verified with | How |
|---|---|---|
| Claude Code | 2.1.327 | `claude --version` on the machine that ran the hook tests, 26 November 2026 |
| Claude Code (version on the test machine, 7 December 2026) | 2.1.335 | `claude --version`; the hooks were not re-run on this version |
| Python | 3.12 (CI); 3.10+ expected | the tools use the standard library only; `X | None` annotations need 3.10 |
| git | 2.30+ | worktrees and `merge-base --is-ancestor` |
| `gh` CLI | any recent release | draft PR creation and `gh pr list --json` |
| OS | Linux (Debian/Ubuntu family) | the launcher uses `setsid`; the queue reads `/proc` and the dispatcher needs `flock`; macOS is untested |

## Claude Code interface the hooks rely on

- `PreToolUse` hook: exit code 2 blocks the call and sends stderr to the model.
- `Stop` hook: JSON `{"decision": "block", "reason": ...}` keeps the run going.
- `claude -p` headless mode with `--dangerously-skip-permissions`.

If a new Claude Code release changes any of these, `tests/test_hooks.py` still passes because
it tests the scripts, not the client. After every Claude Code update, run Part A of
`docs/QUICKSTART.md` and one real worker with a trivial brief before trusting a batch.

## Needs outside of this kit (1.1)

- `bin/pr_watch.py` and `bin/review_metrics.py` call `gh` (`gh pr list`, `gh api`), so they
  need a token that can read pull requests; they never write.
- `bin/rule_checklist.py` reads a diff from `git diff`; `bin/feature_map.py` runs a render
  command that you provide. If the render fails it prints `NOT EXECUTED: <reason>`, which is
  not a clean result (exit 3 in `enforce` mode); it is only as good as your render.

## Not verified

- Claude Code versions other than 2.1.327 for the hooks. 2.1.335 is the version installed on the
  test machine on 7 December 2026; it has not been checked against the hook interface above.
- `bin/feature_map.py` against a real application: the tests use a stub render.
- Windows and macOS. The queue (`bin/run_queue.py`, `bin/dispatcher.sh`) is not expected to work
  there: macOS has no `/proc` and no `flock` command.
- The queue with a real `claude` and a real `gh`: its tests use stubs for both.
- Part B of the quickstart (a real worker and a real PR) is written from the launcher's code
  and tests; Part A is a recorded run.
