"""pickup_planner - schedule-aware weekly add/drop plan. SUGGESTIONS ONLY.

Never adds, drops, claims or trades: no write helper is imported and nothing is sent to ESPN. Uses the same
values, drop protection and rest-of-season gate as pickup_digest, then searches a SEQUENCE of moves across the
rest of the matchup week (today..Sunday): each move is (add A, drop D, from day K). A free agent on waivers can start
no earlier than tomorrow. Moves are chosen greedily by extra expected started points (re-simulating the daily
lineups for every day of the week, light/heavy NHL nights included), each must add >= 1.0 point this week, must not
lose points over the next 14 days, and the add's rest-of-season projection must beat the drop's (the digest gate).
At most `adds left` (max 4 per week) moves. Players added earlier in the plan can be streamed out later.
  python -m fh_companion.pickup_planner [--dry-run] [--midweek]
--midweek (e.g. a Thursday cron): re-plans and alerts (FH_NOTIFY_CMD) only if the plan changed materially versus the last saved plan
(different moves and >= 3 points of expected gain). The Monday digest (pickup_digest) includes the plan itself.
"""
from __future__ import annotations

import argparse, json, os, shlex, subprocess, sys
from datetime import date, timedelta
from pathlib import Path

from .config import CFG
from . import lineup_model as LM, lineup_opt
from . import pickup_digest as PD

DATA = Path(CFG["data_dir"])

DAYNAME = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MIN_GAIN, MATERIAL = 1.0, 3.0
from . import player_overrides as PO  # per-player lineup overrides with expiry
OVERRIDES = PD.OVERRIDES
STATE = DATA / "logs" / "pickup_plan_latest.json"


def day_points(players, vals, sched, sp, slots, cfg):
    """(expected started points, started games) for one day's roster."""
    mov = [p for p in players if p["slot"] != 8]
    info = {}
    for p in mov:
        has = bool(sched.get(p["pro"], {}).get(sp))
        v, i = vals[p["id"]]
        act = PO.action_for(p["name"], OVERRIDES, PD.SEASON_DAY1 + timedelta(days=int(sp) - 1), p)
        forced = ((act == "force_bench") or p["inj"] in PD.NO_START or p["injured"]) and act != "force_start"
        info[p["id"]] = dict(has=has, locked=False, forced=forced, w=round(v * PD.goalie_p(p, i, sched, sp, cfg), 3) if has else 0.0)
    desired = lineup_opt.assign(mov, info, slots, 6)
    st = [pid for pid, sl in desired.items() if sl != 7 and info[pid]["has"] and not info[pid]["forced"]]
    return sum(info[pid]["w"] for pid in st), len(st)


def roster_on(roster, moves, sp):
    r = list(roster)
    for m in moves:
        if sp >= m["spid"]:
            r = [p for p in r if p["id"] != m["drop_p"]["id"]] + [m["add_p"]]
    return r


def simulate(roster, moves, vals, sched, spids, slots, cfg):
    return [day_points(roster_on(roster, moves, sp), vals, sched, sp, slots, cfg) for sp in spids]


def plan(data, cfg, today: date, n_fa=25, max_moves=None):
    """Returns dict(spids, adds_left, moves[...], base_pts, plan_pts, base_games, plan_games)."""
    spids = [PD.spid_of(today + timedelta(days=i)) for i in range(7 - today.weekday())]
    adds_left = max(PD.ADDS_MAX - data["adds_used"], 0)
    k = min(adds_left, max_moves if max_moves is not None else adds_left)
    roster, fa, sched, slots = data["roster"], data["fa"], data["sched"], data["slots"]
    cfg = LM.config(dict({kk: v for kk, v in cfg.items() if kk in LM.DEFAULTS}, low_gp_mult=1.0))
    vals = PD.values(roster + fa, cfg)
    hvals = PD.values(roster + fa, cfg, healthy=True)
    ros = PD.ros_points(roster + fa, hvals, sched, spids[0], cfg)
    rank0, prot0 = PD.ros_rank(roster, ros), PD.protection(roster, ros)
    games = lambda p, frm=0: sum(1 for sp in spids if sp >= frm and sched.get(p["pro"], {}).get(sp))
    pool = [p for p in fa if p["inj"] not in PD.NO_START and not p["injured"] and games(p)]
    pool = sorted(pool, key=lambda p: -vals[p["id"]][0] * games(p))[:n_fa]
    long = [PD.spid_of(today + timedelta(days=i)) for i in range(PD.LONG_DAYS)]
    cur = simulate(roster, [], vals, sched, spids, slots, cfg)
    base_pts, base_games = sum(x[0] for x in cur), sum(x[1] for x in cur)
    moves = []
    while len(moves) < k:
        final = roster_on(roster, moves, spids[-1])
        added = {m["add_p"]["id"]: m["spid"] for m in moves}
        prot = PD.protection(final, ros)
        ok = [p for p in final if p["slot"] != 8 and not prot[p["id"]] and p["inj"] not in PD.NO_START and not p["injured"]]
        sk = sorted([p for p in ok if not lineup_opt.is_goalie(p)], key=lambda p: vals[p["id"]][0])[:PD.DROP_POOL]
        gl = sorted([p for p in ok if lineup_opt.is_goalie(p)], key=lambda p: vals[p["id"]][0])
        drops = sk + (gl[:1] if sum(1 for p in final if lineup_opt.is_goalie(p)) >= 3 else [])
        cands = []
        for a in pool:
            if a["id"] in added or any(a["id"] == m["drop_p"]["id"] for m in moves): continue
            first = spids[0] + (1 if a.get("status") == "WAIVERS" else 0)
            for d in drops:
                if ros[a["id"]] - ros[d["id"]] <= 0: continue
                lo = max(first, added.get(d["id"], spids[0] - 1) + 1)
                for sp in [s for s in spids if s >= lo and sched.get(a["pro"], {}).get(s)]:
                    m = {"add_p": a, "drop_p": d, "spid": sp}
                    i0 = spids.index(sp)
                    new = [day_points(roster_on(roster, moves + [m], s), vals, sched, s, slots, cfg) for s in spids[i0:]]
                    gain = sum(x[0] for x in new) - sum(x[0] for x in cur[i0:])
                    if gain >= MIN_GAIN: cands.append((round(gain, 2), m, new, i0))
        cands.sort(key=lambda c: -c[0])
        pick = None
        for gain, m, new, i0 in cands[:6]:
            lp_new = sum(x[0] for x in simulate(roster, moves + [m], vals, sched, long, slots, cfg))
            lp_old = sum(x[0] for x in simulate(roster, moves, vals, sched, long, slots, cfg))
            if lp_new - lp_old >= 0.5: pick = (gain, m, new, i0); break
        if not pick: break
        gain, m, new, i0 = pick
        g_before = sum(x[1] for x in cur[i0:])
        cur = cur[:i0] + new
        m.update(gain=gain, games=sum(x[1] for x in new) - g_before)
        moves.append(m)
    out = []
    for n, m in enumerate(moves, 1):
        a, d = m["add_p"], m["drop_p"]
        dd = PD.SEASON_DAY1 + timedelta(days=m["spid"] - 1)
        out.append({"n": n, "day": DAYNAME[dd.weekday()], "date": dd.isoformat(), "spid": m["spid"],
                    "add": a["name"], "add_id": a["id"], "add_team": data["abbrev"].get(a["pro"]),
                    "add_pos": "/".join(nm for i, nm in PD.POS if i in a["elig"]), "add_games": games(a, m["spid"]),
                    "waivers": a.get("status") == "WAIVERS", "drop": d["name"], "drop_id": d["id"],
                    "gain": round(m["gain"], 1), "extra_games": m["games"], "ros_gain": round(ros[a["id"]] - ros[d["id"]], 1),
                    "drop_own": d.get("own"), "drop_rank": rank0.get(d["id"]) or PD.ros_rank(roster_on(roster, moves, spids[-1]), ros).get(d["id"]),
                    "roster_size": len(roster)})
    return {"spids": spids, "adds_left": adds_left, "moves": out, "base_pts": round(base_pts, 1),
            "plan_pts": round(sum(x[0] for x in cur), 1), "base_games": base_games, "plan_games": sum(x[1] for x in cur)}


