"""lineup_model.py - pure (no network) per-player lineup value model.

value pipeline (each step configurable; see DEFAULTS):
  1. blend      per-game rates -> one projected FP/G.
                "legacy":   mean(ESPN projection, last season), shrunk toward this season's pace
                            with `season_prior_games` games of prior (the original model).
                "weighted": weighted mean of season / last season / last-7 / last-15 / projection
                            rates (weights renormalised over the parts a player actually has).
  2. stale cap  when the ESPN projection is more than `stale_proj_gap` FP/G away from the
                last-15-day rate (with at least `stale_min_l15_gp` games), the projection's
                share of the blend is capped at `stale_proj_share`.
  3. form       optional recent-form nudge (lineup_opt.effective_value, FORM_WEIGHT).
  4. shrink     values above the pool mean are pulled toward it by `shrink_high`.
  5. availability  multiplier from injury status / recent games (DTD, low games in last 15 days).
  6. context    optional per-game multipliers (opponent, back-to-backs, line roles) from context_model.py,
                applied per day in set_lineups.optimize when `opp_adjust` / `line_signal` are on.
Goalies: `goalie_start_prob` turns a per-start value into an expected value for a given day from
the goalie's share of team starts and whether that day is the second half of a back-to-back.

All functions are pure so they can be unit-tested and replayed against saved ESPN pulls.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION"}
DTD = {"DAY_TO_DAY", "DTD", "QUESTIONABLE", "DOUBTFUL", "GAME_TIME_DECISION"}

DEFAULTS = {
    "blend": "legacy",            # "legacy" | "weighted"
    "season_prior_games": 20,     # legacy: games of prior given to the proj/last-year mean
    "weights": {"season": 0.44, "last_year": 0.23, "last7": 0.11, "last15": 0.17, "proj": 0.05},
    "season_full_games": 10,      # weighted: season weight ramps up to full by this many games
    "stale_proj_gap": 1.5,        # FP/G; None/0 disables the stale-projection cap
    "stale_proj_share": 0.1,      # max projection share of the blend when stale
    "stale_min_l15_gp": 2,
    "shrink_high": 0.0,           # 0..0.5; fraction of (value - pool mean) removed above the mean
    "dtd_mult": 0.35,             # day-to-day players
    "out_mult": 0.0,              # OUT / INJURY_RESERVE / SUSPENSION (also hard-blocked elsewhere)
    "low_gp_mult": 0.5,           # skaters with <= low_gp_max games in the last 15 days
    "low_gp_max": 3,
    "availability": True,
    "goalie_start_prob": True,
    "web_start_sources": True,    # blend public web goalie-start sources (goalie_sources.py) into start odds
    "b2b_same_goalie": 0.25,      # chance one goalie starts both halves of a back-to-back
    "b2b_fraction": 0.2,          # share of a team's games that are back-to-back second halves
    "start_prior_games": 6,       # prior games (at a 50% share) for the start share
    "start_prob_min": 0.05,
    "start_prob_max": 0.97,
    # 2026-12-05 context multipliers (context_model.py). Off unless the backtest turned them on.
    "opp_adjust": False,          # opponent goals/shots allowed (for), back-to-backs
    "opp_k_ga": 0.0, "opp_k_sa": 0.0, "opp_k_gf_goalie": 0.0, "opp_k_sf_goalie": 0.0,
    "b2b_self": 0.0, "b2b_opp": 0.0,
    "line_signal": False,         # PP1 / top-6 F / top-4 D role vs season share (Daily Faceoff lines)
    "line_k_pp1": 0.0, "line_k_top": 0.0,
    "rate_blend": 0.0,            # rate_model weight in the skater value (0 = off; see valuation_backtest)
    "matchup_lambda": 0.0,        # H2H variance strategy (matchup_strategy; 0 = off; see matchup_backtest)
    "ctx_mult_min": 0.8, "ctx_mult_max": 1.2,
}


def config(overrides: dict | None = None) -> dict:
    """DEFAULTS with `overrides` applied (nested `weights` merged). Unknown keys raise ValueError."""
    cfg = copy.deepcopy(DEFAULTS)
    for k, v in (overrides or {}).items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown lineup model key {k!r}")
        if k == "weights":
            if not isinstance(v, dict):
                raise ValueError("weights must be an object")
            bad = set(v) - set(DEFAULTS["weights"])
            if bad:
                raise ValueError(f"unknown weight keys {sorted(bad)}")
            cfg["weights"].update({kk: float(vv) for kk, vv in v.items()})
        else:
            cfg[k] = v
    if cfg["blend"] not in ("legacy", "weighted"):
        raise ValueError("blend must be 'legacy' or 'weighted'")
    if any(w < 0 for w in cfg["weights"].values()):
        raise ValueError("weights must be >= 0")
    cfg["shrink_high"] = min(max(float(cfg["shrink_high"] or 0), 0.0), 0.5)
    return cfg


def load_config(path: Path | str | None) -> dict:
    """config() from a JSON file of overrides; a missing file means DEFAULTS."""
    if path and Path(path).exists():
        return config(json.loads(Path(path).read_text(encoding="utf-8")))
    return config()


def gp_of(st: dict | None, goalie: bool) -> float:
    st = st or {}
    if goalie:
        return max(st.get("0", 0) or 0, (st.get("1", 0) or 0) + (st.get("2", 0) or 0) + (st.get("9", 0) or 0),
                   st.get("34", 0) or 0)
    return st.get("34", 0) or 0


def goalie_starts(st: dict | None) -> float:
    st = st or {}
    return (st.get("1", 0) or 0) + (st.get("2", 0) or 0) + (st.get("9", 0) or 0)


def rate(entry: dict | None, goalie: bool):
    """(points per game or None, games) for an ESPN stat entry {applied, st}."""
    if not entry:
        return None, 0
    n = gp_of(entry.get("st"), goalie)
    return ((entry.get("applied") or 0) / n if n else None), n


def is_stale(proj, l15, l15_gp, cfg) -> bool:
    gap = cfg.get("stale_proj_gap")
    if not gap or proj is None or l15 is None or l15_gp < (cfg.get("stale_min_l15_gp") or 0):
        return False
    return abs(proj - l15) > float(gap)


def blend(c: dict, cfg: dict) -> tuple[float, dict]:
    """c = {season: (pg, n), last_year: (pg, n), proj: (pg, n), last7: (pg, n), last15: (pg, n)}."""
    proj = c.get("proj", (None, 0))[0]
    ly = c.get("last_year", (None, 0))[0]
    cur, n = c.get("season", (None, 0))
    l15, l15n = c.get("last15", (None, 0))
    stale = is_stale(proj, l15, l15n, cfg)
    cap = float(cfg.get("stale_proj_share") or 0)
    if cfg["blend"] == "legacy":
        parts = [(proj, 0.5), (ly, 0.5)] if proj and ly else [(x, 1.0) for x in (proj, ly) if x]
        if stale and proj:
            if ly:
                parts = [(proj, min(0.5, cap)), (ly, 1 - min(0.5, cap))]
            else:  # projection alone: lean on the recent rate instead
                parts = [(proj, cap), (l15, 1 - cap)]
        tw = sum(w for _, w in parts)
        base = sum(x * w for x, w in parts) / tw if tw else (cur or 0)
        if n and cur is not None:
            k = cfg["season_prior_games"]
            base = (base * k + cur * n) / (k + n)
        return base, {"stale_proj": stale}
    W = cfg["weights"]
    comps = {"season": cur, "last_year": ly, "last7": c.get("last7", (None, 0))[0], "last15": l15, "proj": proj}
    ws = {}
    for k, x in comps.items():
        if x is None or not W.get(k):
            continue
        w = W[k]
        if k == "season":
            w *= min(1.0, n / float(cfg["season_full_games"] or 1))
        if k in ("last7", "last15") and not c.get(k, (None, 0))[1]:
            continue
        ws[k] = w
    if stale and "proj" in ws:
        others = sum(w for k, w in ws.items() if k != "proj")
        if others > 0:
            ws["proj"] = min(ws["proj"], cap / (1 - cap) * others) if cap < 1 else ws["proj"]
    tw = sum(ws.values())
    if not tw:
        return float(cur or proj or ly or 0), {"stale_proj": stale}
    return sum(comps[k] * w for k, w in ws.items()) / tw, {"stale_proj": stale}


def shrink(v: float, pool_mean: float | None, k: float) -> float:
    if not k or pool_mean is None or v <= pool_mean:
        return v
    return v - k * (v - pool_mean)


def availability(inj: str | None, injured: bool, l15_gp, goalie: bool, cfg: dict) -> tuple[float, str]:
    """Multiplier (0..1) and a short reason."""
    if not cfg.get("availability", True):
        return 1.0, ""
    inj = (inj or "ACTIVE").upper()
    if inj in NO_START or injured:
        return float(cfg["out_mult"]), inj.lower()
    m, why = 1.0, []
    if inj in DTD:
        m *= float(cfg["dtd_mult"]); why.append("dtd")
    if not goalie and l15_gp is not None and l15_gp <= cfg["low_gp_max"]:
        m *= float(cfg["low_gp_mult"]); why.append(f"gp15={int(l15_gp)}")
    return m, ",".join(why)


def goalie_start_prob(starts: float, team_gp: float, b2b: bool, cfg: dict) -> float:
    """Chance this goalie starts a given team game.

    share = (starts + prior/2) / (team_gp + prior). On the second half of a back-to-back the
    other goalie usually starts: P = s*q + (1-s)*(1-q) with q = b2b_same_goalie. Other nights are
    solved so the season average still equals the share."""
    if not cfg.get("goalie_start_prob", True):
        return 1.0
    pr = float(cfg["start_prior_games"])
    s = (float(starts or 0) + pr / 2) / (max(float(team_gp or 0), float(starts or 0)) + pr)
    q, f = float(cfg["b2b_same_goalie"]), float(cfg["b2b_fraction"])
    p_b2b = s * q + (1 - s) * (1 - q)
    p = p_b2b if b2b else (s - f * p_b2b) / (1 - f)
    return round(min(max(p, cfg["start_prob_min"]), cfg["start_prob_max"]), 3)


def player_value(stats: dict, goalie: bool, inj=None, injured=False, cfg=None, form_weight=0.0,
                 form_key="last15", pool_mean=None, force_start=False, effective_value=None):
    """stats: {season|last_year|proj|last7|last15: {applied, st}}. Returns (value, info)."""
    cfg = cfg or config()
    c = {k: rate(stats.get(k), goalie) for k in ("season", "last_year", "proj", "last7", "last15")}
    base, binfo = blend(c, cfg)
    form, fn = c.get(form_key, (None, 0))
    if effective_value is not None:
        v = effective_value(base, form, form_weight)
    else:
        v = base if not form_weight or form is None else (1 - form_weight) * base + form_weight * form
    v = shrink(v, pool_mean, cfg["shrink_high"])
    l15gp = c["last15"][1] if stats.get("last15") else 0
    mult, why = (1.0, "force_start") if force_start else availability(inj, injured, l15gp, goalie, cfg)
    val = round(v * mult, 3)
    r = lambda x: None if x is None else round(x, 2)
    info = {"proj_pg": r(c["proj"][0]), "ly_pg": r(c["last_year"][0]), "cur_pg": r(c["season"][0]),
            "gp": c["season"][1], "form_pg": r(form), "form_gp": fn, "form_weight": form_weight,
            "base": round(v, 3), "avail": round(mult, 3), "avail_why": why, "stale_proj": binfo["stale_proj"],
            "l15_gp": l15gp}
    if goalie:
        info["starts"] = goalie_starts((stats.get("season") or {}).get("st"))
    return val, info


def pool_mean(values) -> float | None:
    xs = [v for v in values if v and v > 0]
    return sum(xs) / len(xs) if xs else None
