#!/usr/bin/env bash
# Dispatcher of the run queue: one instance (flock -n), a loop every ${DISPATCH_INTERVAL:-30} s.
# All logic is in `run_queue.py tick`; this file is only the lock and the loop.
# DISPATCH_ONCE=1 runs a single pass (tests). Run it as the human owner of the spend.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export AGENT_OPS_QUEUE_DIR="${AGENT_OPS_QUEUE_DIR:-$HOME/.agent-ops/queue}"
# without flock the line below would read as "already running" and exit 0: nothing ever starts
command -v flock > /dev/null || { echo "FAIL: flock not found; the dispatcher needs it (util-linux, Linux)" >&2; exit 1; }
# the queue is private to its owner; the umask is restored so that worktrees are not affected
old_umask=$(umask)
umask 077
mkdir -p "$AGENT_OPS_QUEUE_DIR"
chmod 700 "$AGENT_OPS_QUEUE_DIR"
exec 8>"$AGENT_OPS_QUEUE_DIR/.dispatcher.lock"
: >> "$AGENT_OPS_QUEUE_DIR/dispatcher.log"
chmod 600 "$AGENT_OPS_QUEUE_DIR/.dispatcher.lock" "$AGENT_OPS_QUEUE_DIR/dispatcher.log"
umask "$old_umask"
flock -n 8 || { echo "dispatcher already running ($AGENT_OPS_QUEUE_DIR/.dispatcher.lock), exiting"; exit 0; }
while :; do
    python3 "$here/run_queue.py" tick || echo "$(date -u +%FT%TZ) tick rc=$?" >> "$AGENT_OPS_QUEUE_DIR/dispatcher.log"
    # slot watch: only a log line (STALE_KILL=1 enables the kill, off by default)
    python3 "$here/run_queue.py" stale --log > /dev/null || true
    [ "${DISPATCH_ONCE:-0}" = 1 ] && break
    sleep "${DISPATCH_INTERVAL:-30}"
done
