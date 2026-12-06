"""context_backtest.py - does the opponent/back-to-back and line-role context beat the live model?

Read-only and offline except for warming the NHL stats cache (public API). Two tiers:

 A. Season signal test (NHL game logs, every skater game / goalie start this season). Prediction = player's
    season-to-date league points per game (shrunk to the position mean); adjusted = prediction x context
    multiplier. Parameters are fitted on the first 60% of days and scored on the last 40%: mean squared error
    and "close-call points" (adjacent pairs of skaters with baselines within 0.25 FP/G each day: total actual
    points of the one each method would start).
    Line roles use each player's last-game role (PP1 = top-5 PP time, top-6 F / top-4 D by even-strength time)
    as a stand-in for the morning Daily Faceoff lines, which have no public history.
 B. Lineup replay (saved 9:00 AM ESPN pulls, fh_companion.backtest): bench points lost for your team and the whole
    league with your live model (config lineup_model + form_weight) vs live + each context feature.

A feature set (opp, line, opp+line) passes tier A when every part has lower test MSE, lowers MSE on at least
half of the test days, and gains at least as many close-call points as a control that shuffles the same
multipliers among players; it passes tier B with fewer league bench points lost and this team's bench points
lost not higher. The passing set with the fewest league bench points lost goes live; the rest stay off.
  python -m fh_companion.context_backtest [--json out.json]
Copy the printed "params" and "live_flags" into your config's lineup_model object to use them.
"""
import argparse, gzip, itertools, json, os, sys
from datetime import date, timedelta
from .config import CFG
from . import nhl_stats as N, context_model as CM, lineup_model as LM
from . import backtest as BT

KIT = HERE = str(CFG["data_dir"])
SEASON_START = date.fromisoformat(CFG["season_start"])


# ------------------------------------------------------------------ tier A
def build_rows(days, start_eval=None, min_gp=5, prior=5):
    """Feature rows for every skater game and goalie start on/after start_eval."""
    start_eval = start_eval or (min(days) + timedelta(days=21) if days else date.today())
    sk_rows, g_rows = [], []
    hist_s, hist_g = {}, {}                 # pid -> [sum fp, n]
    played = {}                             # team -> set(dates)
    order = sorted(days)
    for d in order:
        for t in days[d]["teams"]: played.setdefault(t["team"], set()).add(d)
    pos_mean = {"F": 2.0, "D": 1.8, "G": 3.0}
    for d in order:
        day = days[d]
        if d >= start_eval:
            rates, lg = N.team_rates(days, d)
            base, last = CM.role_history({k: v for k, v in days.items() if k >= d - timedelta(days=45)}, d)
            y = d - timedelta(days=1)
            for r in day["skaters"]:
                h = hist_s.get(r["pid"])
                if not h or h[1] < min_gp or r["opp"] not in rates: continue
                pk = "D" if r["pos"] == "D" else "F"
                b = (h[0] + pos_mean[pk] * prior) / (h[1] + prior)
                sk_rows.append({"d": d, "b": b, "y": N.skater_fp(r), "ga": rates[r["opp"]]["ga"] / lg["ga"] - 1,
                                "sa": rates[r["opp"]]["sa"] / lg["sa"] - 1, "sb2b": y in played.get(r["team"], ()),
                                "ob2b": y in played.get(r["opp"], ()), "now": last.get(r["pid"]), "base": base.get(r["pid"])})
            for r in day["goalies"]:
                h = hist_g.get(r["pid"])
                if not r["gs"] or not h or h[1] < 3 or r["opp"] not in rates: continue
                b = (h[0] + pos_mean["G"] * prior) / (h[1] + prior)
                g_rows.append({"d": d, "b": b, "y": N.goalie_fp(r), "gf": rates[r["opp"]]["gf"] / lg["gf"] - 1,
                               "sf": rates[r["opp"]]["sf"] / lg["sf"] - 1, "ob2b": y in played.get(r["opp"], ())})
        for r in day["skaters"]:
            h = hist_s.setdefault(r["pid"], [0.0, 0]); h[0] += N.skater_fp(r); h[1] += 1
        for r in day["goalies"]:
            if r["gs"]:
                h = hist_g.setdefault(r["pid"], [0.0, 0]); h[0] += N.goalie_fp(r); h[1] += 1
    return sk_rows, g_rows


