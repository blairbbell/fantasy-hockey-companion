"""Offline backtest / replay of lineup value models against saved morning ESPN pulls.
Read-only: loads data/pull_YYYYMMDD_0900_raw.json files (or data/archive/*.json.gz), never contacts ESPN.
Keep dated pulls with `pull_espn --keep-history` and a 9:00 daily run.
  python -m fh_companion.backtest --from YYYY-MM-DD --to YYYY-MM-DD [--json out.json]
Actual points for day d = season applied total in pull d+1 minus pull d (games played that day)."""
import argparse, glob, itertools, json, math, os, re, sys
from datetime import date, timedelta
from .config import CFG
from . import lineup_model as LM, lineup_opt
from .espn_common import STAT_SEASON, STAT_LAST_YEAR, STAT_PROJ, STAT_L7

DATA = str(CFG["data_dir"]); HERE = DATA
SEASON0 = date.fromisoformat(CFG["season_start"]) - timedelta(days=1)
SLOTS = dict(CFG["lineup_slots"])
from . import player_overrides as PO  # per-player lineup overrides with expiry
OVERRIDES, _ = PO.load()
MY_TEAM = CFG["team_id"]
SEASON_DAY1 = date.fromisoformat(CFG["season_start"])
def _act(p, spid=None):
    on = SEASON_DAY1 + timedelta(days=int(spid) - 1) if spid is not None else date.today()
    return PO.action_for(p["name"], OVERRIDES, on, p)
IDS = {"season": STAT_SEASON, "last_year": STAT_LAST_YEAR, "proj": STAT_PROJ, "last7": STAT_L7, "last15": f"02{CFG['season']}"}

_cache = {}
def load(day):
    if day in _cache: return _cache[day]
    _cache[day] = _load(day); return _cache[day]

def _load(day):
    p = os.path.join(DATA, f"pull_{day:%Y%m%d}_0900_raw.json")
    a = os.path.join(DATA, "archive", f"pull_{day:%Y%m%d}_0900_raw.json.gz")  # weekly_audit keeps these
    if os.path.exists(p): j = json.load(open(p))
    elif os.path.exists(a):
        import gzip; j = json.load(gzip.open(a, "rt"))
    else: return None
    out = {}
    def add(pl, team, slot):
        st = {x["id"]: {"applied": x.get("appliedTotal"), "st": x.get("stats")} for x in pl.get("stats") or []}
        rec = out.get(pl["id"]) or {"id": pl["id"], "name": pl["fullName"], "elig": pl.get("eligibleSlots") or [],
               "pro": pl.get("proTeamId"), "inj": pl.get("injuryStatus"), "injured": bool(pl.get("injured")),
               "team": team, "slot": slot, "stats": {}}
        for k, sid in IDS.items():
            if sid in st and k not in rec["stats"]: rec["stats"][k] = st[sid]
        out[pl["id"]] = rec
    for t in j["league"]["j"]["teams"]:
        for e in t["roster"]["entries"]: add(e["playerPoolEntry"]["player"], t["id"], e["lineupSlotId"])
    for k, v in j["fa"].items():
        for x in v["j"].get("players", []): add(x["player"], 0, None)
    sched = {}
    for t in j["pro"]["settings"]["proTeams"]:
        sched[t["id"]] = {int(sp): [g["date"] for g in gs] for sp, gs in (t.get("proGamesByScoringPeriod") or {}).items()}
    return {"players": out, "sched": sched}

def goalie(p): return lineup_opt.is_goalie(p)

def actual(p0, p1, g):
    a = (p0["stats"].get("season") or {}); b = (p1["stats"].get("season") or {}) if p1 else {}
    if not b: return None, 0
    pts = (b.get("applied") or 0) - (a.get("applied") or 0)
    if g: n = LM.goalie_starts(b.get("st")) - LM.goalie_starts(a.get("st"))
    else: n = LM.gp_of(b.get("st"), False) - LM.gp_of(a.get("st"), False)
    return round(pts, 2), n

MODELS = {}
def model(name, overrides, fw=0.15):
    MODELS[name] = (LM.config(overrides), fw)
