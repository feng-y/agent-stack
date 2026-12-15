#!/usr/bin/env bash
# Disposable slice worker. It reports state over OSC 7501 and logs every line typed into it.
set -u
log=$1 mode=${2:-idle}
st() { printf '\033]7501;state=%s:app=sa-p1-worker\007' "$1"; }
st working; sleep 1
if [ "$mode" = blocked ]; then st blocked; echo "needs a person: confirm the test fixture"; sleep 25; fi
echo "step done, waiting for the next instruction"; st idle
finish=0
while IFS= read -r line; do
  printf '%s\t%s\n' "$(date +%s%3N)" "$line" >> "$log"
  case $line in *finish*) finish=1 ;; esac
  case $line in *"[superagent-op:"*|*"[chief-msg:"*) ;; *) continue ;; esac
  st working; sleep 1
  if [ $finish = 1 ]; then echo "all steps done"; st done; else echo "step done, waiting"; st idle; fi
  finish=0
done
