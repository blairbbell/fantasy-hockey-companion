"""pickup_digest - Monday free-agent pickup suggestions. SUGGESTIONS ONLY.

This script never adds, drops, claims or trades: it imports no write helper and sends nothing to ESPN.
It reads the morning pull (data/pull_latest_raw.json; refreshed with the read-only pull_espn if it is not from
today), values every player with the live lineup model, and simulates this team's daily lineups for the rest of
the matchup week (today..Sunday) with each add/drop swap. Expected weekly gain = started points with the swap
minus started points without it. Up to `adds left this week` (max 4) non-overlapping swaps are listed, numbered,
in ONE alert (FH_NOTIFY_CMD; printed either way). The list is also saved to data/logs/pickup_digest_latest.json so a number can be
matched to the exact players. Drops come only from the four lowest-value healthy skaters (plus the weakest goalie
when three are rostered), and a swap must also gain over the next 14 days, so a better player is never dropped for
one schedule-heavy week. Injured players (stash) and names in config never_drop / force_start are never suggested.
  python -m fh_companion.pickup_digest [--dry-run] [--top N]
Example cron (Monday 9:35, after the 9:00 run):  35 9 * * 1 cd /path/to/app && python3 -m fh_companion.pickup_digest
"""
from __future__ import annotations

import argparse, json, os, shlex, subprocess, sys
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import CFG
from . import lineup_model as LM, lineup_opt
from .espn_common import STAT_SEASON, STAT_LAST_YEAR, STAT_PROJ, STAT_L7

DATA = Path(CFG["data_dir"])
TEAM, SEASON_DAY1 = CFG["team_id"], date.fromisoformat(CFG["season_start"])
ADDS_MAX = int(CFG["adds_limit"]) if CFG.get("adds_limit") is not None else 4
NEVER_START, FORCE_START = set(CFG["never_start"]), set(CFG["force_start"])
NEVER_DROP = set(CFG.get("never_drop") or []) | FORCE_START
DROP_POOL = 4          # lowest-value healthy skaters considered as drops
LONG_DAYS = 14         # a swap must also gain over the next two weeks
IDS = {"season": STAT_SEASON, "last_year": STAT_LAST_YEAR, "proj": STAT_PROJ, "last7": STAT_L7, "last15": f"02{CFG['season']}"}
SLOTS = CFG["lineup_slots"]
NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION"}
NOTIFY = os.environ.get("FH_NOTIFY_CMD", "")
POS = [(0, "C"), (1, "LW"), (2, "RW"), (4, "D"), (5, "G")]


def spid_of(d): return (d - SEASON_DAY1).days + 1


def parse(j):
    """Pure: roster + free agents + schedule + adds used from a raw pull."""
    L = j["league"]["j"]
    def rec(ppe, slot, team):
        p = ppe["player"]
        st = {x["id"]: {"applied": x.get("appliedTotal"), "st": x.get("stats")} for x in p.get("stats") or []}
        return {"id": p["id"], "name": p["fullName"], "elig": p.get("eligibleSlots") or [], "pro": p.get("proTeamId"),
                "inj": p.get("injuryStatus"), "injured": bool(p.get("injured")), "slot": slot, "team": team,
                "status": ppe.get("status"), "stats": {k: st[s] for k, s in IDS.items() if s in st}}
    me = next(t for t in L["teams"] if t["id"] == TEAM)
    roster = [rec(e["playerPoolEntry"], e["lineupSlotId"], TEAM) for e in me["roster"]["entries"]]
    fa = {}
    for v in j["fa"].values():
        for x in v["j"].get("players", []):
            if x.get("onTeamId") in (0, None) and x.get("status") in ("FREEAGENT", "WAIVERS"):
                fa.setdefault(x["player"]["id"], rec(x, 7, TEAM))
    sched = {t["id"]: {int(sp): gs for sp, gs in (t.get("proGamesByScoringPeriod") or {}).items()}
             for t in j["pro"]["settings"]["proTeams"]}
    abbrev = {t["id"]: t["abbrev"] for t in j["pro"]["settings"]["proTeams"]}
    cur = L["status"]["currentMatchupPeriod"]
    used = int((me.get("transactionCounter", {}).get("matchupAcquisitionTotals") or {}).get(str(cur), 0))
    slots = {int(k): v for k, v in L["settings"]["rosterSettings"]["lineupSlotCounts"].items() if int(k) not in (7, 8) and v > 0} or SLOTS
    return {"roster": roster, "fa": list(fa.values()), "sched": sched, "abbrev": abbrev, "adds_used": used,
            "latest": L["status"]["latestScoringPeriod"], "slots": slots}


def values(players, cfg, fw=0.15):
    out = {}
    for p in players:
        g = lineup_opt.is_goalie(p)
        v, i = LM.player_value(p["stats"], g, p["inj"], p["injured"], cfg, fw, "last15",
                               force_start=p["name"] in FORCE_START and p["team"] == TEAM, effective_value=lineup_opt.effective_value)
        out[p["id"]] = (v, i)
    return out


def goalie_p(p, info, sched, spid, cfg):
    if not lineup_opt.is_goalie(p): return 1.0
    tg = sum(1 for sp, gs in sched.get(p["pro"], {}).items() if sp < spid and gs)
    return LM.goalie_start_prob(info.get("starts") or 0, tg, bool(sched.get(p["pro"], {}).get(spid - 1)), cfg)


