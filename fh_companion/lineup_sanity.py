"""lineup_sanity.py - post-lineup sanity check for the daily 9:00 lineup run (2026-12-09). LINEUP MOVES ONLY.

Runs after set_lineups run/verify in daily_lineups.sh. For every day from today (latest scoring period) to the end of
the season it reads the lineup fresh from ESPN and looks for a healthy (ACTIVE, not injured) rostered player with a
game that day who sits on the bench while an eligible active slot is empty, or while a lower-valued eligible player
starts (dual eligibility and goalie start probability are handled by the same optimizer as set_lineups).

If a problem is found, the lineup for that day is re-planned once with the valid overrides only (overrides without an
expiry are already ignored by player_overrides.py) and, in --apply mode, written through set_lineups.py repair
(lineup slot moves only; espn_common.post_tx guard unchanged). If a problem remains, or the cause was an override,
ONE alert is pushed per day via grokbot_notify.py push (state: logs/lineup_sanity_state.json).

  python -m fh_companion.lineup_sanity            # read-only check, prints findings
  python -m fh_companion.lineup_sanity --apply    # check, re-set problem days once, alert (live daily run)
"""
from __future__ import annotations

import argparse, json, os, shlex, subprocess, sys, time
from datetime import date, datetime
from pathlib import Path

from .config import CFG
from .espn_common import DATA
from . import lineup_opt
from . import player_overrides as PO
from . import set_lineups as SL
KIT = Path(DATA)

BENCH, IR = 7, 8
SLOTNAME = {0: "C", 1: "LW", 2: "RW", 3: "F", 4: "D", 5: "G", 6: "UTIL", 7: "BN", 8: "IR"}
NOTIFY = os.environ.get("FH_SANITY_NOTIFY_CMD") or os.environ.get("FH_NOTIFY_CMD", "")   # empty: log only
STATE = KIT / "logs" / "lineup_sanity_state.json"
LOG = KIT / "logs" / "lineup_sanity.log"
DAILY_ALERT_CAP = 1


def log(m):
    line = f"{datetime.now().isoformat(timespec='seconds')} {m}"
    print(line, flush=True)
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f: f.write(line + "\n")


def healthy(p) -> bool:
    return PO.healthy(p)


def find_problems(players, info, slots, overrides=(), on=None):
    """Pure. players: roster for one day (incl. IR entries); info: optimize() info for movable players computed
    WITHOUT overrides (injury-unavailable still forced). Returns a list of problems:
    {player, id, kind: 'empty_slot'|'lower_valued_starter', detail, override: <action or None>}.
    A benched player is a problem when the override-free optimum starts him: that covers an eligible empty slot
    (possibly reached by shifting starters between slots) and displacing a lower-valued eligible starter."""
    mov = [p for p in players if p["slot"] != IR]
    if not mov: return []
    best = lineup_opt.assign(mov, info, slots, 6)
    out = []
    for p in mov:
        f = info[p["id"]]
        if p["slot"] != BENCH or not f["has"] or f.get("locked") or f["forced"] or not healthy(p): continue
        if best[p["id"]] == BENCH: continue
        # describe: empty eligible slot vs lower-valued starter
        counts = {sl: c for sl, c in slots.items() if sl not in (BENCH, IR)}
        used = {}
        for q in mov:
            if q["slot"] not in (BENCH, IR): used[q["slot"]] = used.get(q["slot"], 0) + 1
        empty = [sl for sl, c in counts.items() if used.get(sl, 0) < c and lineup_opt.can_play(p, sl)]
        act = PO.action_for(p["name"], list(overrides), on, p) if overrides else None
        if empty:
            kind, detail = "empty_slot", f"eligible {SLOTNAME.get(empty[0], empty[0])} slot is empty"
        else:
            bench_after = [q["name"] for q in mov if q["slot"] != BENCH and best[q["id"]] == BENCH]
            kind = "lower_valued_starter"
            detail = ("starts instead of " + ", ".join(bench_after)) if bench_after else "the optimal lineup starts him"
        out.append({"player": p["name"], "id": p["id"], "kind": kind, "detail": detail, "override": act,
                    "value": round(lineup_opt.weight(f), 3)})
    return out


def alert_allowed(state, today: str, cap=DAILY_ALERT_CAP) -> bool:
    return int((state.get("alerts") or {}).get(today, 0)) < cap


def record_alert(state, today: str):
    a = dict(state.get("alerts") or {}); a[today] = int(a.get(today, 0)) + 1
    keep = sorted(a)[-14:]
    return dict(state, alerts={k: a[k] for k in keep})