def sk_mult(r, cfg):
    m = 1.0
    if cfg.get("opp_adjust"):
        m = 1 + cfg["opp_k_ga"] * r["ga"] + cfg["opp_k_sa"] * r["sa"] - (cfg["b2b_self"] if r["sb2b"] else 0) \
            + (cfg["b2b_opp"] if r["ob2b"] else 0)
        m = min(max(m, cfg["ctx_mult_min"]), cfg["ctx_mult_max"])
    return m * CM.role_mult(r["now"], r["base"], cfg)


def g_mult(r, cfg):
    if not cfg.get("opp_adjust"): return 1.0
    m = 1 + cfg["opp_k_gf_goalie"] * r["gf"] + cfg["opp_k_sf_goalie"] * r["sf"] + (cfg["b2b_opp"] if r["ob2b"] else 0)
    return min(max(m, cfg["ctx_mult_min"]), cfg["ctx_mult_max"])


def _close_gain(rows, m):
    """Close calls: adjacent baselines within 0.25 FP/G on the same day; points of the adjusted pick minus
    the baseline pick (only pairs where they disagree count)."""
    byday = {}
    for r, x in zip(rows, m): byday.setdefault(r["d"], []).append((r, x))
    pairs = gain = 0
    for d, rs in byday.items():
        rs = sorted(rs, key=lambda t: t[0]["b"])
        for (a, ma), (b, mb) in zip(rs[0::2], rs[1::2]):
            if b["b"] - a["b"] > 0.25: continue
            pairs += 1
            if a["b"] * ma > b["b"] * mb: gain += a["y"] - b["y"]
    return pairs, gain


def score(rows, mult, cfg, seed=7):
    """MSE (live vs context), share of days the context lowers MSE, and close-call points vs a control that
    shuffles the same multipliers across players within each day (same spread, no information)."""
    import random
    if not rows: return {"n": 0}
    m = [mult(r, cfg) for r in rows]
    se0 = se1 = 0.0; dd = {}
    for r, x in zip(rows, m):
        e0 = (r["b"] - r["y"]) ** 2; e1 = (r["b"] * x - r["y"]) ** 2
        se0 += e0; se1 += e1
        a = dd.setdefault(r["d"], [0.0, 0.0]); a[0] += e0; a[1] += e1
    pairs, gain = _close_gain(rows, m)
    rnd = random.Random(seed); idx = {}
    for i, r in enumerate(rows): idx.setdefault(r["d"], []).append(i)
    ctrl = list(m)
    for d, ii in idx.items():
        vals = [m[i] for i in ii]; rnd.shuffle(vals)
        for i, v in zip(ii, vals): ctrl[i] = v
    _, cgain = _close_gain(rows, ctrl)
    n = len(rows)
    days_better = sum(1 for a in dd.values() if a[1] < a[0]); days_diff = sum(1 for a in dd.values() if a[1] != a[0])
    return {"n": n, "mse_live": round(se0 / n, 4), "mse_ctx": round(se1 / n, 4),
            "day_win_rate": round(days_better / days_diff, 3) if days_diff else None,
            "close_pairs": pairs, "close_gain_pts": round(gain, 1), "control_gain_pts": round(cgain, 1),
            "close_gain_vs_control_per_100": round(100 * (gain - cgain) / pairs, 2) if pairs else 0.0}


def fit(rows, mult, grid, base_cfg):
    best = None
    for over in grid:
        cfg = dict(base_cfg, **over)
        se = sum((r["b"] * mult(r, cfg) - r["y"]) ** 2 for r in rows)
        if best is None or se < best[0]: best = (se, over)
    return best[1]


def split(rows, frac=0.6):
    ds = sorted({r["d"] for r in rows}); cut = ds[int(len(ds) * frac)]
    return [r for r in rows if r["d"] < cut], [r for r in rows if r["d"] >= cut], cut


