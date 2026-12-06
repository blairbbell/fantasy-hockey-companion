"""matchup_backtest - does the H2H matchup strategy (matchup_strategy) help?

Replays every saved 9:00 AM pull day for all 12 league teams. For each team-day: margin so far this matchup
(real ESPN pointsByScoringPeriod), expected remaining points and variance of both teams (live-model lineups for
the remaining days with the same rosters), win probability, then today's lineup with weights mean + lam * sd.
Compares with the plain mean lineup:
  - expected-points cost (model points given up, the price of chasing variance)
  - actual points difference
  - matchups flipped (real final margin + both teams' actual deltas; won->lost and lost->won)
Decision: a lam is recommended only if expected cost <= 0.3% of started points, actual points not lower, and it
wins at least one more matchup than it loses. Otherwise matchup_lambda stays 0. NOTE: set_lineups
does not read matchup_lambda yet; wiring it in needs the live matchup score + opponent roster and is only worth
doing if this test ever recommends a lam. Run it weekly as a monitor.
  python -m fh_companion.matchup_backtest [--json out.json]
"""
import argparse, json, math, os, sys
from datetime import date, timedelta
from .config import CFG
HERE = KIT = str(CFG["data_dir"])
from . import nhl_stats as N, rate_model as R, matchup_strategy as MS, lineup_model as LM
from . import backtest as BT
from . import context_backtest as CB

LAMS = (0.25, 0.5, 1.0)


def week_of(spid, periods):
    for mp, sps in periods.items():
        if spid in sps: return mp
    return None


def load_meta():
    j = json.load(open(os.path.join(KIT, "pull_latest_raw.json")))
    L = j["league"]["j"]
    abbrev = {t["id"]: t["abbrev"] for t in j["pro"]["settings"]["proTeams"]}
    games = {}   # (mp, team) -> {spid: pts}, opp
    for m in L["schedule"]:
        if "away" not in m or "home" not in m: continue
        mp = m["matchupPeriodId"]
        for me, op in (("home", "away"), ("away", "home")):
            t = m[me]["teamId"]
            games[(mp, t)] = {"pts": {int(k): v for k, v in (m[me].get("pointsByScoringPeriod") or {}).items()},
                              "opp": m[op]["teamId"], "total": m[me].get("totalPoints"), "winner": m.get("winner")}
    periods = {}
    for mp in sorted({k[0] for k in games}):
        sps = set()
        for (m2, t), g in games.items():
            if m2 == mp: sps |= set(g["pts"])
        periods[mp] = sps
    return abbrev, games, periods


def sd_map(D, vals, book, abbrev):
    sds = {}
    for pid, p in D["players"].items():
        v = vals.get(pid, 0) or 0
        if BT.goalie(p): sds[pid] = MS.GOALIE_SD; continue
        npid = book.nhl_pid(abbrev.get(p["pro"]), p["name"])
        fp, info = book.value(npid) if npid else (None, {})
        sds[pid] = MS.cv_of(fp, info) * v
    return sds


def team_day(pl, sched, spid, w, t):
    res = BT.lineup(pl, sched, spid, w, t)
    if not res: return {}, {}
    return res


def started(desired, info):
    return [pid for pid, sl in desired.items() if sl != 7 and info[pid]["has"]]


