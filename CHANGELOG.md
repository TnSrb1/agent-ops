# Changelog

Format: newest first. Versions follow semantic versioning for the files you copy (hooks,
launcher, tools): a change in a hook's exit codes or an environment variable's meaning is
a major change.

## 1.1.0 (planned tag; the tag is set at publication)

Added
- `bin/pr_watch.py`: watch open PRs for a merge conflict, an approval older than the last
  commit, and a forgotten draft (`docs/CATCHERS.md`).
- `bin/rule_checklist.py` with `docs/RULES.example.md` and `docs/rule_checklist.example.json`:
  the rules a diff touches, as a checklist for the reviewer.
- `bin/review_metrics.py`: score reviews by what happened afterwards (reverts, hotfixes,
  closed PRs, fix rounds).
- `bin/feature_map.py`: a gate step in observe mode that lists what vanished from the screens;
  it needs a render command of your own and says so when it has none.
- `assets/catch.svg` (light and dark): how a bad PR is caught, layer by layer.
- `docs/INCIDENTS.md`: six new entries (26 to 31: a silent watcher, collection errors in a
  mirror, a limit followed by paid usage, an anonymiser gap, a changed sample, a healthcheck on
  a long operation).
- `tests/test_catchers.py`: 4 tools, no network.

Changed
- `assets/loop`, `assets/train`, `assets/watch` show the new watchers in their places.
- README: contents table, measured numbers with the command and the date, core and Pro table.

Next version
- An architecture ratchet (a check that the count of layering violations only goes down), a
  "checks come from main" rule for the gate, and an end-to-end verify step are in the
  private tree but are not generalised yet.

Unchanged
- Hooks, launcher, prompts and skills keep their interface; nothing was removed.

## 1.0.0 (planned tag; the tag is set at publication)

Added
- `bin/watch_release.py`: watch a release for N minutes after roll-out and roll back
  automatically on a sustained failure (`docs/RELEASE_WATCH.md`).
- `bin/loop_lag.py`: stall watchdog for an asyncio event loop, sampling every tick and
  reporting stalls caused by other threads (`docs/OBSERVABILITY.md`).
- `bin/wilson.py`: alert on the lower bound of a failure rate instead of the raw share.
- `bin/pr_stats.py`: counts and durations of a PR stream from the host's own data, with
  round-down "+" publication.
- Docs: `QUICKSTART`, `ACCEPTANCE`, `RELEASE_WATCH`, `OBSERVABILITY`, `INCIDENTS` (25 entries
  in four fields each), `CASE_TENDERSRB` (measured numbers with the method).
- Project files: `CHANGELOG`, `COMPATIBILITY`, `SECURITY`, `CONTRIBUTING`.
- `MERGE_TRAIN`: a section on the dispatcher's batching, stale approvals and locks.

Changed
- README rewritten as a product page: audience, quick start, contents, limits. The incident
  list moved to `docs/INCIDENTS.md`.

Unchanged
- Hooks, launcher, prompts and skills keep their interface; nothing was removed.

## 0.x

Pre-release snapshots published from November 2026 (hooks, launcher, prompts, six skills,
seven docs, two diagrams).
