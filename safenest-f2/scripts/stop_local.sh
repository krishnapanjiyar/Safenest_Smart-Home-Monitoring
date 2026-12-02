#!/usr/bin/env bash
# Stops what run_local.sh started.
cd "$(dirname "$0")/.."
[ -f data/pids ] || { echo "nothing to stop"; exit 0; }
while read -r pid name; do kill "$pid" 2>/dev/null && echo "stopped $name"; done < data/pids
rm -f data/pids