def notify(title, msg):
    if not NOTIFY: return
    try: subprocess.run(shlex.split(NOTIFY) + [title, msg], timeout=60, check=False)
    except Exception as e: log(f"notify failed: {e}")


def check_days(SL, s, spids, sched, vals, vbyid, slots, bench_n, latest):
    """Fresh read of each day; returns {spid: [problems]}."""
    found = {}
    for spid in spids:
        pl = SL.roster(s, spid)["players"]
        _, info = SL.optimize(pl, spid, sched, vals, time.time() * 1000, latest, slots, bench_n, vinfo=vbyid,
                              ignore_overrides=True)
        on = date.fromisoformat(SL.spid_date(spid))
        probs = find_problems(pl, info, slots or SL.SLOTS, SL.OVERRIDES, on)
        if probs: found[spid] = probs
    return found


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="re-set problem days once (lineup moves only) and alert")
    a = ap.parse_args(argv)
    for w in SL.OVERRIDE_WARNINGS: log(f"WARNING player_overrides: {w}")
    s = SL.session()
    boot = SL.roster(s, 0); latest, final = boot["latest"], boot["final"]
    SL.LATEST = latest
    sched = SL.schedule(s)
    slots, bench_n = SL.league_slots(s)
    players0 = SL.roster(s, latest)["players"]
    vals, vinfo, vbyid = {}, {}, {}
    pm = SL.pool_means(players0)
    for p in players0:
        vals[p["id"]], vinfo[p["name"]] = SL.value(p, pm[SL.is_goalie(p)]); vbyid[p["id"]] = vinfo[p["name"]]
    SL.rate_adjust(players0, vals, vbyid, sched)
    spids = list(range(latest, final + 1))
    found = check_days(SL, s, spids, sched, vals, vbyid, slots, bench_n, latest)
    today = date.today().isoformat()
    result = {"date": today, "checked_days": len(spids), "problems": {}, "reset_days": [], "remaining": {}, "overrides": []}
    result["overrides"] = PO.summary_rows(SL.OVERRIDES, date.today(), players0)
    for spid, probs in sorted(found.items()):
        result["problems"][str(spid)] = [dict(p, date=SL.spid_date(spid)) for p in probs]
        for p in probs:
            log(f"[{spid} {SL.spid_date(spid)}] SANITY: healthy benched {p['player']} (value {p['value']}): {p['detail']}"
                + (f"; override={p['override']}" if p["override"] else ""))
    remaining = dict(found)
    if found and a.apply:
        bad = ",".join(str(x) for x in sorted(found))
        log(f"re-setting problem days once: {bad}")
        r = subprocess.run([sys.executable, "-m", "fh_companion.set_lineups", "repair", bad], capture_output=True, text=True, timeout=1800)
        for ln in (r.stdout or "").splitlines()[-40:]: log("  repair: " + ln)
        result["reset_days"] = sorted(found)
        time.sleep(5)
        remaining = check_days(SL, s, sorted(found), sched, vals, vbyid, slots, bench_n, latest)
    for spid, probs in sorted(remaining.items()):
        result["remaining"][str(spid)] = [dict(p, date=SL.spid_date(spid)) for p in probs]
    override_caused = [p for probs in found.values() for p in probs if p["override"]]
    need_alert = bool(remaining) or bool(override_caused)
    try: state = json.loads(STATE.read_text())
    except Exception: state = {}
    if need_alert and a.apply:
        if alert_allowed(state, today):
            lines = []
            for spid, probs in sorted((remaining or found).items()):
                for p in probs:
                    lines.append(f"{SL.spid_date(spid)}: {p['player']} benched ({p['detail']})"
                                 + (f" - override {p['override']}" if p["override"] else ""))
            msg = ("Lineup sanity check found healthy benched players. "
                   + ("Still present after one re-set. " if remaining else "Caused by a player override. ")
                   + "; ".join(lines[:8]))
            notify("Fantasy hockey: lineup sanity check", msg[:900])
            state = record_alert(state, today)
            log("alert pushed")
        else:
            log("alert suppressed: daily sanity alert cap reached")
    state["last_run"] = datetime.now().isoformat(timespec="seconds")
    state["last_result"] = {k: result[k] for k in ("checked_days", "problems", "reset_days", "remaining", "overrides")}
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1))
    log(f"DONE sanity checked={len(spids)} problem_days={len(found)} remaining_days={len(remaining)} "
        f"override_caused={len(override_caused)} apply={a.apply}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
