#!/usr/bin/env bash
# checks-passed.sh REPOSITORY COMMIT: succeeds when every check of the commit has passed, not merely one of them.
# Exit 3 means none has failed and some are still running, so asking again later can help.
# The release's own jobs are left out: they are still running when this is asked.
set -euo pipefail
[[ $# = 2 ]] || { echo "usage: $0 OWNER/NAME COMMIT" >&2; exit 2; }
checks="$(gh api --paginate "repos/$1/commits/$2/check-runs?per_page=100" --jq '.check_runs[] | [.name, .status, .conclusion // "-"] | @tsv')"
checks="$(grep -vE $'^(build|publish|browser|install \\([^)]*\\)|install-mac)\t' <<<"$checks" || true)"
grep -qE $'^verify\t' <<<"$checks" || { echo "no verify check on $2" >&2; exit 1; }
if open="$(grep -vE $'\tcompleted\t(success|skipped)$' <<<"$checks")"; then
  printf 'not passed:\n%s\n' "$open" >&2
  grep -qE $'\tcompleted\t' <<<"$open" && exit 1
  exit 3
fi
echo "all $(wc -l <<<"$checks" | tr -d ' ') checks passed"