OPP_GRID = [dict(opp_adjust=True, opp_k_ga=a, opp_k_sa=b, b2b_self=c, b2b_opp=e)
            for a, b, c, e in itertools.product((0, .1, .2, .3, .45, .6), (0, .1, .2, .35, .5), (0, .03, .06, .1), (0, .03, .06))]
G_GRID = [dict(opp_adjust=True, opp_k_gf_goalie=a, opp_k_sf_goalie=b, b2b_opp=e)
          for a, b, e in itertools.product((-.8, -.6, -.4, -.2, 0), (-.2, 0, .2, .4), (0, .03, .06))]
LINE_GRID = [dict(line_signal=True, line_k_pp1=a, line_k_top=b)
             for a, b in itertools.product((0, .05, .1, .15, .2, .3, .4), (0, .05, .1, .15, .2, .3))]


def tier_a(days):
    sk, gl = build_rows(days)
    base = LM.config()
    out = {}
    tr, te, cut = split(sk)
    o = fit(tr, sk_mult, OPP_GRID, base)
    out["opp_skaters"] = {"params": o, "train": score(tr, sk_mult, dict(base, **o)), "test": score(te, sk_mult, dict(base, **o)), "test_from": cut.isoformat()}
    gtr, gte, gcut = split(gl)
    go = fit(gtr, g_mult, G_GRID, base)
    out["opp_goalies"] = {"params": go, "train": score(gtr, g_mult, dict(base, **go)), "test": score(gte, g_mult, dict(base, **go)), "test_from": gcut.isoformat()}
    lo = fit(tr, sk_mult, LINE_GRID, base)
    out["line"] = {"params": lo, "train": score(tr, sk_mult, dict(base, **lo)), "test": score(te, sk_mult, dict(base, **lo)), "test_from": cut.isoformat()}
    return out


# ------------------------------------------------------------------ tier B (ESPN pull replay)
_ctx_cache = {}


def _pull_meta(day):
    """Opponents and ESPN team abbrevs from a saved pull (dated file, else the gz archive)."""
    p = os.path.join(KIT, f"pull_{day:%Y%m%d}_0900_raw.json")
    a = os.path.join(HERE, "archive", f"pull_{day:%Y%m%d}_0900_raw.json.gz")
    if os.path.exists(p): j = json.load(open(p))
    elif os.path.exists(a): j = json.load(gzip.open(a, "rt"))
    else: return None
    sched = {}
    for t in j["pro"]["settings"]["proTeams"]:
        g = t.get("proGamesByScoringPeriod") or {}
        sched[str(t["id"])] = {"abbrev": t["abbrev"], "games": {sp: [x["date"] for x in gs] for sp, gs in g.items()},
                               "opps": {sp: [x["homeProTeamId"] if x["awayProTeamId"] == t["id"] else x["awayProTeamId"] for x in gs] for sp, gs in g.items()}}
    return sched


class ReplayCtx(CM.LiveContext):
    """LiveContext built from cached NHL days as of `day`, with last-game roles as the line proxy."""
    def __init__(self, cfg, day, days):
        self.cfg, self.today, self.log, self.season_start = cfg, day, (lambda m: None), SEASON_START
        self.days = {k: v for k, v in days.items() if k < day}
        self.rates, self.lg = N.team_rates(self.days, day)
        self.base, self.last = CM.role_history(self.days, day)
        self.idx = CM.name_index(self.days)
        self.lines, self.lines_status = {}, "proxy"


