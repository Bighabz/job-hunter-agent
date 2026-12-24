#!/usr/bin/env bash
# One supervised live run for chosen jobs only (2026-12-23). Usage: one_job.sh <job url> [<job url> ...]
# The guard refuses every other job, the usual spending caps apply, and MODE goes back to off however this ends.
set -u
R=/home/clawd/me/job-autopilot
[ $# -gt 0 ] || { echo "Give at least one job address."; exit 2; }
[ "$(cat "$R/deepseek/MODE")" = off ] || { echo "The robot is already on; stop it first."; exit 2; }
trap 'echo off > "$R/deepseek/MODE"' EXIT
trap 'exit 130' INT TERM HUP
export HOME=/root DISPLAY=:99 JOBHUNT_BATCH_USD=0.50 JOBHUNT_DAILY_USD=1.50 JOBHUNT_ONLY_URLS="$*"
echo live > "$R/deepseek/MODE"
cd "$R" && bash "$R/run.sh"
