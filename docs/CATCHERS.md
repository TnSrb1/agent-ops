# Catchers: four tools that find a bad change after the worker is done

The hooks and the launcher guard the worker while it runs. These four tools look at what the
worker left behind, and at what the review let through. All of them are standard library plus
`gh` and `git`, none calls a model, and none costs anything to run. Each is a single file in
`bin/` with a test in `tests/test_catchers.py`.

Where they sit in the path of a change: `assets/catch.svg`.

| Tool | Question it answers | Runs |
|---|---|---|
| `bin/pr_watch.py` | Which open PR is stuck: conflict, stale approval, forgotten draft? | cron, every 15 minutes |
| `bin/rule_checklist.py` | Which of our own rules does this diff touch? | in review, per PR |
| `bin/feature_map.py` | Which function did the change take away from a screen? | a gate step, per batch |
| `bin/review_metrics.py` | How many merged PRs did the review fail to hold? | cron, monthly |

## 1. `bin/pr_watch.py`: the watcher of open PRs

**Catches.** Three signals per open PR: `conflict` (the host says CONFLICTING; UNKNOWN is not a
signal, the host computes it lazily), `stale_approval` (the approved commit is no longer the
head, and the merge train's own admission rule does not cover the difference) and `idle` (a
draft on a worker branch with no update for N hours).

**Incident behind it.** A PR that dropped out of a batch kept its approval and was picked up
again every two minutes: 178 starts and an alert storm (`INCIDENTS.md` 25). Before that,
stale approvals were found by the coordinator by hand, after the train had skipped the PR
silently. The heartbeat exists because of the incident "a watchdog without an 'I am alive'
message is silent": see `INCIDENTS.md` 26.

**Connect.**

```bash
python3 bin/pr_watch.py --repo OWNER/NAME --branch-prefix worker/ --dry-run   # prints, writes nothing
# cron, every 15 minutes; flock keeps two runs from overlapping:
*/15 * * * * cd /path/to/clone && flock -n /tmp/pr_watch.lock python3 bin/pr_watch.py \
    --repo OWNER/NAME --branch-prefix worker/ --approvals /path/to/train/state \
    --trusted-author "Your Coordinator Name" --state /path/to/pr_watch.json \
    --notify-cmd /path/to/notify.sh --heartbeat-hours 24
```

Parameters that replace what was hard-coded: `--repo`, `--branch-prefix`, `--approvals` (the
directory of `approve_<N>` / `stale_<N>` / `block_<N>` files; leave it out and the stale-approval
signal is off), `--trusted-author` (whose commits after an approval do not make it stale; repeat
it), `--notify-cmd` (any command that takes the text as its last argument: a chat webhook
script, `./notify.sh`; without it the text is printed).

**Debounce.** The key is (PR, signal, head sha), not the file content. A message goes out only
for a key the state file has not seen; a signal that went away leaves the state. A message
that could not be sent is not recorded, so the next run repeats it.

**Limits.** It sees open PRs only (`--limit 500`). The approvals format is the merge train's
own (`docs/MERGE_TRAIN.md`); without a train, use only `conflict` and `idle`.

## 2. `bin/rule_checklist.py`: your rules, selected by the diff

**Catches.** A rule that exists in a document nobody reads while reviewing. The registry
(`docs/rule_checklist.example.json`) turns each rule into an entry: the quote, the incident it
came from, what to check, and a trigger (a regex on the changed file names and/or on the added
lines). The tool prints only the entries the diff touches. An entry with `"trigger": null` is
a process rule that no diff can detect; it is counted and left to the reviewer.

**Incident behind it.** Rules existed, and were broken again by the next change: a table
without the enforcement flag, an unpinned dependency, an inline handler under a policy that
disables it. The review agent had the rule file in its context and still missed it, because 60
rules in a long file are not 60 questions. Three of nine review blockers in `INCIDENTS.md` 18
were of this kind: known, written down, not asked.

**Connect.**

```bash
python3 bin/rule_checklist.py --registry docs/rule_checklist.json --base origin/main   # in review
python3 bin/rule_checklist.py --registry docs/rule_checklist.json --verify \
    --rules-dir rules --marker '!!'                                                    # in the gate
```

