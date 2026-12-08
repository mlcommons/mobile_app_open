#!/bin/bash

# Decide whether a change needs the BrowserStack device tests.
# Reads changed file paths on stdin, separated by NUL bytes (as produced by
# `git diff --name-only -z`), and prints "false" only when every path is
# documentation: anything under docs/, or a .md file in the repository root such
# as README.md. Markdown elsewhere can be a build input, so it counts as a
# change, and so does any path containing a newline. Prints "true" in every
# other case, including empty input. Always exits 0.

set -uo pipefail

count=0
needed=false
# Read all input (no early exit, so the writer never gets SIGPIPE), including a
# last entry without a trailing NUL.
while IFS= read -r -d '' path || [[ -n "$path" ]]; do
  [[ -z "$path" ]] && continue
  count=$(( count + 1 ))
  # Newline-separated input fed by mistake must not look like one docs path.
  if [[ "$path" == *$'\n'* ]]; then
    needed=true
    continue
  fi
  if [[ "$path" == docs/* ]] || [[ "$path" == *.md && "$path" != */* ]]; then
    continue
  fi
  needed=true
done

if (( count == 0 )); then
  needed=true
fi
echo "$needed"
exit 0