def week_points(players, vals, sched, spids, slots, cfg):
    """Expected started points over spids (players in IR slots excluded; never_start/unavailable players sit)."""
    tot = 0.0
    mov = [p for p in players if p["slot"] != 8]
    for sp in spids:
        info = {}
        for p in mov:
            has = bool(sched.get(p["pro"], {}).get(sp))
            v, i = vals[p["id"]]
            forced = ((p["name"] in NEVER_START) or p["inj"] in NO_START or p["injured"]) and p["name"] not in FORCE_START
            info[p["id"]] = dict(has=has, locked=False, forced=forced, w=round(v * goalie_p(p, i, sched, sp, cfg), 3) if has else 0.0)
        desired = lineup_opt.assign(mov, info, slots, 6)
        tot += sum(info[pid]["w"] for pid, sl in desired.items() if sl != 7 and info[pid]["has"] and not info[pid]["forced"])
    return tot


def suggest(data, cfg, today: date, top=None, n_fa=40):
    spids = [spid_of(today + timedelta(days=i)) for i in range(7 - today.weekday())]   # today..Sunday
    adds_left = max(ADDS_MAX - data["adds_used"], 0)
    k = min(top or adds_left, adds_left)
    if k <= 0: return spids, adds_left, []
    roster, fa, sched, slots = data["roster"], data["fa"], data["sched"], data["slots"]
    # Roster decisions use talent value: no few-games-lately discount (it would flag a star just back from injury)
    cfg = LM.config(dict({k: v for k, v in cfg.items() if k in LM.DEFAULTS}, low_gp_mult=1.0))
    vals = values(roster + fa, cfg)
    games = lambda p: sum(1 for sp in spids if sched.get(p["pro"], {}).get(sp))
    fa = [p for p in fa if p["inj"] not in NO_START and not p["injured"] and games(p)]
    fa = sorted(fa, key=lambda p: -vals[p["id"]][0] * games(p))[:n_fa]
    ok = [p for p in roster if p["slot"] != 8 and p["name"] not in NEVER_DROP and p["inj"] not in NO_START and not p["injured"]]
    # Only the weakest players are drop candidates (never trade a better player for one schedule-heavy week):
    # the DROP_POOL lowest-value skaters, plus the lowest goalie when three or more goalies are rostered.
    sk = sorted([p for p in ok if not lineup_opt.is_goalie(p)], key=lambda p: vals[p["id"]][0])[:DROP_POOL]
    gl = sorted([p for p in ok if lineup_opt.is_goalie(p)], key=lambda p: vals[p["id"]][0])
    drops = sk + (gl[:1] if sum(1 for p in roster if lineup_opt.is_goalie(p)) >= 3 else [])
    long = [spid_of(today + timedelta(days=i)) for i in range(LONG_DAYS)]
    base = week_points(roster, vals, sched, spids, slots, cfg)
    base_long = week_points(roster, vals, sched, long, slots, cfg)
    pairs = []
    for a in fa:
        for d in drops:
            new = [p for p in roster if p["id"] != d["id"]] + [a]
            gain = week_points(new, vals, sched, spids, slots, cfg) - base
            if gain < 1.0: continue
            if week_points(new, vals, sched, long, slots, cfg) - base_long < 0.5: continue   # must also help over 2 weeks
            pairs.append((round(gain, 1), a, d))
    pairs.sort(key=lambda x: -x[0])
    out, used_a, used_d = [], set(), set()
    for gain, a, d in pairs:
        if a["id"] in used_a or d["id"] in used_d: continue
        out.append({"n": len(out) + 1, "add": a["name"], "add_id": a["id"], "add_team": data["abbrev"].get(a["pro"]),
                    "add_pos": "/".join(n for i, n in POS if i in a["elig"]), "add_games": games(a),
                    "waivers": a.get("status") == "WAIVERS",
                    "drop": d["name"], "drop_id": d["id"], "gain": gain})
        used_a.add(a["id"]); used_d.add(d["id"])
        if len(out) >= k: break
    return spids, adds_left, out


def message(sug, adds_left, today):
    if adds_left <= 0:
        return "No adds left this week, so no pickup suggestions."
    if not sug:
        return f"No pickup beats your roster by 1+ point this week ({adds_left} adds left). Nothing to do."
    lines = [f"Week of {today:%b} {today.day}: {adds_left} adds left. Suggestions only; nothing was added or dropped."]
    for s in sug:
        w = " (waivers)" if s["waivers"] else ""
        lines.append(f"{s['n']}. Add {s['add']} ({s['add_team']} {s['add_pos']}, {s['add_games']} games){w} / drop {s['drop']}: +{s['gain']} pts this week")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--pull", default=str(DATA / "pull_latest_raw.json"))
    a = ap.parse_args(argv)
    today = date.today()
    pull = Path(a.pull)
    if not a.dry_run and (not pull.exists() or date.fromtimestamp(pull.stat().st_mtime) != today):
        subprocess.run([sys.executable, "-m", "fh_companion.pull_espn"], timeout=900, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)   # read-only GETs
    data = parse(json.loads(pull.read_text()))
    cfg = LM.config(CFG.get("lineup_model") or {})
    spids, left, sug = suggest(data, cfg, today, a.top or None)
    msg = message(sug, left, today)
    rec = {"date": today.isoformat(), "spids": spids, "adds_used": data["adds_used"], "adds_left": left, "suggestions": sug, "message": msg}
    (DATA / "logs").mkdir(parents=True, exist_ok=True)
    if not a.dry_run:
        for name in (f"pickup_digest_{today:%Y%m%d}.json", "pickup_digest_latest.json"):
            tmp = DATA / "logs" / (name + ".tmp"); tmp.write_text(json.dumps(rec, indent=1)); tmp.replace(DATA / "logs" / name)
    print(msg)
    if not a.dry_run and NOTIFY:
        subprocess.run(shlex.split(NOTIFY) + ["Fantasy hockey: Monday pickups", msg], timeout=60, check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
