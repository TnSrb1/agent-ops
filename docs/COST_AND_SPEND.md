# How the money does not get spent

An agent that works by itself spends money by itself. These are the places where this kit
puts a human word, or a refusal, between a run and the bill. Each section says whether it is a
shipped mechanism, a described one or advice.

## 1. The flat plan, not the metered API

The launcher starts every run with `env -u ANTHROPIC_API_KEY` (`bin/run_worker.sh`), so the run
uses the account's login, not an API key. This does not cover extra usage: if the account
allows paid usage beyond the plan, a run can continue on it without an error. Check that
setting in the account; the kit cannot see it. The rule for the coordinator is the same as for
the worker: never put the key in the environment.

## 2. A plan-limit message is reported at launch

The launcher reads the log once, after `LIVENESS_WAIT` seconds, and reports FAIL if it contains
"hit your". It does not watch the run after that and does not kill the process. If the launch
came from the queue, the same text in the launcher's output pauses the queue until a person
runs `bin/run_queue.py resume`. With paid extra usage switched on, the message may appear only
after that money is used up, so the absence of a message is not proof that the plan still has
room.

## 3. The expensive model needs a flag

`bin/run_worker.sh` accepts the cheap default model (`AGENT_OPS_CHEAP_MODEL`) or the alias
`cheap`. Any other model exits with `FAIL ... set ALLOW_EXPENSIVE=1 once the owner has agreed
to the spend`. The flag is set by the person who agreed, for that launch; it is not a default
anywhere in the kit. The test is in `tests/test_launcher.py`.

## 4. The queue entry carries the word

`bin/run_queue.py add` requires `--approved "<who agreed, where>"`; without it the entry is
refused. The word is stored in the row (`approved`), so a launch can always be traced to a
decision. The queue accepts only the `cheap` model unless the owner lists others in
`AGENT_OPS_MODELS`. A slug that is already queued is refused, and a row whose start was not
confirmed is never retried, because a retry would pay for the same run twice. A usage limit,
or a start the queue cannot confirm, pauses it until a person runs `resume`
(`bin/run_queue.py pause` does the same by hand). The tests are in `tests/test_queue.py` and
`tests/test_queue_launcher.py`.

## 5. No scheduler that launches paid runs by itself

The kit has no supervisor that decides to spend: a run starts because a person typed a command,
either the launcher or `run_queue.py add` (README, "Limitations"). A supervisor that launched
paid runs on its own would break the rule that spend needs a human word. `bin/dispatcher.sh`
only orders runs that a person already approved, and it starts them at most
`AGENT_OPS_MAX_SLOTS` at a time (default 2).

## 6. A bounded loop inside one run

`hooks/stop_gate.py` can block the end of a run, and each block sends the model back to work. So the
number of blocks per session is capped (`AGENT_OPS_MAX_BLOCKS`, default 3), and the gate has a
timeout (`AGENT_OPS_GATE_TIMEOUT`). After the cap the stop is allowed and the skip is logged:
a stuck run is sent back at most three times, not forever. The preamble adds two more limits:
two fixes in a row that fail the same test mean no third guess, only the shared premise
and one command that checks it; and once the draft PR exists the run ends, with no polling and
no "check again in N minutes".

## 7. Keep the context short

Every model call reads the whole session again, so a run with a large context uses more of the
plan than the same work in a small one. Put a rule in your own preamble: do not
read long files whole, send command output to a file and read only the verdict, do not re-read
what has not changed. This applies to the coordinator
too. The shipped preamble does not carry this rule yet; it is a local addition.

## 8. Load is not spend

Two different things get called "cost", and the kit keeps them apart:

| | Load | Spend |
|---|---|---|
| What it is | CPU, memory, disk of the machine | What the account is billed |
| How it shows | A slow machine, killed gates | "Limit reached", a bill |
| What limits it | Slot limit (`bin/run_queue.py`); FIFO gate lock and a janitor for orphans (described, not shipped; `SHARED_MACHINE.md`) | Sections 1 to 7 above |
| Does a fix for one help the other? | No: a lock that serialises gates does not make a run cheaper | No: a cheaper model does not make the machine lighter |

A third number is often mistaken for spend: token usage priced at API rates. On a flat plan it
shows how much of the plan's window a run used, not what was billed. Call it load, and take the
bill from the account's own page.

Mixing them leads to wrong fixes. A machine that is slow needs a lock or fewer slots; a bill
that is high needs a cheaper model, a shorter context or fewer runs. In the source product, the quick check a worker
runs takes no gate lock, so it does not wait for the heavy gate, and it also does not spend
anything beyond the run's own turns.

## 9. What to measure

Count what you can read from the system, not an estimate. `bin/pr_stats.py` and
`bin/review_metrics.py` count PRs closed unmerged and fix rounds. Runs started and runs that
ended without a PR are not counted by the kit: compare the launcher's logs with the PR list. A run that produced no PR is the direct
measure of wasted spend. Do not publish a cost per PR unless it comes from the plan's own usage report.
