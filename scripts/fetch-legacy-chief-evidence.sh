#!/usr/bin/env bash
# Fetch only the public, immutable pre-split commits needed for tests. No checkouts.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
legacy=https://github.com/feng-y/skill.git
pins=(
  a05896814ba324469216148815badc07f08dec1d
  acbb176c34d10aee3911fa8fca7afe3af77ba83c
  fb6baf39807c0432a6c1b3c2acfc9dbd18ae839f
)
missing=()
for sha in "${pins[@]}"; do
  git cat-file -e "$sha^{commit}" 2>/dev/null || missing+=("$sha")
done
if (( ${#missing[@]} )); then
  git fetch --no-tags --depth=1 "$legacy" "${missing[@]}"
fi
for sha in "${pins[@]}"; do git cat-file -e "$sha^{commit}"; done
# The native local Goal round ran on this repository's own commit.
local_goal=b0cd08a290c9b2c808dee7651c240118a75dc623
git cat-file -e "$local_goal^{commit}" 2>/dev/null || git fetch --no-tags --depth=1 origin "$local_goal"
git cat-file -e "$local_goal^{commit}"
