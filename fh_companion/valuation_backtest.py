"""valuation_backtest - does the rate model (rate_model) beat the live value model?

Tier A (whole season, NHL game logs): for every skater game from season day 21 on, predict fantasy points from
  games before that day with (a) a baseline like the live blend's NHL-data core: season points/game shrunk toward
  his prior-season points/game, and (b) the rate model. Metrics: MSE and correlation vs actual, test half only.
Tier B (saved 9:00 AM ESPN pulls): replay real lineups for every league team with the live model and with the live
  value scaled by rate_model.blend_ratio at weights w. Metrics: league / my bench points lost, r_played.
Decision: a weight is recommended only if it cuts league bench points lost by >= 2% on the full replay window AND the last
  7 days, does not raise my bench points lost, and does not lower r_played. Otherwise keep rate_blend 0.
  python -m fh_companion.valuation_backtest [--json out.json]
"""
import argparse, json, math, os, sys
from datetime import date, timedelta
from .config import CFG
HERE = KIT = str(CFG["data_dir"])
from . import nhl_stats as N, rate_model as R
from . import backtest as BT
from . import context_backtest as CB

SEASON_DAY1 = date.fromisoformat(CFG["season_start"])
WEIGHTS = (0.25, 0.5, 0.75, 1.0)


def tier_a(days, priors, mp, start_eval=21):
    lg = R.league_rates(priors)
    ds = sorted(days)
    rows = []
    logs = {}
    pos = {}
    for d in ds:
        di = (d - SEASON_DAY1).days
        if di >= start_eval:
            for r in days[d]["skaters"]:
                pid = r["pid"]; gl = logs.get(pid, [])
                p = pos.get(pid) or ("D" if r.get("pos") == "D" else "F")
                pri = R.player_prior(pid, p, priors, lg, mp)
                rate, _ = R.predict(gl, pri, p)
                # baseline: season FP/g shrunk toward prior-season FP/g (10 games), prior from last season totals
                ly = priors[0].get(pid) if priors and priors[0] else None
                if ly and ly["gp"]:
                    lyfp = N.skater_fp({**{k: ly[k] / ly["gp"] for k in ("g", "a", "ppp", "shp", "sog", "hit", "blk")}, "pos": p})
                else:
                    lyfp = None
                cur = [N.skater_fp(g) for g in gl]
                prior_fp = lyfp if lyfp is not None else (sum(cur) / len(cur) if cur else 1.5)
                base = (sum(cur) + 10 * prior_fp) / (len(cur) + 10)
                rows.append((d, base, rate, N.skater_fp(r)))
        for r in days[d]["skaters"]:
            logs.setdefault(r["pid"], []).append(r); pos[r["pid"]] = "D" if r.get("pos") == "D" else "F"
    rows.sort(key=lambda x: x[0])
    test = rows[int(len(rows) * 0.5):]
    def mse(i): return round(sum((x[i] - x[3]) ** 2 for x in test) / len(test), 4)
    def corr(i):
        xs = [x[i] for x in test]; ys = [x[3] for x in test]
        return BT.pearson(xs, ys)
    return {"n_test": len(test), "mse_base": mse(1), "mse_rate": mse(2), "r_base": corr(1), "r_rate": corr(2),
            "test_from": test[0][0].isoformat() if test else None}


_books = {}


def patched(days, priors, mp, inner):
    def values(D, cfg, fw, spid):
        vals, info = inner(D, cfg, fw, spid)
        w = cfg.get("rate_blend") or 0
        if not w: return vals, info
        day = BT.SEASON0 + timedelta(days=spid)
        if day not in _books:
            _books[day] = (R.RateBook(days, day, priors, mp), CB._pull_meta(day))
        book, sched = _books[day]
        if not sched: return vals, info
        out = {}
        for pid, v in vals.items():
            p = D["players"][pid]
            if BT.goalie(p): out[pid] = v; continue
            ab = (sched.get(str(p["pro"])) or {}).get("abbrev")
            npid = book.nhl_pid(ab, p["name"])
            rate = book.value(npid)[0] if npid else None
            out[pid] = round(v * R.blend_ratio(rate, (info.get(pid) or {}).get("base"), w), 3)
        return out, info
    return values