OFF = {"availability": False, "goalie_start_prob": False, "stale_proj_gap": 0}
model("current", dict(OFF, blend="legacy"))
model("current+avail+stale", dict(blend="legacy"))
model("+avail_only", dict(OFF, blend="legacy", availability=True))
model("+stale_only", dict(OFF, blend="legacy", stale_proj_gap=1.5))
model("+goalie_p_only", dict(OFF, blend="legacy", goalie_start_prob=True))
model("weighted_audit+all", {"blend": "weighted", "weights": {"season": 0.44, "last_year": 0.23, "last7": 0.11, "last15": 0.0, "proj": 0.0}})
model("weighted_audit+all+shrink0.1", {"blend": "weighted", "weights": {"season": 0.44, "last_year": 0.23, "last7": 0.11, "last15": 0.0, "proj": 0.0}, "shrink_high": 0.1})

def values(D, cfg, fw, spid):
    P = D["players"]; vals = {}; info = {}
    raw = {}
    for pid, p in P.items():
        g = goalie(p)
        v, i = LM.player_value(p["stats"], g, p["inj"], p["injured"], dict(cfg, shrink_high=0), fw, "last15",
                               effective_value=lineup_opt.effective_value)
        raw[pid] = (i["base"], g)
    pm = {g: LM.pool_mean(b for b, gg in raw.values() if gg == g) for g in (True, False)}
    for pid, p in P.items():
        g = goalie(p)
        v, i = LM.player_value(p["stats"], g, p["inj"], p["injured"], cfg, fw, "last15", pool_mean=pm[g],
                               force_start=_act(p) == "force_start" and p["team"] == MY_TEAM,
                               effective_value=lineup_opt.effective_value)
        if g and cfg.get("goalie_start_prob"):
            tg = team_gp(D, p["pro"], spid); b2b = bool(D["sched"].get(p["pro"], {}).get(spid - 1))
            v = round(v * LM.goalie_start_prob(i["starts"], tg, b2b, cfg), 3)
        vals[pid] = v; info[pid] = i
    return vals, info

def team_gp(D, pro, spid): return sum(1 for sp, gs in D["sched"].get(pro, {}).items() if sp < spid and gs)

def pearson(xs, ys):
    n = len(xs)
    if n < 3: return None
    mx, my = sum(xs)/n, sum(ys)/n
    sx = math.sqrt(sum((x-mx)**2 for x in xs)); sy = math.sqrt(sum((y-my)**2 for y in ys))
    return round(sum((x-mx)*(y-my) for x, y in zip(xs, ys))/(sx*sy), 4) if sx and sy else None

def lineup(players, sched, spid, w, team):
    mov = [p for p in players if p["slot"] not in (8, None)]
    info = {}
    for p in mov:
        has = bool(sched.get(p["pro"], {}).get(spid))
        act = _act(p, spid)
        forced = team == MY_TEAM and ((act == "force_bench") or (LM.availability(p["inj"], p["injured"], 99, True, LM.config())[0] == 0)) and act != "force_start"
        info[p["id"]] = dict(has=has, locked=False, forced=forced, w=(w.get(p["id"], 0) if has else 0.0))
    if not mov: return {}
    return lineup_opt.assign(mov, info, SLOTS, CFG["bench_slots"]), info

