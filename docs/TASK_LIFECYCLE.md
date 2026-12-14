# The life of one task: from the owner's word to the watch

One task passes the same states every time. This page names them, says who moves the task
from one state to the next, and points at the code or the document that enforces each step.
Steps are shipped unless marked *described, not shipped*; a described step is in the product the
kit came from and is explained in a document here.

```
owner's word -> brief -> queued -> launched -> draft PR -> review -> approved (sha)
                         |          |                      |            |
                      skipped    failed                fix round        |
                                                                        |
                     watch <- rolled out <- merged <- merge train <-----+

approved -> stale (the worker pushed again) -> review
```

## 1. The owner's word

Nothing starts without a person saying so. The word is the only thing that can start paid work,
so the later steps carry it along: the queue (`bin/run_queue.py`) refuses an entry without it, and the launcher
refuses a model other than the cheap one without `ALLOW_EXPENSIVE=1`
(`bin/run_worker.sh`; the money side is in `COST_AND_SPEND.md`).

## 2. Brief

The coordinator first decides whether the task is real (`skills/check-value`): the claimed
defect has to exist in the data, be visible to the client and be ours. A task that fails the
verdict is dropped with its numbers written down, so it does not return next session. A task
that passes becomes a brief from `prompts/TASK_TEMPLATE.md`, which must point at
`prompts/BRIEF_PREAMBLE.md`. The launcher checks both: the brief is more than 200 bytes and
contains the preamble mark (`bin/run_worker.sh`, `DRY=1` runs only these checks).

## 3. Queue: queued, then launched, skipped or failed

`bin/run_queue.py` keeps the queue and `bin/dispatcher.sh` starts the next brief when a slot
is free (see "The queue is not a supervisor" in the README). One row is
`priority, seq, slug, model, brief, after, approved, status, reason`, and the status moves
`queued -> launched | skipped | failed`:

| Status | Meaning |
|---|---|
| `queued` | Accepted with the owner's word; waits for a free slot and for its `after` condition. |
| `launched` | The launcher returned success, or it did not but the worker process is alive. A row whose start was not confirmed is never retried: a retry would pay twice. |
| `skipped` | Dropped by hand, the slug already runs, or the branch's PR was already merged. |
| `failed` | No brief, a brief too short, or the launcher exited non-zero and no worker process was found. |

Order is by priority, then by arrival. An unmet `after` condition (a PR merged, a file in the
main branch, another slug done) does not block the rows behind it. A usage-limit message, a
launcher that finds no worker process or a launcher that times out pauses the whole queue
(`COST_AND_SPEND.md`).

## 4. Worker run

`bin/run_worker.sh` makes a worktree and the branch `<prefix><slug>`, commits the brief into it,
pushes, and starts `claude -p` detached with `ANTHROPIC_API_KEY` unset. After `LIVENESS_WAIT`
seconds it checks that a process with this worktree as its working directory is alive, that its
log is not empty and that the log does not say the plan limit was reached. A run without a
start line did not start.

Inside the run, `hooks/guard_bash.py` blocks what a worker may never do (merge, "ready",
a non-draft PR, a push to a protected branch, a force-push, a skipped hook). The first action
of the preamble is a marker commit and a push, and every step is pushed, so an aborted run
loses nothing already pushed.

## 5. Draft PR

`hooks/stop_gate.py` does not let the run end until the tree is clean, the check passed on the
current HEAD, HEAD is pushed and a draft PR exists. The pass is stamped per HEAD, so a commit
after the check invalidates it. At most `AGENT_OPS_MAX_BLOCKS` blocks are issued per session:
a run that cannot comply is released and the skip is logged, instead of paying for a loop.

## 6. Review

The coordinator re-runs the evidence itself and reads the diff with three independent
read-only reviewers: does it do what the brief says, does anything that worked still work,
does it follow the standards (`ACCEPTANCE.md`, `skills/accept-worker-pr`). A reviewer's
blocker is a hypothesis until a command of your own confirms it. A defect found here goes back
to the worker on the PR's own branch: a fix round, then review again.
`bin/review_metrics.py` later scores the review by what happened afterwards (reverts, hotfixes,
closed PRs, fix rounds).

## 7. Approved on a commit

Approval is pinned to one commit, the reviewed sha, and recorded by writing the sha next to
the verdict line (`ACCEPTANCE.md`). It is a statement about that tree, not about the branch.

## 8. Stale

*Described, not shipped:* the merge dispatcher makes the move to stale. Only `bin/pr_watch.py` is shipped.

After approval only the coordinator's commits and merge commits may sit on top of the approved
sha. Any other commit from the worker, or a rewritten branch where the approved sha is no
longer an ancestor, turns the approval into `stale` and the PR waits for a new review
(`MERGE_TRAIN.md`, "Dispatcher details"). `bin/pr_watch.py` reports the same condition from
outside: an approval older than the last commit, a merge conflict, a forgotten draft. It is
read-only (`CATCHERS.md`).

## 9. Merge train

Approved PRs are merged in batches. One gate runs on the merged batch; a failure is traced to
the files of one PR, that PR drops out and the rest are gated again, so `main` equals the tree
that was tested (`MERGE_TRAIN.md`). *Described, not shipped.* On a shared machine the heavy gate
takes a FIFO lock (`SHARED_MACHINE.md`).

## 10. Merged, rolled out, watched

*Described, not shipped:* the roll-out is your own script. After the merge, the watch does not
end at the first healthy answer: `bin/watch_release.py` counts failures for a window of N minutes and rolls back on a
sustained one, and `bin/wilson.py` alerts on the lower bound of a failure rate rather than the
raw share (`RELEASE_WATCH.md`). A probe that cannot answer is "unreadable" and is skipped, not
counted as a failure (incident #31).

## Handover between sessions

A session that ends mid-task leaves pointers and verified facts, not a story. An observation
becomes a rule only on proof (`MEMORY_LAYERS.md`); hooks that guard the coordinator itself are
in `COORDINATOR_SESSION.md`. The state of a task is always recoverable from three places: the
queue row (if you use the queue), the branch with its brief and report, and the PR.

## Where a task can leave the road

| Where | How | What stops the waste |
|---|---|---|
| Brief | The defect is not real | The value verdict, written down with numbers |
| Launch | Brief empty, preamble missing, wrong model | `bin/run_worker.sh` refuses |
| Run | Plan limit reached | The launcher reports the message at launch; the queue pauses on it |
| Run | The worker tries to merge or push to main | `hooks/guard_bash.py` |
| PR | "GATE PASS" before the last commit | The stamp is per HEAD |
| Review | A green test that asserts nothing | Mutation check, `skills/verify-traps` |
| Approval | The worker pushed after review | The approval turns stale |
| Batch | Two green branches, one red `main` | The merged batch is gated |
| Release | Failure starts after the smoke test | The watch window and rollback |
