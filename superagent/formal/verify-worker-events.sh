#!/usr/bin/env bash
# The controls must violate the specific invariant, not merely fail TLC.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
jar="${TLA2TOOLS:?set TLA2TOOLS to tla2tools.jar}"
jar="$(realpath "$jar")"
java="${JAVA:-java}"
work="$(mktemp -d "${TMPDIR:-/tmp}/worker-event-lifecycle.XXXXXX")"
evidence="${FORMAL_EVENT_EVIDENCE:-$work/evidence}"
mkdir -p "$evidence"
evidence="$(realpath "$evidence")"
cp "$root/composition/WorkerEventLifecycle."{tla,cfg} "$work/"
cd "$work"

"$java" -cp "$jar" tla2sany.SANY WorkerEventLifecycle.tla >"$evidence/sany.log" 2>&1
printf 'fault\tverdict\texpected\n' | tee "$evidence/summary.tsv"

run() {
  local fault="$1" wanted="$2" rc=0
  local log="$evidence/$fault.tlc.log"
  sed "s/CONSTANT Fault = \"none\"/CONSTANT Fault = \"$fault\"/" WorkerEventLifecycle.cfg > "$fault.cfg"
  timeout 180 "$java" -cp "$jar" tlc2.TLC -config "$fault.cfg" -workers "${TLC_WORKERS:-4}" \
    -metadir "$work/states-$fault" WorkerEventLifecycle.tla >"$log" 2>&1 || rc=$?
  if [ "$fault" = none ]; then
    [ "$rc" -eq 0 ] && grep -q 'Model checking completed. No error has been found.' "$log" || { cat "$log"; return 1; }
    printf '%s\tpassed\t%s\n' "$fault" "$wanted" | tee -a "$evidence/summary.tsv"
    grep -E 'states found|complete state graph search' "$log" | tail -2
  elif [ "$wanted" = 'VisibleHistoryGap' ]; then
    [ "$rc" -ne 0 ] && grep -Fq 'Error: Temporal properties were violated.' "$log" || { cat "$log"; return 1; }
    printf '%s\tcounterexample\t%s\n' "$fault" "$wanted" | tee -a "$evidence/summary.tsv"
  else
    [ "$rc" -ne 0 ] && grep -Fq "Error: Invariant $wanted is violated." "$log" || { cat "$log"; return 1; }
    printf '%s\tcounterexample\t%s\n' "$fault" "$wanted" | tee -a "$evidence/summary.tsv"
  fi
}

run none 'no errors'
run ack-before-durable AckAfterDurable
run wrong-ack MatchedAckOnly
run skip-checkpoint CheckpointAfterDurable
run silent-gap VisibleHistoryGap
run duplicate-intake ExactlyOneInboxRow
run stale-consumer FencedSettlement
run retry-unknown UnknownDoesNotRedispatch
run unknown-means-processed NeedsExactReceipt
run status-means-accepted AcceptedAfterCurrentProof
run reuse-stale-proof AcceptedAfterCurrentProof
echo "Worker events gate passed: $evidence"