def run(days, model_names, teams="all", replay=True):
    res = {m: {"pairs_played": [], "pairs_team": [], "g_pairs": [], "bench": {}, "start_pts": {}, "best_pts": {}} for m in model_names}
    for d in days:
        D0, D1 = load(d), load(d + timedelta(days=1))
        if not D0 or not D1: continue
        spid = (d - SEASON0).days
        acts = {}
        for pid, p in D0["players"].items():
            a, n = actual(p, D1["players"].get(pid), goalie(p)); acts[pid] = (a, n)
        for m in model_names:
            cfg, fw = MODELS[m]; vals, _ = values(D0, cfg, fw, spid); R = res[m]
            for pid, p in D0["players"].items():
                a, n = acts[pid]
                if a is None: continue
                has = bool(D0["sched"].get(p["pro"], {}).get(spid))
                if not has: continue
                if goalie(p): R["g_pairs"].append((vals[pid], a if n >= 1 else 0.0)); continue
                if n >= 1: R["pairs_played"].append((vals[pid], a))
                R["pairs_team"].append((vals[pid], a if n >= 1 else 0.0))
            tids = sorted({p["team"] for p in D0["players"].values() if p["team"]}) if replay else []
            for t in tids:
                if teams != "all" and t != teams: continue
                pl = [p for p in D0["players"].values() if p["team"] == t]
                desired, info = lineup(pl, D0["sched"], spid, vals, t)
                act = {p["id"]: (acts[p["id"]][0] or 0.0) if acts[p["id"]][1] >= 1 else 0.0 for p in pl}
                got = sum(act[pid] for pid, sl in desired.items() if sl != 7 and info[pid]["has"])
                best_desired, binfo = lineup(pl, D0["sched"], spid, {pid: max(a, 0) + 1e-3 for pid, a in act.items()}, t)
                best = sum(act[pid] for pid, sl in best_desired.items() if sl != 7 and binfo[pid]["has"])
                R["bench"].setdefault(t, 0.0); R["start_pts"].setdefault(t, 0.0); R["best_pts"].setdefault(t, 0.0)
                R["bench"][t] += best - got; R["start_pts"][t] += got; R["best_pts"][t] += best
    out = {}
    for m, R in res.items():
        xs, ys = zip(*R["pairs_played"]) if R["pairs_played"] else ((), ())
        tx, ty = zip(*R["pairs_team"]) if R["pairs_team"] else ((), ())
        gx, gy = zip(*R["g_pairs"]) if R["g_pairs"] else ((), ())
        out[m] = {"r_played": pearson(xs, ys), "n_played": len(xs), "r_team_game": pearson(tx, ty), "n_team_game": len(tx),
                  "r_goalie": pearson(gx, gy), "n_goalie": len(gx),
                  "my_bench_lost": round(R["bench"].get(MY_TEAM, 0), 1), "my_started": round(R["start_pts"].get(MY_TEAM, 0), 1),
                  "my_best": round(R["best_pts"].get(MY_TEAM, 0), 1),
                  "league_bench_lost": round(sum(R["bench"].values()), 1), "league_started": round(sum(R["start_pts"].values()), 1)}
    return out

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--from", dest="lo", required=True); ap.add_argument("--to", dest="hi", required=True)
    ap.add_argument("--json", default=""); ap.add_argument("--grid", action="store_true")
    a = ap.parse_args()
    lo, hi = date.fromisoformat(a.lo), date.fromisoformat(a.hi)
    days = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    if a.grid:
        cut = len(days) // 2; train, test = days[:cut], days[cut:]
        grid = []
        for ws, ly, l7, l15, pj, sh in itertools.product((0.3, 0.44, 0.55), (0.15, 0.23, 0.3), (0, 0.11), (0, 0.17, 0.25), (0, 0.05, 0.15), (0, 0.1, 0.2)):
            nm = f"w s{ws} ly{ly} l7{l7} l15{l15} p{pj} sh{sh}"
            model(nm, {"blend": "weighted", "weights": {"season": ws, "last_year": ly, "last7": l7, "last15": l15, "proj": pj}, "shrink_high": sh})
            grid.append(nm)
        for nm in ("current", "current+avail+stale"): grid.append(nm)
        tr = run(train, grid, replay=False)
        ranked = sorted((k for k in grid if k.startswith("w ")), key=lambda k: -(tr[k]["r_played"] or 0))
        top = ranked[:5]
        te = run(test, top + ["current", "current+avail+stale"], replay=False)
        print(json.dumps({"train_current": tr["current"]["r_played"], "train_current_avail": tr["current+avail+stale"]["r_played"],
                          "train_top": [(k, tr[k]["r_played"], tr[k]["r_team_game"]) for k in top],
                          "test": {k: (te[k]["r_played"], te[k]["r_team_game"], te[k]["r_goalie"], te[k]["n_played"]) for k in te}}, indent=1))
        sys.exit(0)
    out = run(days, list(MODELS))
    print(json.dumps(out, indent=1))
    if a.json: json.dump(out, open(a.json, "w"), indent=1)