def patched_values(days):
    orig = getattr(BT, "_orig_values", None) or BT.values   # never wrap twice
    BT._orig_values = orig
    def values(D, cfg, fw, spid):
        vals, info = orig(D, cfg, fw, spid)
        if not (cfg.get("opp_adjust") or cfg.get("line_signal")): return vals, info
        day = BT.SEASON0 + timedelta(days=spid)
        key = (day, json.dumps({k: cfg[k] for k in CM.CTX_KEYS}, sort_keys=True))
        if key not in _ctx_cache:
            _ctx_cache[key] = (ReplayCtx(cfg, day, days), _pull_meta(day))
        ctx, sched = _ctx_cache[key]
        if not sched: return vals, info
        out = {}
        for pid, v in vals.items():
            p = D["players"][pid]
            out[pid] = round(v * ctx.mult({"pro": p["pro"], "name": p["name"]}, spid, sched, BT.goalie(p)), 3)
        return out, info
    return values


def tier_b(days, params, lo, hi):
    BT.values = patched_values(days)
    base = dict(CFG.get("lineup_model") or {}); fw = float(CFG.get("form_weight") or 0)
    BT.MODELS.clear()
    BT.model("live", base, fw)
    if params.get("opp"): BT.model("live+opp", dict(base, **params["opp"]), fw)
    if params.get("line"): BT.model("live+line", dict(base, **params["line"]), fw)
    if params.get("opp") and params.get("line"): BT.model("live+opp+line", dict(base, **params["opp"], **params["line"]), fw)
    ds = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    return BT.run(ds, list(BT.MODELS))


def replay_days():
    if not os.path.isdir(KIT): return None, None
    have = sorted(date(int(f[5:9]), int(f[9:11]), int(f[11:13])) for f in os.listdir(KIT) if f.startswith("pull_") and f.endswith("_0900_raw.json"))
    arch = os.path.join(HERE, "archive")
    if os.path.isdir(arch):
        have = sorted(set(have) | {date(int(f[5:9]), int(f[9:11]), int(f[11:13])) for f in os.listdir(arch) if f.endswith("_0900_raw.json.gz")})
    if len(have) < 2: return None, None
    return have[0], have[-1] - timedelta(days=1)


def a_ok(t):
    return t["mse_ctx"] < t["mse_live"] and (t["day_win_rate"] or 0) >= 0.5 and t["close_gain_pts"] >= t["control_gain_pts"]


def decide(a, b):
    """Feature sets that win both tiers; the live choice is the passing set with the fewest league bench points lost."""
    live = b["live"]
    sets = {"opp": (("opp_skaters", "opp_goalies"), "live+opp"), "line": (("line",), "live+line"),
            "opp+line": (("opp_skaters", "opp_goalies", "line"), "live+opp+line")}
    res = {}
    for name, (akeys, bkey) in sets.items():
        ta = all(a_ok(a[k]["test"]) for k in akeys)
        bb = b.get(bkey)
        tb = bool(bb) and bb["league_bench_lost"] < live["league_bench_lost"] and bb["my_bench_lost"] <= live["my_bench_lost"]
        res[name] = {"tier_a": ta, "tier_b": tb, "passes": ta and tb,
                     "league_bench_lost": bb and bb["league_bench_lost"], "my_bench_lost": bb and bb["my_bench_lost"]}
    passing = [k for k, v in res.items() if v["passes"]]
    choice = min(passing, key=lambda k: res[k]["league_bench_lost"]) if passing else None
    res["choice"] = choice
    res["live_flags"] = {"opp_adjust": bool(choice and "opp" in choice), "line_signal": bool(choice and "line" in choice)}
    return res


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json", default="")
    a = ap.parse_args()
    days = N.load_range(SEASON_START, date.today() - timedelta(days=1), fetch=True, sleep=0.2)
    A = tier_a(days)
    o = dict(A["opp_skaters"]["params"]); o.update({k: v for k, v in A["opp_goalies"]["params"].items() if k != "b2b_opp"})
    params = {"opp": o, "line": A["line"]["params"]}
    lo, hi = replay_days()
    B = tier_b(days, params, lo, hi) if lo else {"live": {"league_bench_lost": 0, "my_bench_lost": 0}}
    D = decide(A, B)
    out = {"tier_a": A, "tier_b": B, "replay_days": [lo and lo.isoformat(), hi and hi.isoformat()], "params": params, "decision": D}
    print(json.dumps(out, indent=1, default=str))
    if a.json: json.dump(out, open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
