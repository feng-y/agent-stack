#!/usr/bin/env bash
set -u
here="$(cd "$(dirname "$0")" && pwd)"
jar="${TLA2TOOLS:-/root/.local/share/to-pages/tla2tools-1.7.4.jar}"
[ -f "$jar" ] || { echo "TLA2TOOLS jar not found; set TLA2TOOLS" >&2; exit 2; }
out="${1:-$(mktemp -d /tmp/chief-environment-tlc-XXXXXX)}"
models="${MODELS:-ChiefEnvironment ChiefRecovery ChiefArtifact ChiefPolicy ChiefNotification}"
mkdir -p "$out"
# TLC's state queue and fingerprints live under the work root and can grow past a small disk.
# Each run needs min_free GB free there, is killed above max_state GB of state, and its state is
# deleted when it ends; the logs in $out stay.
root="${TLC_WORK_ROOT:-${TMPDIR:-/tmp}}" min_free="${TLC_MIN_FREE_GB:-4}" max_state="${TLC_MAX_STATE_GB:-16}"
work="$(mktemp -d "$root/chief-tlc-work-XXXXXX")" || exit 2
trap 'rm -rf "$work"' EXIT
free_gb() { df -Pk "$root" | awk 'NR==2{print int($4/1048576)}'; }
for m in $models; do cp "$here/$m".tla "$here/$m".*cfg "$work/"; done
{ java -version 2>&1; echo "tla2tools_sha256=$(sha256sum "$jar" | cut -d' ' -f1)"; } > "$out/toolchain.txt"
failed=0
for m in $models; do
  if (cd "$work" && java -cp "$jar" tla2sany.SANY "$m.tla") > "$out/$m.sany.log" 2>&1; then echo "PASS SANY $m"; else echo "FAIL SANY $m"; failed=1; fi
done
# TLC exits 12 on an invariant violation and 13 on a PROPERTY violation.
run() {
  local model="$1" cfg="$2" want="$3" got code tlc size meta="$work/meta-$2"
  case " $models " in *" $model "*) ;; *) return ;; esac
  if [ "$(free_gb)" -lt "$min_free" ]; then echo "FAIL $cfg: less than ${min_free}GB free under $root"; failed=1; return; fi
  (cd "$work" && exec java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -config "$cfg" -workers "${TLC_WORKERS:-4}" -metadir "$meta" "$model.tla") > "$out/$cfg.tlc.log" 2>&1 &
  tlc=$!
  while kill -0 "$tlc" 2>/dev/null; do
    size=$(du -sm "$meta" 2>/dev/null | cut -f1)
    if [ "$(free_gb)" -lt "$min_free" ] || [ "${size:-0}" -gt $((max_state * 1024)) ]; then
      kill "$tlc"; echo "verify-environment: stopped at ${size:-0}MB of state with $(free_gb)GB free under $root" >> "$out/$cfg.tlc.log"; break
    fi
    sleep 5
  done
  wait "$tlc"; code=$?
  rm -rf "$meta"
  got="$(grep -oE 'No error has been found|(Invariant|Action property) [A-Za-z]+ is violated' "$out/$cfg.tlc.log" | head -1)"
  if [ "$want" = "No error has been found" ]; then
    [ "$code" = 0 ] && grep -q 'depth of the complete state graph search is' "$out/$cfg.tlc.log" || got="$got (exit $code, search incomplete)"
  else
    case "$want" in Invariant*) [ "$code" = 12 ] ;; *) [ "$code" = 13 ] ;; esac || got="$got (exit $code)"
  fi
  if [ "$got" = "$want" ]; then echo "PASS $cfg: $got"; else echo "FAIL $cfg: got [$got] want [$want]"; failed=1; fi
}
run ChiefEnvironment ChiefEnvironment.cfg "No error has been found"
run ChiefEnvironment ChiefEnvironment.noLock.cfg "Invariant OneInstaller is violated"
run ChiefEnvironment ChiefEnvironment.sharedGrant.cfg "Invariant InstallScoped is violated"
run ChiefEnvironment ChiefEnvironment.staleRecheck.cfg "Invariant InstallScoped is violated"
run ChiefEnvironment ChiefEnvironment.absentTimeout.cfg "Invariant NoFalseAbsent is violated"
run ChiefEnvironment ChiefEnvironment.statusAnyVersion.cfg "Invariant NoFalseReceipt is violated"
run ChiefEnvironment ChiefEnvironment.staleSubmit.cfg "Action property ConfirmedStays is violated"
run ChiefRecovery ChiefRecovery.cfg "No error has been found"
run ChiefRecovery ChiefRecovery.noGrantCheck.cfg "Invariant RepairOnlyInGrant is violated"
run ChiefRecovery ChiefRecovery.parallelActions.cfg "Invariant OneUnresolved is violated"
run ChiefRecovery ChiefRecovery.resendUnknown.cfg "Invariant NoBlindResend is violated"
run ChiefRecovery ChiefRecovery.absentOnRetry.cfg "Invariant AbsentMeansUnwritten is violated"
run ChiefRecovery ChiefRecovery.completeUnknown.cfg "Invariant NoUnknownCompletion is violated"
run ChiefArtifact ChiefArtifact.cfg "No error has been found"
run ChiefArtifact ChiefArtifact.reresolve.cfg "Invariant RunsGrantedBytes is violated"
run ChiefArtifact ChiefArtifact.labelOnly.cfg "Invariant RunsGrantedBytes is violated"
run ChiefArtifact ChiefArtifact.profileLock.cfg "Invariant OneWriter is violated"
run ChiefArtifact ChiefArtifact.textRefusal.cfg "Action property AbsentIsRefusal is violated"
run ChiefArtifact ChiefArtifact.parentLock.cfg "Invariant WriterHoldsLock is violated"
run ChiefArtifact ChiefArtifact.statusNoLock.cfg "Invariant StatusSeesQuietTarget is violated"
run ChiefPolicy ChiefPolicy.cfg "No error has been found"
run ChiefPolicy ChiefPolicy.crossScope.cfg "Invariant KeyUnderPolicy is violated"
run ChiefPolicy ChiefPolicy.wideMatcher.cfg "Invariant KeyUnderPolicy is violated"
run ChiefPolicy ChiefPolicy.noPolicyRecheck.cfg "Invariant KeyUnderPolicy is violated"
run ChiefPolicy ChiefPolicy.rederive.cfg "Invariant KeyUnderPolicy is violated"
run ChiefPolicy ChiefPolicy.absentOnUnknown.cfg "Invariant OneKey is violated"
run ChiefNotification ChiefNotification.cfg "No error has been found"
run ChiefNotification ChiefNotification.silentExhaustion.cfg "Invariant NoSilentExhaustion is violated"
for m in $models; do
  echo "$m: $(grep -hoE '^[0-9]+ states generated, [0-9]+ distinct states found|depth of the complete state graph search is [0-9]+' "$out/$m.cfg.tlc.log" | paste -sd' ')"
done
echo "logs $out"
exit $failed
