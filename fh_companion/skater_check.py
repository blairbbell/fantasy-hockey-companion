"""Pre-lock skater scratch check: shortly before each game with one of your started skaters,
confirm he is actually dressed and, if he is scratched or ruled out, start the best eligible
bench player who still has a game (lineup moves only, with dual-eligibility slot shifts).

The morning daily run arms one-shot `systemd-run --user` timers (fh-skater-check-YYYYMMDD-HHMM);
no fixed cron line. Writes go through espn_common.post_tx() and its lineup-only guard: no adds,
drops, claims, or IR moves. Goalies are frozen here (the starting-goalie check owns the G slots).

Sources: the NHL game roster (api-web.nhle.com play-by-play `rosterSpots`), which drops to the
dressed 20 per team shortly before puck drop, plus ESPN injury status re-read at check time.
A player counts as scratched only when the dressed list is posted (cut to <= 20 for his team, which
happens roughly 5-20 minutes before puck drop) and he is not on it, or when ESPN now lists him OUT /
IR / suspended. Name matching is lenient (same last name plus first initial, or a unique last name on
that team) so a nickname never benches a dressed player.

Usage:
  python3 skater_check.py schedule [--date YYYY-MM-DD] [--lead-minutes 15,5] [--dry-run | --arm]
  python3 skater_check.py check    [--game-start ISO] [--dry-run | --apply]
"""
from __future__ import annotations

import argparse
import fcntl
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:  # package layout (python -m fh_companion.skater_check)
    from . import goalie_check as GC
    from . import set_lineups as SL
    from . import espn_common as EC
except ImportError:  # flat kit layout (python3 skater_check.py)
    import goalie_check as GC
    import set_lineups as SL
    import espn_common as EC

PREFIX = "fh-skater-check-"
DEFAULT_LEADS = "15,5"          # minutes before puck drop (ESPN locks at the scheduled start)
DRESSED_MAX = 20                 # 18 skaters + 2 goalies
OFFICIAL_STATES = {"LIVE", "CRIT", "OFF", "FINAL"}  # PRE starts ~30 min out, before the cut to 20
NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION"}


# ---------------------------------------------------------------------------
# Pure helpers (fixtures in tests)
# ---------------------------------------------------------------------------

def dressed_from_pbp(pbp: dict) -> dict:
    """{team tricode: {"official": bool, "names": [...], "count": n}} from a play-by-play payload."""
    teams = {}
    for side in ("awayTeam", "homeTeam"):
        t = pbp.get(side) or {}
        if t.get("id") is not None:
            teams[int(t["id"])] = GC.normalize_team(t.get("abbrev"))
    state = str(pbp.get("gameState") or "").upper()
    out: dict = {}
    for spot in pbp.get("rosterSpots") or []:
        tri = teams.get(int(spot.get("teamId") or -1))
        if not tri:
            continue
        rec = out.setdefault(tri, {"official": False, "names": [], "count": 0})
        rec["names"].append(GC._nhl_name(spot) or "")
        rec["count"] += 1
    for tri in teams.values():
        rec = out.setdefault(tri, {"official": False, "names": [], "count": 0})
        rec["official"] = rec["count"] > 0 and (state in OFFICIAL_STATES or rec["count"] <= DRESSED_MAX)
    return out


def on_list(name: str | None, names: list[str]) -> bool:
    """Lenient match: full GC.names_match, or same last name with the same first initial, or a last
    name that appears exactly once on the list."""
    if any(GC.names_match(name, n) for n in names):
        return True
    pa = GC._name_parts(name)
    if not pa:
        return True  # no name to compare: never treat as scratched
    same_last = [GC._name_parts(n) for n in names if GC._name_parts(n)[-1:] == pa[-1:]]
    if len(same_last) == 1:
        return True
    return any(q and q[0][:1] == pa[0][:1] for q in same_last)


def scratch_reason(player: dict, team: str, dressed: dict) -> str:
    """'' when the player looks available; otherwise why he should sit."""
    inj = (player.get("inj") or "ACTIVE").upper()
    if inj in NO_START or player.get("injured"):
        return f"ESPN {inj.lower()}"
    d = dressed.get(team)
    if d and d["official"] and not on_list(player.get("name"), d["names"]):
        return "not on the NHL game roster"
    return ""


