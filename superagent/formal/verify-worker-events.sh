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

printf 'fault\tverdict\texpected\n' | tee "$evidence/summary.tsv"

run() {
  local fault="$1" wanted="$2" rc=0
  local log="$evidence/$fault.tlc.log" row="$work/$fault.row"
  mkdir "$work/tmp-$fault"  # SANY unpacks the standard modules there; two at once would overwrite each other's
  sed "s/CONSTANT Fault = \"none\"/CONSTANT Fault = \"$fault\"/" WorkerEventLifecycle.cfg > "$fault.cfg"
  # Most controls end within a second, where a light start counts more than a fast run.
  local start="-XX:+UseSerialGC -XX:TieredStopAtLevel=1" workers=1
  [ "$fault" != none ] || { start="-XX:+UseParallelGC"; workers=4; }
  timeout 180 "$java" $start -Djava.io.tmpdir="$work/tmp-$fault" -cp "$jar" tlc2.TLC -config "$fault.cfg" -workers "${TLC_WORKERS:-$workers}" \
    -metadir "$work/states-$fault" WorkerEventLifecycle.tla >"$log" 2>&1 || rc=$?
  if [ "$fault" = none ]; then
    [ "$rc" -eq 0 ] && grep -q 'Model checking completed. No error has been found.' "$log" || { cat "$log"; return 1; }
    printf '%s\tpassed\t%s\n' "$fault" "$wanted" > "$row"
    grep -E 'states found|complete state graph search' "$log" | tail -2 >&2
  elif [ "$wanted" = 'VisibleHistoryGap' ]; then
    [ "$rc" -ne 0 ] && grep -Fq 'Error: Temporal properties were violated.' "$log" || { cat "$log"; return 1; }
    printf '%s\tcounterexample\t%s\n' "$fault" "$wanted" > "$row"
  else
    [ "$rc" -ne 0 ] && grep -Fq "Error: Invariant $wanted is violated." "$log" || { cat "$log"; return 1; }
    printf '%s\tcounterexample\t%s\n' "$fault" "$wanted" > "$row"
  fi
}

jobs_max="${FORMAL_JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}"
[ "$jobs_max" -le 8 ] || jobs_max=8
while read -r fault wanted; do
  while [ "$(jobs -rp | wc -l)" -ge "$jobs_max" ]; do sleep 0.05; done
  run "$fault" "$wanted" &
  faults="${faults:-} $fault"
done <<'CASES'
none no errors
ack-before-durable AckAfterDurable
wrong-ack MatchedAckOnly
skip-checkpoint CheckpointAfterDurable
silent-gap VisibleHistoryGap
duplicate-intake ExactlyOneInboxRow
stale-consumer FencedSettlement
retry-unknown UnknownDoesNotRedispatch
unknown-means-processed NeedsExactReceipt
status-means-accepted AcceptedAfterCurrentProof
reuse-stale-proof AcceptedAfterCurrentProof
CASES
wait
# A case writes its row only when it ended as wanted.
for fault in $faults; do
  [ -f "$work/$fault.row" ] || { echo "worker events: $fault failed" >&2; exit 1; }
  tee -a "$evidence/summary.tsv" < "$work/$fault.row"
done
echo "Worker events gate passed: $evidence"
