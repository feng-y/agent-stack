#!/usr/bin/env bash
# Reproducible SANY + TLC gate for the SuperAgent state-machine specs.
# Positive models must exhaust their bounded state graph with no invariant error.
# Negative models must produce the named invariant violation; that proves the
# invariant is not vacuous and that the guarded transition matters.
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
EVIDENCE="$ROOT/formal/evidence"
mkdir -p "$EVIDENCE"
JAVA="${JAVA:-java}"
JAR="${TLA2TOOLS:-}"
if [ -z "$JAR" ]; then
  for candidate in /root/.cache/davinci/tla2tools-1.7.4.jar /root/.local/share/to-pages/tla2tools-1.7.4.jar; do
    if [ -f "$candidate" ]; then JAR="$candidate"; break; fi
  done
fi
if [ ! -f "$JAR" ]; then echo "TLA2TOOLS jar not found; set TLA2TOOLS" >&2; exit 2; fi

POSITIVE="${FORMAL_POSITIVE-component/DocumentStore component/EventLog component/TimerStore component/RunHost component/Deferred component/Memory component/Outbox component/Effect component/Lifecycle component/NativeDecision composition/CompositionAtomic composition/CompositionDeferred}"
NEGATIVE="${FORMAL_NEGATIVE-negative/EventLogScopeBug negative/OutboxResend negative/OutboxExpiredReclaim negative/DeferredForeign negative/RunDouble negative/RunReleaseExpired negative/TimerDouble negative/EffectExpiredReclaim negative/EffectAbsentInflight negative/EffectBlindRequeue negative/EffectNoRecheck negative/EffectInRun negative/EffectPauseSpends negative/NativeNoClaim negative/NativeResendUnknown negative/NativeConfirmUnproven negative/NativeReanswer negative/NativeAbsentOnUnproven negative/NativeDeferredSpent negative/NativeRecoveryNoClaim}"

"$JAVA" -version > "$EVIDENCE/toolchain.txt" 2>&1
echo "tla2tools=$JAR" >> "$EVIDENCE/toolchain.txt"
echo "tla2tools_sha256=$(sha256sum "$JAR" | cut -d' ' -f1)" >> "$EVIDENCE/toolchain.txt"
echo "node=$(node --version 2>/dev/null || echo unavailable)" >> "$EVIDENCE/toolchain.txt"
"$JAVA" -cp "$JAR" tlc2.TLC -help 2>&1 | head -4 | sed 's/\x1b\[[0-9;]*m//g' >> "$EVIDENCE/toolchain.txt"

work="$(mktemp -d /tmp/superagent-formal-XXXXXX)"
summary="$EVIDENCE/${FORMAL_SUMMARY:-summary.tsv}"
: > "$summary"
printf "kind\tspec\tsany\ttlc\tdistinct\tgenerated\tdepth\texpected\tactual\n" >> "$summary"
failed=0

run_case() {
  local kind="$1" rel="$2" expect="$3"
  local file="$ROOT/formal/$rel.tla" cfg="$ROOT/formal/$rel.cfg"
  local name; name="$(basename "$rel")"
  local sany_log="$EVIDENCE/$name.sany.log" tlc_log="$EVIDENCE/$name.tlc.log"
  local sany_status tlc_status distinct generated depth expected actual

  if [ ! -f "$file" ] || [ ! -f "$cfg" ]; then
    echo "missing $rel" >&2; failed=1; return
  fi
  # Stage the case beside the component modules so a negative control can EXTENDS the real spec.
  local stage="$work/$name/src"
  mkdir -p "$stage"
  cp "$ROOT"/formal/component/*.tla "$stage/"
  cp "$file" "$cfg" "$stage/"
  (cd "$stage" && "$JAVA" -cp "$JAR" tla2sany.SANY "$name.tla") > "$sany_log" 2>&1
  sany_status=$?
  timeout 900 "$JAVA" -cp "$JAR" tlc2.TLC -config "$stage/$name.cfg" -workers "${TLC_WORKERS:-4}" -metadir "$work/$name" "$stage/$name.tla" > "$tlc_log" 2>&1
  tlc_status=$?
  distinct="$(grep -oE '[0-9,]+ distinct states found' "$tlc_log" | tail -1 | tr -dc '0-9')"
  generated="$(grep -oE '[0-9,]+ states generated' "$tlc_log" | tail -1 | tr -dc '0-9')"
  depth="$(grep -oE 'The depth of the complete state graph search is [0-9]+' "$tlc_log" | grep -oE '[0-9]+' | tail -1)"
  if [ "$expect" = "pass" ]; then
    expected="no error"
    if [ "$sany_status" -eq 0 ] && [ "$tlc_status" -eq 0 ] && grep -q 'Model checking completed. No error has been found.' "$tlc_log"; then
      actual="no error"
    else
      actual="FAILED"; failed=1
    fi
  else
    expected="invariant violation"
    if [ "$sany_status" -eq 0 ] && [ "$tlc_status" -ne 0 ] && grep -q 'Error: Invariant' "$tlc_log"; then
      actual="invariant violation"
    else
      actual="MISSING COUNTEREXAMPLE"; failed=1
    fi
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s/%s\n' "$kind" "$rel" "$sany_status" "$tlc_status" \
    "${distinct:-?}" "${generated:-?}" "${depth:-?}" "$expected" "$actual" >> "$summary"
  printf '%-42s %-6s %-8s distinct=%-8s depth=%s\n' "$rel" "$kind" "$actual" "${distinct:-?}" "${depth:-?}"
}

for rel in $POSITIVE; do run_case positive "$rel" pass; done
for rel in $NEGATIVE; do run_case negative "$rel" fail; done

echo "evidence: $EVIDENCE"
if [ "$failed" -ne 0 ]; then echo "FORMAL GATE FAILED" >&2; exit 1; fi
echo "FORMAL GATE PASSED"
