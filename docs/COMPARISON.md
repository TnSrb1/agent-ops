# How this differs from general agent frameworks

This is a comparison of mechanism, not of quality. General agent frameworks and orchestration
libraries solve a real problem: they let you build an agent, give it tools, chain steps and
route between several agents. agent-ops does not compete with that. It starts where a
coding agent already works and a person has to decide whether to trust what it produced.

## What each one is about

| | A general agent framework | agent-ops |
|---|---|---|
| Main question | How does the agent plan, call tools and pass work to other agents? | Under what conditions may the agent's result reach `main` and production? |
| Unit of work | A run or a graph of steps | One task, from the owner's word to the watch after the roll-out |
| Where the rules live | In the code and configuration of the agent you build | In hooks, a launcher and CI-style checks that run outside the model |
| Where the checks sit | Where you add them in the agent's code or graph | On merge, release and launch |
| Memory | Often a store the agent reads and writes | Notes become rules only on proof (`MEMORY_LAYERS.md`) |

## Rules that run outside the model

A prompt that says "never merge" is a request. `hooks/guard_bash.py` returns exit code 2 on a
merge command, a non-draft PR or a push to a protected branch, and the tool call does not
happen. `hooks/stop_gate.py` does not let a run end until the tree is clean, the check passed on
this exact HEAD, HEAD is pushed and a draft PR exists.

These checks do not depend on the agent remembering them. They have limits: the stop hook
lets a run go after `AGENT_OPS_MAX_BLOCKS` blocks and logs the skip, and the guard is a regex,
not a sandbox (README, "Limitations"). Run the worker under an account whose token cannot
merge.

## Evidence instead of a report

An agent's report is treated as a hypothesis. The coordinator re-runs the evidence, requires
that a new test fails without the fix, and reads the diff with three reviewers who each answer
one question (`ACCEPTANCE.md`). The three reviewers can be models too, so a reviewer's blocker is also a
hypothesis until a command confirms it.

## One task has a state, and the state has an owner

Orchestration graphs describe how the agents call each other. This kit describes what state a
task is in and who moves it: queued, launched, draft PR, reviewed, approved on a commit, stale,
merged, rolled out, watched (`TASK_LIFECYCLE.md`). An approval is pinned to a commit and becomes
stale when the worker pushes again. That is a rule about how long a review stays valid.

## Merge and release are part of the system

The scope here continues after the PR is opened: the merged batch is gated as one tree
(`MERGE_TRAIN.md`, described, not shipped), the roll-out has a watch window with a rollback on a sustained failure
(`RELEASE_WATCH.md`), and the watchers read open PRs for conflicts, stale approvals and
forgotten drafts (`CATCHERS.md`).

## Spend is a human act

The launcher refuses an expensive model without a flag, runs without an API key in the
environment and reports a plan-limit message at launch as a failure (`COST_AND_SPEND.md`). Starting a run is
a command a person types.

## What agent-ops does not do

- It does not build agents, route between models or provide tools. Use a framework for that.
- It does not supervise: the queue starts only runs a person approved, never relaunches one, and
  keeps no run database beyond one tab-separated file.
- It is not a sandbox. Hooks catch mistakes, not an adversary.
- It assumes Claude Code 2.1 or newer, a git host with the `gh` CLI and a gate that is one
  command (`COMPATIBILITY.md`).

## Using both

Nothing here prevents running agents built with a framework inside the same discipline:
whatever produces a branch and a draft PR can be put behind the same hooks, the same review and
the same train. The kit asks only that the result arrive as a PR with its evidence.