def tier_b(days, priors, mp, lo, hi):
    inner = getattr(BT, "_orig_values", None) or BT.values
    BT._orig_values = inner
    BT.values = patched(days, priors, mp, inner)
    base = dict(CFG.get("lineup_model") or {})
    base = dict(base, opp_adjust=False, line_signal=False, rate_blend=0)
    BT.MODELS.clear()
    BT.model("live", base)
    for w in WEIGHTS: BT.model(f"rate{w}", dict(base, rate_blend=w))
    full = BT.run([lo + timedelta(days=i) for i in range((hi - lo).days + 1)], list(BT.MODELS))
    hlo = max(lo, hi - timedelta(days=6))
    hold = BT.run([hlo + timedelta(days=i) for i in range((hi - hlo).days + 1)], list(BT.MODELS))
    return full, hold


def decide(full, hold):
    L, H = full["live"], hold["live"]
    res, best = {}, None
    for w in WEIGHTS:
        k = f"rate{w}"; f, h = full[k], hold[k]
        why = []
        if f["league_bench_lost"] > L["league_bench_lost"] * 0.98: why.append("full window gain < 2%")
        if h["league_bench_lost"] > H["league_bench_lost"] * 0.98: why.append("last-7 gain < 2%")
        if f["my_bench_lost"] > L["my_bench_lost"] + 1e-9: why.append("my bench lost higher")
        if (f.get("r_played") or 0) < (L.get("r_played") or 0): why.append("r_played lower")
        res[k] = {"league_bench_lost": f["league_bench_lost"], "hold_league_bench_lost": h["league_bench_lost"],
                  "my_bench_lost": f["my_bench_lost"], "r_played": f.get("r_played"), "fails": why}
        if not why and (best is None or f["league_bench_lost"] < full[f"rate{best}"]["league_bench_lost"]): best = w
    return res, best


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json", default="")
    a = ap.parse_args()
    days = N.load_range(SEASON_DAY1, date.today() - timedelta(days=1), fetch=False)
    priors, mp = R.load_priors(fetch=False)
    A = tier_a(days, priors, mp)
    print("tier A:", json.dumps(A))
    lo, hi = CB.replay_days()
    full, hold = tier_b(days, priors, mp, lo, hi)
    for k in full: print(f"tier B {k:9s} league {full[k]['league_bench_lost']:6.1f} my {full[k]['my_bench_lost']:5.1f} r {full[k].get('r_played')} | last7 league {hold[k]['league_bench_lost']:6.1f} my {hold[k]['my_bench_lost']:4.1f}")
    res, best = decide(full, hold)
    a_ok = A["mse_rate"] < A["mse_base"]
    live = best if (best and a_ok) else 0
    out = {"run": date.today().isoformat(), "tier_a": A, "replay": [lo.isoformat(), hi.isoformat()],
           "live": {k: {kk: full[k][kk] for kk in ("league_bench_lost", "my_bench_lost", "r_played")} for k in ("live",)},
           "candidates": res, "tier_a_pass": a_ok, "chosen_rate_blend": live}
    print("decision:", json.dumps({"tier_a_pass": a_ok, "best_tier_b": best, "rate_blend": live}))
    path = a.json or os.path.join(HERE, f"valuation_backtest_{date.today():%Y%m%d}.json")
    json.dump(out, open(path, "w"), indent=1)
    json.dump(out, open(os.path.join(HERE, "valuation_backtest_latest.json"), "w"), indent=1)
    print("To use it, set lineup_model.rate_blend in config.json to the chosen value (0 = off).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