def run(lo, hi, cfg, days_nhl, priors, mp):
    abbrev, games, periods = load_meta()
    week_end = {mp_: max(s) for mp_, s in periods.items() if s}
    res = {l: {"exp_cost": 0.0, "act_delta": 0.0, "start_pts": 0.0, "changed_days": 0, "deltas": {}} for l in LAMS}
    books = {}
    d = lo
    while d <= hi:
        D0, D1 = BT.load(d), BT.load(d + timedelta(days=1))
        if not D0 or not D1: d += timedelta(days=1); continue
        spid = (d - BT.SEASON0).days
        mpid = week_of(spid, periods)
        if mpid is None: d += timedelta(days=1); continue
        wk = d - timedelta(days=d.weekday())
        if wk not in books: books[wk] = R.RateBook(days_nhl, d, priors, mp)
        vals, _ = BT.values(D0, cfg, 0.15, spid)
        sds = sd_map(D0, vals, books[wk], abbrev)
        acts = {pid: BT.actual(p, D1["players"].get(pid), BT.goalie(p)) for pid, p in D0["players"].items()}
        teams = sorted({p["team"] for p in D0["players"].values() if p["team"]})
        rem = {}
        for t in teams:
            pl = [p for p in D0["players"].values() if p["team"] == t]
            m_, v_ = 0.0, 0.0
            for sp in range(spid, week_end[mpid] + 1):
                des, inf = team_day(pl, D0["sched"], sp, vals, t)
                st = started(des, inf) if des else []
                m_ += sum(vals[pid] for pid in st); v_ += sum(sds[pid] ** 2 for pid in st)
            rem[t] = (m_, v_)
        for t in teams:
            g = games.get((mpid, t))
            if not g: continue
            o = g["opp"]; go = games.get((mpid, o)) or {"pts": {}}
            so_far = sum(v for k, v in g["pts"].items() if k < spid) - sum(v for k, v in go["pts"].items() if k < spid)
            pw = MS.win_prob(so_far, rem[t][0], rem.get(o, (0, 0))[0], rem[t][1], rem.get(o, (0, 0))[1])
            pl = [p for p in D0["players"].values() if p["team"] == t]
            base_d, base_i = team_day(pl, D0["sched"], spid, vals, t)
            if not base_d: continue
            bs = started(base_d, base_i)
            act = lambda ids: sum((acts[pid][0] or 0.0) if acts[pid][1] >= 1 else 0.0 for pid in ids)
            for l in LAMS:
                lam = MS.lam_for(pw, l)
                R_ = res[l]; R_["start_pts"] += act(bs)
                key = f"{mpid}:{t}"
                R_["deltas"].setdefault(key, 0.0)
                if not lam: continue
                skip = {pid for pid, p in D0["players"].items() if BT.goalie(p)}
                w = MS.adjust(vals, sds, lam, skip)
                nd, ni = team_day(pl, D0["sched"], spid, w, t)
                ns = started(nd, ni)
                if set(ns) == set(bs): continue
                R_["changed_days"] += 1
                R_["exp_cost"] += sum(vals[pid] for pid in bs) - sum(vals[pid] for pid in ns)
                dl = act(ns) - act(bs); R_["act_delta"] += dl; R_["deltas"][key] += dl
        d += timedelta(days=1)
    for l, R_ in res.items():
        won = lost = 0
        for key, dl in R_["deltas"].items():
            mpid, t = map(int, key.split(":"))
            g = games[(mpid, t)]
            if g.get("winner") in (None, "UNDECIDED") or g.get("total") is None: continue
            go = games[(mpid, g["opp"])]
            margin = g["total"] - go["total"]
            new = margin + dl - R_["deltas"].get(f"{mpid}:{g['opp']}", 0.0)
            if margin < 0 <= new: won += 1
            if margin >= 0 > new: lost += 1
        R_["flips_won"], R_["flips_lost"] = won, lost
        R_["exp_cost"], R_["act_delta"], R_["start_pts"] = round(R_["exp_cost"], 2), round(R_["act_delta"], 2), round(R_["start_pts"], 1)
        R_["exp_cost_pct"] = round(100 * R_["exp_cost"] / R_["start_pts"], 3) if R_["start_pts"] else None
        del R_["deltas"]
    return res


def decide(res):
    best, why = None, {}
    for l, r in res.items():
        w = []
        if r["exp_cost_pct"] is None or r["exp_cost_pct"] > 0.3: w.append("expected cost > 0.3%")
        if r["act_delta"] < 0: w.append("actual points lower")
        if r["flips_won"] < r["flips_lost"]: w.append("loses more matchups than it wins")
        if r["changed_days"] == 0: w.append("never changes a lineup")
        if r["flips_won"] - r["flips_lost"] < 1: w.append("does not win any extra matchups")
        why[l] = w
        if not w and (best is None or r["flips_won"] - r["flips_lost"] > res[best]["flips_won"] - res[best]["flips_lost"]): best = l
    return best, why


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json", default="")
    a = ap.parse_args()
    days = N.load_range(date.fromisoformat(CFG["season_start"]), date.today() - timedelta(days=1), fetch=False)
    priors, mp = R.load_priors(fetch=False)
    base = dict(CFG.get("lineup_model") or {})
    cfg = LM.config({k: v for k, v in dict(base, opp_adjust=False, line_signal=False, rate_blend=0).items() if k in LM.DEFAULTS})
    lo, hi = CB.replay_days()
    res = run(lo, hi, cfg, days, priors, mp)
    for l, r in res.items(): print(f"lam {l}: {json.dumps(r)}")
    best, why = decide(res)
    live = best or 0
    print("decision:", json.dumps({"matchup_lambda": live, "why_not": why}))
    out = {"run": date.today().isoformat(), "replay": [lo.isoformat(), hi.isoformat()], "results": res, "why_not": why, "chosen": live}
    json.dump(out, open(a.json or os.path.join(HERE, f"matchup_backtest_{date.today():%Y%m%d}.json"), "w"), indent=1)
    json.dump(out, open(os.path.join(HERE, "matchup_backtest_latest.json"), "w"), indent=1)
    print("To use it, set lineup_model.matchup_lambda in config.json to the chosen value (0 = off).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
