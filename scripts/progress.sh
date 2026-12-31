#!/usr/bin/env bash
# Shows what the running dev tasks are doing, without disturbing them.
#
#   bash scripts/progress.sh
#
# The harness's work folder in the task container tells the stage: register.md
# (requirements), draft.tar (first complete answer), review_N_* (reviewers at
# work), fixN.tar / optimiseN.tar (a round that was accepted).
set -uo pipefail
echo "now: $(date '+%H:%M') UTC"
found=no
for c in $(docker ps -q); do
  listing=$(docker exec "$c" sh -c 'ls -ltr --time-style=+%H:%M /tmp/ple' 2>/dev/null | awk 'NR > 1 {print "  " $6 "  " $7}')
  [ -n "$listing" ] || continue
  found=yes
  echo
  echo "== $(docker inspect -f '{{.Name}}' "$c" | cut -c2-70), started $(docker inspect -f '{{.State.StartedAt}}' "$c" | cut -c12-16) UTC"
  echo "$listing" | tail -25
  docker exec "$c" sh -c 'echo "  lines in the register: $(cat /tmp/ple/register.md 2>/dev/null | wc -l)"
    echo "  files changed in the last 15 minutes: $(find /tmp /app /filesystem /home -xdev -type f -mmin -15 2>/dev/null | wc -l)"' 2>/dev/null
done
for c in $(docker ps -q --filter name=plebench-serve); do
  events=$(docker logs --tail 3000 "$c" 2>/dev/null | grep '^PLE ' | tail -6 | cut -c1-260)
  [ -n "$events" ] && echo && echo "== latest events" && echo "$events"
done
[ "$found" = yes ] || echo "no task is running a harness right now"
exit 0
