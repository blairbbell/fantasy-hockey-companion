#!/bin/bash
# Arm (or dry-run) today's one-shot pre-game checks: starting goalies (T-60) and skater
# scratches (T-15 and T-5 by default). Called from daily_lineups.sh on every `run`, even when
# an earlier step failed. No new cron line.
# Usage: scripts/schedule_goalie_checks.sh [--dry-run|--arm]
#        scripts/schedule_goalie_checks.sh check --dry-run [--date YYYY-MM-DD]     (goalie check)
#        scripts/schedule_goalie_checks.sh skater-check --dry-run [--game-start ISO] (skater check)
set -u
APP="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"; [ -x "$APP/.venv/bin/python" ] && PY="$APP/.venv/bin/python"
cd "$APP" || exit 1
# Cron has no user-systemd environment; linger still requires XDG_RUNTIME_DIR to arm timers.
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"
  export DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
fi
MODE="${1:-}"
case "$MODE" in
  check) shift; exec "$PY" -m fh_companion.goalie_check check "$@" ;;
  skater-check) shift; exec "$PY" -m fh_companion.skater_check check "$@" ;;
esac
if [ "$MODE" = "--arm" ] || [ "$MODE" = "arm" ]; then FLAG=--arm; else FLAG=--dry-run; fi
rc=0
"$PY" -m fh_companion.goalie_check schedule "$FLAG" || { echo "goalie check schedule failed"; rc=1; }
"$PY" -m fh_companion.skater_check schedule "$FLAG" || { echo "skater check schedule failed"; rc=1; }
exit $rc
