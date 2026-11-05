#!/usr/bin/env bash
# Launch of check T1 on the 3090 (docs/prereg/CHECK_T1_THREADS.md). Run on the 3090 as the project user.
#
#   scripts/t1_launch.sh preflight EXPECT_COMMIT        read-only checks, starts nothing
#   T1_AW3_PIN_TS=<timestamp> scripts/t1_launch.sh start EXPECT_COMMIT
#                                                       preflight, then the run for k = 3 and k = 1, detached
#
# `start` refuses unless T1_AW3_PIN_TS holds the timestamp that `scripts/t1_preflight.py --mode coord` printed
# on the machine with EXECUTOR_COORDINATION.md (the entry that says AW3 is pinned to node 1).
# Nothing is written to /tmp: TMPDIR comes from config/env.sh. Logs and records go to $ICDE/results/t1/.
# Stop: kill -- -$(cat $ICDE/results/t1/t1.pgid)
set -u
mode="${1:-}"
expect="${2:-}"
[ -n "$mode" ] && [ -n "$expect" ] || { echo "usage: $0 preflight|start EXPECT_COMMIT" >&2; exit 2; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/.." && pwd)"
# shellcheck source=/dev/null
# Package copy: the timing host sourced its own environment file; config/env.sh holds the same settings and limits.
(cd "$repo" && [ -f config/env.sh ]) || exit 2
cd "$repo" && . config/env.sh || exit 2
export CORES="3-8,10-19"
out="$ICDE/results/t1"
cd "$repo" || exit 2

# Extra preflight arguments: `start` passes --no-load-gate. The foreign-load limits (4 cores on node 0, 20 MB/s) are
# then enforced per block by the pre-check in t1_timing.py, with the same registered thresholds.
preflight() {
  nice -n 10 ionice -c 3 python "$here/t1_preflight.py" --mode host --root "$ICDE" --expect-commit "$expect" --cores "$CORES" \
    --registered-jsonl "$repo/results/v1/timing_registered.jsonl" "$@"
}

case "$mode" in
  preflight)
    preflight
    exit $?
    ;;
  start)
    [ -n "${T1_AW3_PIN_TS:-}" ] || { echo "refusing: T1_AW3_PIN_TS is not set (run t1_preflight.py --mode coord first)" >&2; exit 3; }
    mkdir -p "$out" || exit 2
    [ ! -e "$out/t1.pgid" ] || { echo "refusing: $out/t1.pgid exists (a run was started); check it first" >&2; exit 3; }
    preflight --no-load-gate > "$out/preflight_before_start.log" 2>&1 || { cat "$out/preflight_before_start.log"; echo "refusing: preflight failed" >&2; exit 3; }
    setsid bash "$here/t1_launch.sh" _run "$expect" </dev/null >> "$out/launch.log" 2>&1 &
    sleep 2
    echo "started; pgid file $out/t1.pgid; log $out/launch.log"
    ;;
  _run)
    echo $$ > "$out/t1.pid"
    ps -o pgid= -p $$ | tr -d ' ' > "$out/t1.pgid"
    echo "=== T1 start $(date -Is) commit $(git -C "$repo" rev-parse HEAD) aw3_pin=${T1_AW3_PIN_TS:-unset}"
    prereg="$(python -c "import json;print(json.load(open('$repo/docs/prereg/A0.json'))['prereg_commit'])")"
    for k in 3 1; do
      echo "=== k=$k start $(date -Is)"
      PREREG_MERGED="$prereg" python -m harness.hostguard --root "$ICDE" --fs /data --min-free-gb 200 --max-dir-gb 400 \
        --max-rss-gb 48 --min-avail-gb 16 --cores "$CORES" -- \
        python "$here/t1_timing.py" --threads "$k" --data-root "$ICDE/work" --params "$ICDE/params_a0.json" \
        --cores "$CORES" --out "$out/timing_t1_k$k.jsonl" >> "$out/t1_k$k.log" 2>&1
      rc=$?
      echo "=== k=$k end $(date -Is) rc=$rc"
      if [ "$rc" -ne 0 ]; then
        echo "=== stopped after k=$k with rc=$rc (75: pre-check failed for 2 h, see $out/T1_PRECHECK_STOPPED.json)"
        exit "$rc"
      fi
    done
    echo "=== T1 end $(date -Is)"
    ;;
  *)
    echo "unknown mode $mode" >&2
    exit 2
    ;;
esac