Write your registry in the shape of `docs/rule_checklist.example.json` (JSON, so the tool
stays standard-library only). Give the printed list to each of the three reviewers
(`docs/ACCEPTANCE.md`) as questions. `--verify` is the guard of the registry: schema, regexes
that compile, every quote still present in its source file, and, with `--marker`, every marked
rule line in `--rules-dir` has an entry. Without it the registry rots into a list of rules
that were edited away.

**Limits.** It informs and never blocks: exit 0 even on a hit. A trigger is a regex, so it
finds the sign of a risk, not the risk. Expect false positives; a rule that fires on every PR
should lose its trigger or be narrowed.

## 3. `bin/feature_map.py`: what disappeared from the screens

**Catches.** A change that "cleaned up" a button, a tab, a filter or a form while its tests
stayed green. It extracts links with text, buttons, forms, `<details>` blocks, element ids and
`data-*` names from rendered HTML, for the base and for the head, and prints what was lost and
what was added.

**Incident behind it.** A rule "never remove a function without the owner's word" was in the
instructions and was broken by a refactor whose brief was followed to the letter
(`INCIDENTS.md` 17: a search stopped opening a card, and nothing failed). The reviewer had only
the diff of templates; the loss was visible only on the rendered screen.

**Connect as a gate step in observe mode.**

```bash
# a render command of yours: writes one .html per screen into $FEATURE_MAP_OUT
python3 bin/feature_map.py check --base-ref origin/main --render-cmd "python3 tools/render_screens.py"
```

**The dependency on the render, stated plainly.** The tool does not start your application.
`--render-cmd` does, and everything the map says is only as good as that command: the same
fixture data on both sides, frozen time, no random ids in the markup. It is run twice, in a
copy of the base ref and in the current tree. A screen the command did not render is not
covered. So `check` always prints a coverage line, `covered N of M screens; not covered: ...`,
and "nothing lost" means nothing lost among the covered screens, never "nothing lost". If the
render command fails or the base ref is missing, the step prints `NOT EXECUTED: <reason>`: that
is not the same as a clean result, and in `enforce` mode it exits 3.

Run it in `observe` (the default: losses are printed, exit 0) for a few weeks before you choose
`enforce` (a loss is exit 1). The observe period shows how noisy your render is; a map that
differs between two runs on the same tree is not ready to block anything.

**Limits.** Static HTML only: what a script adds after load is not seen. Counts and ids are
normalised to N, so a function that only changes its number is not a loss.

## 4. `bin/review_metrics.py`: scoring the review by what happened later

**Catches.** Not a bad change, but a bad review. For a window of N days it counts merged PRs
that were reverted (a later commit reverts them), hotfixed (within 7 days a fix PR removes a
line the PR itself added, same file and same text), closed without merge, and how many
fix rounds (`fix1:`, `fix2:` in commit subjects) each PR needed.

**Incident behind it.** Review verdicts were comments, not data: a search of about 1,000 PRs
found the verdict line in 2 (`CASE_TENDERSRB.md`). Without a number the question "did the
three-reviewer pass pay for itself?" had no answer. Reverts and hotfixes are recorded by the
host whatever anyone wrote in a comment, so they can be counted afterwards.

**Connect.**

```bash
python3 bin/review_metrics.py --repo OWNER/NAME --days 30 --repo-dir . --base-ref origin/main
# monthly cron, summary to your chat or mail:
python3 bin/review_metrics.py --repo OWNER/NAME --days 30 --notify-cmd /path/to/notify.sh
```

It makes one `gh pr view` call per merged or closed PR in the window, so a 30-day window of a
busy repository takes minutes.

**Limits.** A hotfix is detected by text, so a fix that rewrites the line differently is
missed, and an unrelated fix that happens to delete the same line is counted: read the numbers
as a floor and a trend, not as a verdict on a PR. **Compare windows only on the same selection
of PRs.** A changed selection breaks the week-over-week comparison (`INCIDENTS.md` 30). In a
merge train a PR's commit list carries the earlier branches; rounds are counted on a PR's own
commits only, and a foreign commit from before the window is still counted (a known gap).

## Next version

An architecture ratchet (`arch_guard`: a dependency may only point one way, the recorded debt
may only shrink), a gate that reads its checks from `main` instead of from the branch under
test, and an end-to-end verification step are not in 1.1; see `CHANGELOG.md`.
