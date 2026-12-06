"""heal - self-healing wrappers for the scheduled lineup jobs. LINEUP MOVES ONLY.

  python -m fh_companion.heal daily [run|plan]
                                (use in cron instead of scripts/daily_lineups.sh) run the daily job with retries
                                + backoff; the real LAST_STATUS is
                                written only when the run succeeds or the retries run out, so the 9:20 report
                                and alerts see one final result. AUTH / GUARD failures are never retried (a
                                person is needed). After the run: make sure today's pre-game checks are armed
                                (re-arm with retries) and, unless config auto_ir is true (the daily run then moves players itself via
                                fh_companion.ir_moves), run the read-only IR watch (fh_companion.ir_watch).
  retry_check(...)              used by goalie_check.py / skater_check.py --apply: retry a failed check with a
                                short backoff before puck drop; notifications from failed attempts are held and
                                only the final attempt's failure is sent.
Alerts go to FH_NOTIFY_CMD (a command that takes title and message arguments) only when a run still fails
after the retries; leave it unset to only log.
This module never posts to ESPN itself; every write stays inside the existing scripts and post_tx().
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    from .config import CFG, ROOT
    LOGDIR = Path(CFG.get("log_dir") or Path(CFG["data_dir"]) / "logs")
except Exception:  # noqa: BLE001 - tests / standalone
    ROOT = Path(__file__).resolve().parent.parent
    LOGDIR = ROOT / "data" / "logs"
KIT = ROOT
NOTIFY = os.environ.get("FH_NOTIFY_CMD", "")
DAILY_DELAYS = (120, 360, 720)        # seconds before retries 1-3 of the 9:00 run
GOALIE_DELAYS = (60, 150)             # goalie check runs ~60 min before puck drop
SKATER_DELAYS = (20, 45)              # skater checks run 15 and 5 min before puck drop
ARM_DELAYS = (60, 180)
NO_RETRY_RC = {2, 3, 130}             # cookies expired, guard refused, interrupted


def _log(msg):
    line = f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z} {msg}"
    print(line, flush=True)
    LOGDIR.mkdir(parents=True, exist_ok=True)
    with open(LOGDIR / f"heal_{datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def notify(title, message, cmd=None, run=subprocess.run):
    cmd = NOTIFY if cmd is None else cmd
    _log(f"notify: {title}: {message}")
    if not cmd:
        return
    try:
        run(shlex.split(cmd) + [title, message], timeout=60, check=False)
    except Exception as e:  # noqa: BLE001
        _log(f"notify failed: {type(e).__name__}")


# ------------------------------------------------------------------ pre-game checks
def retry_check(run, args, log, notify_mod, delays, sleep=time.sleep):
    """Run `run(args, log)`; on a retryable failure wait and try again. Notifications made by attempts that
    will be retried are held: sent if that attempt succeeds, dropped if it is retried. The last attempt
    notifies normally (and its exceptions propagate to the caller's handler)."""
    orig = notify_mod.notify
    for i in range(len(delays) + 1):
        final = i == len(delays)
        held = []
        if not final:
            def hold(title, message, cmd, dry_run=False, log=log, _h=held, _i=i):
                _h.append((title, message, cmd, dry_run))
                log(f"notify held (attempt {_i + 1}): {title}")
            notify_mod.notify = hold
        try:
            rc = int(run(args, log) or 0)
        except Exception as e:  # noqa: BLE001
            if final:
                raise
            rc = 1
            log(f"attempt {i + 1} raised {type(e).__name__}: {e}")
        finally:
            notify_mod.notify = orig
        if rc == 0 or rc in NO_RETRY_RC or final:
            for t, m, c, d in held:
                orig(t, m, c, d, log)
            if rc and i:
                log(f"check still failing after {i + 1} attempts (rc={rc})")
            return rc
        log(f"attempt {i + 1} failed rc={rc}; retrying in {delays[i]}s")
        sleep(delays[i])
    return rc


# ------------------------------------------------------------------ daily run
def classify(status: str) -> str:
    """'ok' | 'auth' | 'guard' | 'fail' for a LAST_STATUS line."""
    s = status or ""
    if " OK " in f" {s} " or re.search(r"\bOK mode=", s):
        return "ok"
    if "FAIL AUTH" in s:
        return "auth"
    if "FAIL GUARD" in s:
        return "guard"
    return "fail"


def daily(delays=DAILY_DELAYS, sleep=time.sleep, run=subprocess.run, mode="run", post_steps=True):
    import fcntl
    LOGDIR.mkdir(parents=True, exist_ok=True)
    lock = open(LOGDIR / ".heal.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        _log("SKIP: heal daily already running"); return 0
    attempt_status = LOGDIR / ".attempt_status"
    final = LOGDIR / "LAST_STATUS"
    env = dict(os.environ, FH_ATTEMPT_STATUS_FILE=str(attempt_status))
    kind, status = "fail", ""
    for i in range(len(delays) + 1):
        attempt_status.unlink(missing_ok=True)
        _log(f"daily attempt {i + 1}/{len(delays) + 1}")
        cmd = ([sys.executable, "-m", "fh_companion.daily", mode] if os.name == "nt"
               else [str(KIT / "scripts" / "daily_lineups.sh"), mode])
        p = run(cmd, env=env, timeout=3600, check=False, cwd=str(KIT))
        status = attempt_status.read_text().strip() if attempt_status.exists() else f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z} FAIL (no status written, exit={getattr(p, 'returncode', '?')})"
        kind = classify(status.split(" ", 3)[-1] if status else "")
        _log(f"attempt {i + 1}: {kind}: {status[:240]}")
        if kind in ("ok", "auth", "guard") or i == len(delays):
            break
        _log(f"retrying in {delays[i]}s")
        sleep(delays[i])
    tmp = final.with_suffix(".tmp"); tmp.write_text(status + "\n"); tmp.replace(final)
    if kind != "ok":
        why = {"auth": "ESPN cookies expired or invalid; refresh them (README, Authentication).",
               "guard": "the lineup-only guard refused a payload; nothing was sent for it."}.get(kind, f"still failing after {i + 1} tries.")
        notify("Fantasy hockey: daily lineup run failed", f"{why} {status[:300]}")
    if not post_steps:
        return 0 if kind == "ok" else 1
    ensure_armed(run=run, sleep=sleep)
    if not CFG.get("auto_ir"):
        try:
            from . import ir_watch
            ir_watch.main([])
        except Exception as e:  # noqa: BLE001
            _log(f"ir_watch failed: {type(e).__name__}: {e}")
    return 0 if kind == "ok" else 1


def arm_failed_today(log_text: str) -> bool:
    """True if the last live run in today's daily log reported a failed pre-game check schedule."""
    runs = log_text.split("daily_lineups.sh mode=run")
    return len(runs) > 1 and "pre-game check schedule failed" in runs[-1]


def ensure_armed(run=subprocess.run, sleep=time.sleep, delays=ARM_DELAYS):
    lp = LOGDIR / f"daily_{datetime.now():%Y%m%d}.log"
    text = lp.read_text(errors="replace") if lp.exists() else ""
    if not arm_failed_today(text):
        return True
    for i in range(len(delays) + 1):
        _log(f"pre-game checks not armed; re-arming (attempt {i + 1})")
        p = run([str(KIT / "scripts" / "schedule_goalie_checks.sh"), "--arm"], timeout=900, check=False,
                capture_output=True, text=True)
        out = (getattr(p, "stdout", "") or "") + (getattr(p, "stderr", "") or "")
        with open(lp, "a", encoding="utf-8") as f:
            f.write(f"--- {datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z} heal re-arm exit={p.returncode}\n{out}\n")
        if p.returncode == 0:
            return True
        if i < len(delays):
            sleep(delays[i])
    notify("Fantasy hockey: pre-game checks not armed",
           "Starting-goalie and scratch checks could not be scheduled today after retries. Lineups are set.")
    return False


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["daily"]:
        return daily(mode=argv[1] if len(argv) > 1 else "run")
    if argv[:1] == ["ensure-armed"]:
        return 0 if ensure_armed() else 1
    print(__doc__); return 2


if __name__ == "__main__":
    raise SystemExit(main())
