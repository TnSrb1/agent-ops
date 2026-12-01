# agent-ops

An operating kit for one pattern: **a coordinator agent that briefs a headless worker, and
refuses to believe the worker's report until it has re-run it.**

It is extracted from the way the product at <https://nab.rs> is built: a Claude Code
session (the *coordinator*) writes atomic task briefs for `claude -p` runs (the *workers*);
each worker works in its own git worktree under hooks, and must hand back a pushed branch and
a draft PR. The coordinator reviews, approves an exact commit, and a merge train gates the
approved PRs together, so that `main` is always a tree that was tested as a whole. The owner
decides about money and about anything irreversible.

**For whom:** one person or a small team who wants an AI coding agent to ship pull requests
without being believed on its word. **Not for:** a team that wants a hosted platform or a
scheduler.

This is working tooling, not a framework. Everything here is a shell script, a hook or a
markdown file you can read in a few minutes.

**In one screen.** A coordinator writes one small brief. A headless worker works in its own
worktree under hooks and returns a pushed branch and a *draft* PR. Seven layers then try to
find what is wrong before it reaches production: the stop hook, three independent reviewers, a
rule checklist, a feature map, one gate on the merged batch, a train that isolates the guilty
PR, and a watch after the roll-out. Nothing is believed on the worker's word.

**60-second start.** Read-only, nothing is installed:

```bash
git clone <this repo> agent-ops && cd agent-ops
python3 -m pytest -q tests                      # the hooks and the tools, no network
gh pr list --state all --limit 5000 --json number,state,createdAt,mergedAt,closedAt,headRefName > prs.json
python3 bin/pr_stats.py prs.json --prefix worker/   # your own PR stream in numbers
python3 bin/pr_watch.py --help                  # the watcher of open PRs
```

The full set-up, with expected output, is under "Quick start" below and in `docs/QUICKSTART.md`.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/loop-dark.svg">
  <img alt="The loop: brief, worker, gate, review, merge, prod check, handover" src="assets/loop.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/train-dark.svg">
  <img alt="The merge train: approve on a sha, precheck, one gate, merge commits, main equals the tested tree" src="assets/train.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/catch-dark.svg">
  <img alt="How a bad PR is caught: draft PR, three reviewers, rule checklist, feature map, gate, merge train, watch after roll-out" src="assets/catch.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/watch-dark.svg">
  <img alt="Release watch: observe after roll-out, roll back on a sustained failure" src="assets/watch.svg">
</picture>

## What is in the box