def message(p, today, title="Week plan"):
    if p["adds_left"] <= 0: return "No adds left this week, so no pickup plan."
    if not p["moves"]:
        return f"{title}: no add/drop beats your roster by 1+ point this week ({p['adds_left']} adds left). Nothing to do."
    gain = round(p["plan_pts"] - p["base_pts"], 1); gg = p["plan_games"] - p["base_games"]
    lines = [f"{title} from {today:%a %b} {today.day}: {p['adds_left']} adds left. Expected vs no moves: +{gain} pts, "
             f"{gg:+d} started games. Suggestions only; nothing was added or dropped."]
    for s in p["moves"]:
        w = " (waivers)" if s["waivers"] else ""
        own = s.get("drop_own")
        owns = "?" if own is None else f"{own:.1f}%"
        lines.append(f"{s['n']}. {s['day']}: add {s['add']} ({s['add_team']} {s['add_pos']}, {s['add_games']} games){w} / drop {s['drop']} "
                     f"({owns} owned, #{s['drop_rank']} of {s['roster_size']} rest of season): +{s['gain']} pts this week, "
                     f"{s['extra_games']:+d} games, +{s['ros_gain']} rest of season")
    return "\n".join(lines)


def material(new, old):
    """True when the new plan is worth a midweek ping versus the last saved plan."""
    if not new["moves"] or new["adds_left"] <= 0: return False
    gain = new["plan_pts"] - new["base_pts"]
    if gain < MATERIAL: return False
    key = lambda p: [(m["add_id"], m["drop_id"]) for m in (p or {}).get("moves", [])]
    return key(new) != key(old)


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--midweek", action="store_true")
    ap.add_argument("--pull", default=str(DATA / "pull_latest_raw.json"))
    a = ap.parse_args(argv)
    today = date.today()
    pull = Path(a.pull)
    if not a.dry_run and (not pull.exists() or date.fromtimestamp(pull.stat().st_mtime) != today):
        subprocess.run([sys.executable, "-m", "fh_companion.pull_espn"], timeout=900, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)   # read-only GETs
    data = PD.parse(json.loads(pull.read_text()))
    cfg = LM.config(CFG.get("lineup_model") or {})
    p = plan(data, cfg, today)
    old = json.loads(STATE.read_text()) if STATE.exists() else None
    msg = message(p, today, "Midweek pickup update" if a.midweek else "Week plan")
    print(msg)
    rec = dict(p, date=today.isoformat(), message=msg)
    if a.dry_run: return 0
    STATE.parent.mkdir(parents=True, exist_ok=True)
    if a.midweek:
        if material(p, old) and PD.NOTIFY:
            subprocess.run(shlex.split(PD.NOTIFY) + ["Fantasy hockey: midweek pickups", msg], timeout=60, check=False)
            from . import approvals as AP   # records approvals only; never transacts
            AP.offer("midweek", p["moves"])
            tmp = STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(rec, indent=1)); tmp.replace(STATE)
        else:
            print("midweek: no material change; no alert")
    else:
        tmp = STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(rec, indent=1)); tmp.replace(STATE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