def find_scratches(players: list[dict], team_of, dressed: dict, window_teams: set, is_goalie, active_slots) -> dict:
    """{player id: reason} for skaters (any slot except IR) whose team plays in the window."""
    out = {}
    for p in players:
        if p["slot"] == 8 or is_goalie(p):
            continue
        team = team_of(p)
        if team not in window_teams:
            continue
        why = scratch_reason(p, team, dressed)
        if why:
            out[p["id"]] = why
    return out


def check_times(starts: list[datetime], leads: list[int], now: datetime) -> list[dict]:
    """One record per (start, lead) whose check time is still before puck drop."""
    out = []
    for st in sorted(set(starts)):
        for lead in sorted(set(leads), reverse=True):
            at = st - timedelta(minutes=lead)
            skipped = "game already started" if st.timestamp() <= now.timestamp() + GC.LOCK_GRACE_SEC else ""
            out.append({"game_start": st, "check_at": at, "lead": lead, "skipped": skipped})
    return out


def parse_leads(s: str) -> list[int]:
    leads = [int(x) for x in str(s).split(",") if x.strip()]
    if not leads or any(x < 1 or x > 180 for x in leads):
        raise ValueError("lead minutes must be 1..180")
    return leads


# ---------------------------------------------------------------------------
# Live wiring
# ---------------------------------------------------------------------------

def _log_dir() -> Path:
    try:
        _, d = GC._data_paths()
        return Path(d)
    except Exception:
        return Path("logs")


def _notify_cmd() -> str:
    f = getattr(GC, "_default_notify_cmd", None)
    return (f() if f else "") or os.environ.get("FH_GOALIE_NOTIFY_CMD") or os.environ.get("FH_NOTIFY_CMD") or ""


def _reinvoke_argv() -> list[str]:
    if __package__:
        return [sys.executable, "-m", f"{__package__}.skater_check"]
    return [sys.executable, str(Path(__file__).resolve())]


def _team_of(sched):
    return lambda p: GC.normalize_team(sched.get(str(p["pro"]), {}).get("abbrev"))


def _load_today(s, offset_days: int = 0):
    """(latest scoring period, schedule, slots, bench count, roster at latest + offset_days)."""
    boot = SL.roster(s, 0)
    latest = boot["latest"]
    sched = SL.schedule(s)
    slots, bench_n = SL.league_slots(s)
    players = SL.roster(s, latest + max(0, offset_days))["players"]
    return latest, sched, slots, bench_n, players


def run_schedule(args, log) -> int:
    tz = GC.local_tz(args.tz)
    day = date.fromisoformat(args.date) if args.date else datetime.now(tz).date()
    now = datetime.now(tz)
    leads = parse_leads(args.lead_minutes)
    dry = not args.arm
    log(f"skater schedule date={day} leads={leads} dry={dry}")
    s = EC.session()
    latest, sched, _slots, _bn, players = _load_today(s, (day - now.date()).days)
    team_of = _team_of(sched)
    starters = [p for p in players if p["slot"] not in (7, 8) and not SL.is_goalie(p)]
    teams = {team_of(p) for p in starters}
    raw = GC.fetch_nhl_schedule(day)
    games = [g for g in GC.games_on_local_date(raw, day, tz) if g.teams & teams]
    recs = check_times([g.start for g in games], leads, now)
    for r in recs:
        unit = GC.timer_unit_name(r["check_at"], tz, PREFIX)
        names = sorted(p["name"] for p in starters
                       if any(team_of(p) in g.teams and g.start == r["game_start"] for g in games))
        tag = "SKIP " + r["skipped"] if r["skipped"] else ("WOULD ARM" if dry else "ARM")
        log(f"{tag} {unit}  check {r['check_at'].astimezone(tz):%Y-%m-%d %H:%M %Z}  puck "
            f"{r['game_start'].astimezone(tz):%H:%M %Z}  T-{r['lead']}  {', '.join(names)}")
    if not recs:
        log("no started-skater games on this date")
    if dry:
        return 0
    todo = [r for r in recs if not r["skipped"]]
    GC.stop_goalie_timers(log=log, day=day, tz=tz, base=PREFIX)
    late = [r for r in todo if r["check_at"] <= now]
    later = [r for r in todo if r["check_at"] > now]
    # A due check (between check time and puck drop) runs once now for that start.
    for st in sorted({r["game_start"] for r in late}):
        if not any(r["game_start"] == st for r in later):
            run_check(argparse.Namespace(tz=args.tz, game_start=GC.to_utc_iso(st), apply=True, notify_cmd=args.notify_cmd), log)
    root = _reinvoke_argv() + ["--tz", tz.key, "check", "--apply"]
    if later:
        GC.arm_systemd_timers(later, root, tz, dry_run=False, log=log, workdir=str(Path(__file__).resolve().parent.parent if __package__ else Path(__file__).resolve().parent),
                              prefix=PREFIX, what="skater scratch check")
    log("timers now:\n" + (GC.list_goalie_timers(PREFIX) or "(none)"))
    return 0