| Path | What it is |
|---|---|
| `bin/run_worker.sh` | One-command launcher: validates the brief, makes a worktree, pushes the brief, starts `claude -p` detached with the API key unset, checks liveness. `DRY=1` validates only. |
| `hooks/guard_bash.py` | PreToolUse guard: blocks merge, "ready", non-draft PRs, pushes to protected branches, force-push, a test run piped into a commit, and commits that skip hooks with the no-verify flag. |
| `hooks/stop_gate.py` | Stop hook: the run cannot end until the tree is clean, the gate passes on HEAD, HEAD is pushed and a draft PR exists. |
| `hooks/settings.example.json` | How to wire both into Claude Code settings. |
| `prompts/BRIEF_PREAMBLE.md` | Rules every worker run starts with (hard-limit mode, evidence document with empty-implementation checks, quick check on a merge with fresh main, no questions, search for existing code first, probes against shared systems, exit after the PR, one kind of change per PR). |
| `prompts/TASK_TEMPLATE.md` | The shape of one brief. |
| `skills/check-value` | Decide whether a task is real before briefing; verdict in words and numbers. |
| `skills/launch-worker` | Brief, launch, watch and stop a worker; fix runs on the PR's own branch; a run without a start line did not start. |
| `skills/accept-worker-pr` | Accept a worker's PR: re-run evidence, wider tests than the worker ran, three independent reviewers (brief, previous behaviour, standards), approve the exact commit. |
| `skills/merge-deploy` | Who may merge what, approval pinned to a commit, the merge train, backups before migrations, how to confirm a release. |
| `skills/verify-traps` | Specific ways a check lies: accounts, aggregates, flags, tautological assertions, tests red only in the gate. |
| `skills/version-check` | Decide whether to update the tooling now. |
| `bin/watch_release.py` | Watch a release for N minutes after roll-out and roll back on a sustained failure. |
| `bin/loop_lag.py` | Stall watchdog for an asyncio event loop: sampled every tick, names the blocking line or "other thread". |
| `bin/wilson.py` | Alert on the lower bound of a failure rate, not the raw share. |
| `bin/pr_stats.py` | Counts and durations of a PR stream, published round-down with "+". |
| `bin/pr_watch.py` | Watcher of open PRs: a merge conflict, an approval older than the last commit, a forgotten draft. Read-only. |
| `bin/rule_checklist.py` | The rules a diff touches, from your own registry, as a checklist for the reviewer. |
| `bin/review_metrics.py` | Score the review by what happened afterwards: reverts, hotfixes, closed PRs, fix rounds. |
| `bin/feature_map.py` | A gate step in observe mode: what vanished from the screens. Needs a render command of yours. |
| `docs/CATCHERS.md` | The four tools above: what each catches, the incident behind it, how to wire it. |
| `docs/QUICKSTART.md` | A clean machine to a first accepted PR, about 15 minutes. |
| `docs/ACCEPTANCE.md` | How a PR is accepted: evidence, three reviewers, verdict as data. |
| `docs/RELEASE_WATCH.md`, `docs/OBSERVABILITY.md` | Production as a check after merge; what to alert on. |
| `docs/INCIDENTS.md` | 31 anonymised incidents: symptom, cause, rule, check. |
| `docs/CASE_TENDERSRB.md` | Measured numbers from the product this came from, with the method. |
| `docs/ARCHITECTURE.md` | The map and the invariants. |
| `docs/COORDINATOR_LOOP.md` | Essay: how a coordinator ships code with a headless worker. |
| `docs/VERIFYING_AI_PRS.md` | Essay: how to verify a PR written by an AI. |
| `docs/MEMORY_LAYERS.md` | When an observation may become a rule. |
| `docs/MERGE_TRAIN.md` | How approved PRs are merged in batches with one gate, so that `main` equals the tested tree. |
| `docs/COORDINATOR_SESSION.md` | Hooks that guard the coordinator itself: facts at session start, context guard, handover while gates run. |
| `docs/SHARED_MACHINE.md` | Several agents on one small machine: FIFO gate lock, slot limit, janitor, flaky tests with reasons. |
| `assets/` | The loop, the merge train, the release watch and "how a bad PR is caught" as SVG, light and dark. |
| `tests/` | Tests for the hooks, the launcher and the tools; no network. |
| `site/` | The static project site (product page, process map, Pro page): plain HTML, CSS and JS, no build, no external requests. Published from the `/docs` folder with GitHub Pages. |

## In numbers

Counted on 30 November 2026 on the product's own repository, read-only, by the tools in this
kit (method and gaps in `docs/CASE_TENDERSRB.md`, whose table was taken on 26 November):

```bash
gh pr list --state all --limit 5000 --json number,state,createdAt,mergedAt,closedAt,headRefName > prs.json
python3 bin/pr_stats.py prs.json --prefix claude/
```

| What | Published | Measured by `pr_stats.py` on 30 November 2026 |
|---|---|---|
| Worker PRs merged | 1,000+ | 1,064 (8 May to 29 November, 206 days) |
| Closed without merge | 30+ | 33 |
| Open to merge, median | about 1 hour | 1.4 h |
| Open to merge, 90th percentile | about 1 day | 26.4 h |
| Merged within 24 hours of opening | 80+ % | 88.9 % |

Review quality, counted by `bin/review_metrics.py` the same day:

```bash
python3 bin/review_metrics.py --repo OWNER/NAME --days 30 --repo-dir . --base-ref origin/main
```

For the last 30 days it listed 406 pull requests merged, 0 reverts, 52 PRs followed by a fix PR
within 7 days (12.8 %), 25 closed without merge and 0.17 fix rounds per PR. Read the 12.8 %
as a rough indicator, not a defect rate: a hotfix is detected by text (`docs/CATCHERS.md`,
limits), so a missed fix lowers it and an unrelated follow-up that touches the same line raises it. The tool prints the
list, so each case can be checked by hand; this one was not.

What could not be measured (review blocker share, rollback rate) is listed in the case file,
instead of guessed.

## What breaks without it

Each line is an incident from `docs/INCIDENTS.md`, with the check that now catches it:

| Without | What happened |
|---|---|
| a watcher that says "alive" | a disabled timer looked like a quiet week (#26) |
| collection run on the public snapshot | a test that did not import passed the scan (#27) |
| a stop on a plan limit | the next run went to pay-per-use (#28) |
| a metric that records its selection | a changed filter looked like a one-third drop (#30) |
| a probe that can say "unreadable" | a planned long operation was rolled back as an outage (#31) |
| a gate stamped per HEAD | "GATE PASS" with an unformatted file in the PR (#7) |
| the merged batch gated, not each PR | two green branches, one red `main` (#16) |

## Core and Pro

| | Core (this repository, MIT) | Pro |
|---|---|---|
| Hooks, launcher, prompts, six skills | yes | yes |
| The four watchers, release watch, loop watchdog, PR statistics | yes | yes |
| Docs, incidents, the case with its method | yes | yes |
| Merge train scripts, cold-start stand, test-weakening guard | described in `docs/MERGE_TRAIN.md`, not shipped | yes |
| Updates and written support | issues on the repository | by plan |
| Install and adaptation on your repositories | you do it | by plan |

What Pro is and how to ask: `site/pro.html` (no prices here).

## What went wrong

The rules here are scars: 31 incidents, each with symptom, cause, rule and the check that now
catches it, in `docs/INCIDENTS.md`. Three that explain the design:

- A report said "GATE PASS" and an unformatted file was in the PR. The gate had run before the
  last commit. Now the stop hook stamps PASS per HEAD.
- A test run piped into `tail` before a commit took its exit code from `tail`: a commit on red
  tests. Test runs are never piped before a commit.
- Two green branches, one red `main`. Neither branch could see the conflict. The merge train
  gates the merged batch.

## Limitations

- **Not the product.** The service this was extracted from, its production scripts and its
  rollout procedure are not here.
- **The quick check is not shipped.** The stop hook runs `AGENT_OPS_GATE_CMD` (default: the
  full gate); point it at your own fast check if you have one.
- **The merge train is described, not shipped.** Its scripts are tied to one host; the design,
  the decisions and the incidents behind them are in `docs/MERGE_TRAIN.md`.
- **No supervisor.** There is no scheduler, no run database, no automatic relaunch. A
  supervisor that launches paid runs by itself would break the rule that spend needs a human
  word, so launching stays a command someone types.
- **The guard is a regex, not a sandbox.** It catches honest mistakes. It does not stop a worker
  that deliberately builds a command around it. Run workers under a low-privilege account with
  a token that cannot merge.
- **Runs with permission prompts disabled.** The launcher starts workers with
  `--dangerously-skip-permissions`, because a headless run cannot answer a prompt. The hooks
  and the account's limits are then the only barrier.
- **Claude Code 2.1 or newer** is assumed for the hook interface (`PreToolUse` exit code 2,
  `Stop` with `decision: block`). Verified on 2.1.327 only: `COMPATIBILITY.md`.
- **Defaults come from one setup.** Branch prefix, gate command and model name are
  configurable; the rest assumes a git host with the `gh` CLI, and a gate that is a single
  command.

## Quick start (about 15 minutes)

Step by step on a clean machine, with expected output: `docs/QUICKSTART.md`. In short:

1. Copy this directory, for example to `~/agent-ops`; merge `hooks/settings.example.json` into
   the worker account's `~/.claude/settings.json`, fixing the paths.
2. Set `AGENT_OPS_BRANCH_PREFIX` (default `worker/`), `AGENT_OPS_GATE_CMD` (default
   `bash scripts/gate.sh`; point it at a quick check if a merge train runs the full gate),
   `AGENT_OPS_PROTECTED` (default `main,master`).
3. Write a brief from `prompts/TASK_TEMPLATE.md`; keep `prompts/BRIEF_PREAMBLE.md` in your repo.
4. `DRY=1 bin/run_worker.sh my-task cheap path/to/brief.md` validates without side effects;
   drop `DRY` to launch. A model other than the cheap default needs `ALLOW_EXPENSIVE=1`, set
   only after the owner agreed to the spend.
5. Copy `skills/*` into the coordinator's `.claude/skills/`.

Tests: `python3 -m pytest -q tests`.

## Reading order

`docs/COORDINATOR_LOOP.md` for the story, `docs/ARCHITECTURE.md` for the map and the
invariants, `docs/VERIFYING_AI_PRS.md` if you review AI-written code, `docs/MERGE_TRAIN.md`
when more than one worker opens PRs, `docs/SHARED_MACHINE.md` if they share a host, and
`docs/MEMORY_LAYERS.md` and `docs/COORDINATOR_SESSION.md` if your agents keep notes between
sessions.

## Project files

`CHANGELOG.md`, `COMPATIBILITY.md` (what was verified, and on which version), `SECURITY.md`,
`CONTRIBUTING.md`. Planned tags: `v1.0.0`, then `v1.1.0` (`CHANGELOG.md`).

## Pro edition

Pro edition and implementation help: link to follow.

## License

MIT. See `LICENSE`. Source: <https://github.com/TnSrb1/agent-ops>.
