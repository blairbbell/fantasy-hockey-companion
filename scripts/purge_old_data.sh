#!/bin/bash
# purge_old_data.sh - delete dated report HTML older than REPORT_DAYS (default 10),
# never index.html, and delete dated pull_*.json dumps older than PULL_DAYS (default 14).
# Always keeps pull_latest_raw.json (and pull_latest.json).
#
# Intended to run from the same daily job that already purges old report HTML
# (for example, a 09:45 cron). It does not write to ESPN.
#
# Usage:
#   scripts/purge_old_data.sh [--dry-run] [--root DIR] [--report-dir DIR] [--pull-dir DIR]
#                             [--report-days N] [--pull-days N]
set -euo pipefail

DRY=0
ROOT=""
REPORT_DIR=""
PULL_DIR=""
REPORT_DAYS=10
PULL_DAYS=14

usage() { sed -n '2,16p' "$0" | tr -d '#'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY=1 ;;
    --root) ROOT="${2:?}"; shift ;;
    --report-dir) REPORT_DIR="${2:?}"; shift ;;
    --pull-dir) PULL_DIR="${2:?}"; shift ;;
    --report-days) REPORT_DAYS="${2:?}"; shift ;;
    --pull-days) PULL_DAYS="${2:?}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

if [ -z "$ROOT" ] && [ -z "$REPORT_DIR" ] && [ -z "$PULL_DIR" ]; then
  HERE="$(cd "$(dirname "$0")" && pwd)"
  if [ -d "$HERE/../fh_companion" ]; then
    ROOT="$(cd "$HERE/.." && pwd)"
  else
    ROOT="$HERE"
  fi
fi

if [ -z "$REPORT_DIR" ]; then
  if [ -d "$ROOT/report" ]; then
    REPORT_DIR="$ROOT/report"
  else
    REPORT_DIR="$ROOT/data/report"
  fi
fi
if [ -z "$PULL_DIR" ]; then
  if ls "$ROOT"/pull_*.json >/dev/null 2>&1; then
    PULL_DIR="$ROOT"
  elif [ -d "$ROOT/data" ]; then
    PULL_DIR="$ROOT/data"
  else
    PULL_DIR="$ROOT"
  fi
fi

# Refuse non-integer day counts.
case "$REPORT_DAYS" in (*[!0-9]*) echo "report-days must be an integer" >&2; exit 2 ;; esac
case "$PULL_DAYS" in (*[!0-9]*) echo "pull-days must be an integer" >&2; exit 2 ;; esac

list_html() {
  if [ -d "$REPORT_DIR" ]; then
    # Same find semantics as the original "older than 10 days, never index.html" job.
    find "$REPORT_DIR" -maxdepth 1 -type f -name "*.html" ! -name index.html -mtime +"$REPORT_DAYS"
  fi
}

list_pulls() {
  if [ -d "$PULL_DIR" ]; then
    find "$PULL_DIR" -maxdepth 1 -type f \( -name 'pull_*.json' -o -name 'pull_*_raw.json' \) \
      ! -name 'pull_latest_raw.json' ! -name 'pull_latest.json' -mtime +"$PULL_DAYS"
  fi
}

mapfile -t HTML < <(list_html | sort)
mapfile -t PULLS < <(list_pulls | sort)

echo "purge: report_dir=$REPORT_DIR (keep index.html, delete html older than ${REPORT_DAYS}d): ${#HTML[@]} file(s)"
echo "purge: pull_dir=$PULL_DIR (keep pull_latest*.json, delete dumps older than ${PULL_DAYS}d): ${#PULLS[@]} file(s)"

if [ "$DRY" -eq 1 ]; then
  for f in "${HTML[@]+"${HTML[@]}"}" "${PULLS[@]+"${PULLS[@]}"}"; do
    [ -n "${f:-}" ] && echo "dry-run: would delete $f"
  done
  exit 0
fi

n=0
for f in "${HTML[@]+"${HTML[@]}"}" "${PULLS[@]+"${PULLS[@]}"}"; do
  [ -n "${f:-}" ] || continue
  rm -f "$f"
  echo "deleted $f"
  n=$((n + 1))
done
echo "purge: deleted $n file(s)"
