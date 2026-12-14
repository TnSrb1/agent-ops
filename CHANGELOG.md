# Changelog

Format: newest first. Versions follow semantic versioning for the files you copy (hooks,
launcher, tools): a change in a hook's exit codes or an environment variable's meaning is
a major change.

## 1.2.0

Added
- `bin/run_queue.py` and `bin/dispatcher.sh`: one queue of worker runs with priorities, `after`
  conditions (`pr_merged`, `file_in_main`, `slug_done`), a slot limit, a stale-slot report and
  an automatic pause on a usage limit or when a start cannot be confirmed. A row needs
  `--approved`; only the cheap model is accepted unless the owner lists others in
  `AGENT_OPS_MODELS`. Linux only (`/proc`, `flock`). Tests in `tests/test_queue.py` and, against
  the shipped launcher, `tests/test_queue_launcher.py`.
- Three diagrams, each with a light and a dark file: the path of one task (`assets/contour.svg`), the gate queue ticket (`assets/gate-ticket.svg`) and the handover between sessions (`assets/handover.svg`). Each caption says what is described, not shipped.
- `docs/TASK_LIFECYCLE.md`, `docs/COST_AND_SPEND.md` and `docs/COMPARISON.md`; each section says whether it is shipped, described or advice.
- Incidents 32 (orphaned gates ahead of the merge train; still checked by hand) and 33 (seventeen waiters on one lock), under "Queues (1.2)". The site and README count 33 incidents.

Fixed
- Incident 28 and the spend text no longer promise protection the kit does not have: a removed API key does not cover paid extra usage, and the launcher reads the log once at launch.

## 1.1.1

Fixed
- `bin/run_worker.sh` no longer reports a healthy run as failed: it checks once, after `LIVENESS_WAIT` (60 s), and fails only if the process is gone or the log reports a usage limit; a live process with an empty log is OK, because `claude -p --verbose` in text mode writes its log at the end of the run.
- The `ci.yml` Hygiene step skips only `./site/vendor/` for IPv4 addresses (not any directory named `vendor`), allows Cyrillic only inside the Russian block of `site/index.html`, and the checker (`check_agent_ops.sh`), not `ci.yml`, compares the exempt path instead of the whole line.
- Site numbers and dates were behind the live count: the worker PR count (now one number in English and Russian together), the incident count (25 to 31) and the Pro link.
- Documents claimed a `/docs` publishing folder (the site is published from `gh-pages`), a "link to follow" (now `site/pro.html`) and a tag that does not exist (`v1.0.0`; `v1.1.0` does). Removed.
- Docs now state what the core ships: no run queue, no slot limit, no janitor in the launcher (`SHARED_MACHINE.md`, `ARCHITECTURE.md`); the context-guard constants are in `COORDINATOR_SESSION.md`.
- The two `loop.svg` files are told apart: the core diagram keeps `assets/loop.svg`; the site's eleven-stage diagram is `site/assets/process.svg` (and `process-dark.svg`). The old `site/assets/loop.svg` and `loop-dark.svg` stay, because that address is already published.
- `COMPATIBILITY.md` records the Claude Code version checked on 7 December 2026 (2.1.335), and
  says that hooks were verified only on 2.1.327.
- The long dash is gone from `docs/OBSERVABILITY.md` and `bin/wilson.py`.

## 1.1.0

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

## 1.0.0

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
