#!/bin/bash
# Arm (or dry-run) one-shot starting-goalie checks for today's rostered goalie games.
# Called from daily_lineups.sh after a successful `run`. No new cron line.
# Usage: scripts/schedule_goalie_checks.sh [--dry-run|--arm]
#        scripts/schedule_goalie_checks.sh check --dry-run [--date YYYY-MM-DD]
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
if [ "$MODE" = "check" ]; then
  shift
  exec "$PY" -m fh_companion.goalie_check check "$@"
fi
if [ "$MODE" = "--arm" ] || [ "$MODE" = "arm" ]; then
  exec "$PY" -m fh_companion.goalie_check schedule --arm
fi
exec "$PY" -m fh_companion.goalie_check schedule --dry-run "$@"