def run_check(args, log) -> int:
    tz = GC.local_tz(args.tz)
    now = datetime.now(tz)
    window = [GC.parse_iso(args.game_start)] if args.game_start else []
    day = GC.local_day(window[0], tz) if window else now.date()
    apply = bool(args.apply)
    if apply and day != now.date():
        log(f"refusing to apply: {day} is not today; dry-run only"); apply = False
    log(f"skater check date={day} window={args.game_start or 'all today'} apply={apply}")
    s = EC.session()
    latest, sched, slots, bench_n, players = _load_today(s)
    team_of = _team_of(sched)
    raw = GC.fetch_nhl_schedule(day)
    games = GC.games_on_local_date(raw, day, tz)
    wgames = [g for g in games if not window or GC._close_to_any(g.start, window, tol_sec=120)]
    if any(g.start.timestamp() <= now.timestamp() + GC.LOCK_GRACE_SEC for g in wgames) and window:
        log("window game already started; nothing to do"); return 0
    dressed = {}
    for g in wgames:
        try:
            st, body, _ = GC.http_get(f"{GC.NHL_BASE}/gamecenter/{g.game_id}/play-by-play", 30, "application/json")
            if st == 200:
                import json as _json
                part = dressed_from_pbp(_json.loads(body))
                dressed.update(part)
                log(f"NHL roster {g.label()} {g.state}: " + ", ".join(f"{t}={v['count']}{' dressed' if v['official'] else ' (not final)'}" for t, v in part.items()))
        except Exception as e:  # noqa: BLE001
            log(f"NHL roster {g.label()} failed: {e}")
    wteams = {t for g in wgames for t in g.teams}
    scr = find_scratches(players, team_of, dressed, wteams, SL.is_goalie, None)
    active_scr = {pid: why for pid, why in scr.items() if next(p for p in players if p["id"] == pid)["slot"] != 7}
    names = {p["id"]: p["name"] for p in players}
    for pid, why in scr.items():
        log(f"  scratch: {names[pid]} ({why}){' [STARTED]' if pid in active_scr else ' [bench]'}")
    if not active_scr:
        log("no started skater is scratched; no moves"); return 0
    pm = SL.pool_means(players)
    vals, vinfo = {}, {}
    for p in players:
        vals[p["id"]], vinfo[p["id"]] = SL.value(p, pm[SL.is_goalie(p)])
    lockf = open(_log_dir() / ".lineup_check.lock", "w")
    fcntl.flock(lockf, fcntl.LOCK_EX)
    posted, diff = False, []
    for attempt in range(3):
        pl = SL.roster(s, latest)["players"]
        goalies = {p["id"] for p in pl if SL.is_goalie(p)}
        keep = {p["id"] for p in pl if p["slot"] not in (7, 8) and p["id"] not in scr and p["id"] not in goalies}
        desired, info = SL.optimize(pl, latest, sched, vals, time.time() * 1000, latest, slots, bench_n, vinfo=vinfo,
                                    extra_forced=set(scr), freeze=goalies, keep_active=keep)
        diff = [p for p in pl if p["slot"] != 8 and desired[p["id"]] != p["slot"] and not info[p["id"]]["locked"]]
        if not diff:
            break
        desc = "; ".join(f"{p['name']} {SL.SLOTNAME[p['slot']]}->{SL.SLOTNAME[desired[p['id']]]}" for p in diff)
        log(f"moves: {desc}")
        if not apply:
            log("dry-run: not posting"); break
        items = sorted([{"playerId": p["id"], "type": "LINEUP", "fromLineupSlotId": p["slot"], "toLineupSlotId": desired[p["id"]]} for p in diff],
                       key=lambda it: 0 if it["toLineupSlotId"] == 7 else 1)
        payload = {"isLeagueManager": False, "teamId": EC.TEAM, "type": "ROSTER", "scoringPeriodId": latest,
                   "executionType": "EXECUTE", "items": items}
        try:
            r = EC.post_tx(s, payload, {p["id"]: p["slot"] for p in pl})
        except EC.GuardRefused as e:
            log(str(e)); GC.notify("Fantasy hockey: skater scratch swap refused", str(e), args.notify_cmd, False, log); return 3
        log(f"POST lineup {r['status']}")
        if r["status"] in (200, 201):
            posted = True
        time.sleep(1)
    if not diff and not posted:
        log("scratched starter but no eligible bench player with a game; no moves")
        return 0
    if apply:
        pl = SL.roster(s, latest)["players"]
        now_active = {p["id"] for p in pl if p["slot"] not in (7, 8)}
        benched = [names[i] for i in active_scr if i not in now_active]
        started = [p["name"] for p in pl if p["id"] in now_active and p["id"] not in keep and p["id"] not in goalies]
        if posted and benched:
            GC.notify("Fantasy hockey: skater scratch swap",
                      f"Benched {', '.join(f'{n} ({active_scr[i]})' for i, n in ((i, names[i]) for i in active_scr) if n in benched)}; "
                      f"started {', '.join(started) or 'nobody (no eligible bench player)'}.", args.notify_cmd, False, log)
        elif not posted:
            GC.notify("Fantasy hockey: skater scratch swap failed",
                      f"Could not bench {', '.join(names[i] for i in active_scr)} before lock. Log: {_log_dir()}",
                      args.notify_cmd, False, log)
            return 1
    return 0


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--tz", default=GC.DEFAULT_TZ)
    common.add_argument("--notify-cmd", default=_notify_cmd())
    p = argparse.ArgumentParser(prog="skater_check", description="Pre-lock skater scratch check (lineup moves only).", parents=[common])
    sub = p.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("schedule", parents=[common])
    ps.add_argument("--date", default="")
    ps.add_argument("--lead-minutes", default=DEFAULT_LEADS, help="Comma list of minutes before puck drop (default 15,5)")
    g = ps.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--arm", action="store_true")
    ps.set_defaults(func=run_schedule)
    pc = sub.add_parser("check", parents=[common])
    pc.add_argument("--game-start", default="")
    g2 = pc.add_mutually_exclusive_group()
    g2.add_argument("--dry-run", action="store_true")
    g2.add_argument("--apply", action="store_true")
    pc.set_defaults(func=run_check)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    for k in ("arm", "apply"):
        setattr(args, k, bool(getattr(args, k, False)))
    log = GC._log_to(_log_dir() / f"skater_check_{datetime.now().astimezone():%Y%m%d}.log")
    try:
        if args.apply and args.func is run_check:
            # Self-heal: retry a failed scratch check before puck drop; only the last failure alerts.
            try:
                from . import heal
            except ImportError:  # flat kit layout
                import heal
            return int(heal.retry_check(run_check, args, log, GC, heal.SKATER_DELAYS) or 0)
        return int(args.func(args, log) or 0)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        log(f"FAIL: {type(e).__name__}: {e}")
        if args.arm or args.apply:
            GC.notify("Fantasy hockey: skater scratch check failed", str(e), args.notify_cmd, False, log)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
