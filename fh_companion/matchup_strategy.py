"""matchup_strategy - head-to-head points matchup strategy. Pure functions; no ESPN calls.

The league is H2H points: only beating this week's opponent counts. When projected to lose, a higher-variance
skater is worth a little more than his mean; when well ahead, a steadier one is. This only matters in close
calls, so the lineup value becomes mean + lam * sd with a small lam that depends on the win probability.
  - per-game SD of a skater comes from his rate-model stat mix (Poisson counts: goals are lumpy, hits/blocks steady),
    expressed as a coefficient of variation applied to the live value
  - win probability = Normal(margin so far + expected remaining margin, sqrt(remaining variance of both teams))
lineup_model setting matchup_lambda (0 = off; not read by set_lineups yet). Recommended only if matchup_backtest shows it does not
cost expected points meaningfully and does not lose matchups.
"""
from __future__ import annotations

import math

PTS = {"g": 3.0, "a": 2.0, "ppp": 0.25, "shp": 0.5, "sog": 0.3, "hit": 0.3, "blk": 0.4, "def": 0.5}
GOALIE_SD = 5.0          # per start, league scoring (W4, GA-1, SV0.2, SO1, OTL1)
DEFAULT_CV = 1.05        # skater SD / mean when no rate-model match
BAND = 0.15              # no adjustment while win probability is within 0.5 +/- BAND


def skater_var(info: dict) -> float:
    """Per-game variance of fantasy points from rate-model per-game expectations (independent Poisson counts,
    plus the goal->shot link)."""
    d = PTS["def"] if info.get("pos") == "D" else 0.0
    wg, wa = PTS["g"] + d, PTS["a"] + d
    g, a = info.get("g_pg", 0.0), info.get("a_pg", 0.0)
    return (wg ** 2 * g + wa ** 2 * a + PTS["ppp"] ** 2 * info.get("ppp_pg", 0.0) + PTS["shp"] ** 2 * info.get("shp_pg", 0.0)
            + PTS["sog"] ** 2 * info.get("sog_pg", 0.0) + PTS["hit"] ** 2 * info.get("hit_pg", 0.0)
            + PTS["blk"] ** 2 * info.get("blk_pg", 0.0) + 2 * wg * PTS["sog"] * g)


def cv_of(rate_fp, info) -> float:
    if not rate_fp or rate_fp <= 0 or not info: return DEFAULT_CV
    return max(0.5, min(2.5, math.sqrt(skater_var(info)) / rate_fp))


def win_prob(margin_so_far: float, rem_mean_me: float, rem_mean_opp: float, rem_var_me: float, rem_var_opp: float) -> float:
    mu = margin_so_far + rem_mean_me - rem_mean_opp
    sd = math.sqrt(max(rem_var_me + rem_var_opp, 1e-6))
    return 0.5 * (1 + math.erf(mu / (sd * math.sqrt(2))))


def lam_for(p_win: float, lam: float) -> float:
    """+lam when behind (p < 0.5 - BAND), -lam when ahead (p > 0.5 + BAND), else 0; scaled by distance from 0.5."""
    if not lam or abs(p_win - 0.5) <= BAND: return 0.0
    return round(lam * (0.5 - p_win) * 2, 4)


def adjust(vals: dict, sds: dict, l: float, skip=()) -> dict:
    """Lineup weights mean + l * sd (never below 1% of the mean, so a player with a game still beats no game)."""
    if not l: return dict(vals)
    return {pid: (v if pid in skip or v <= 0 else max(v * 0.01, v + l * sds.get(pid, DEFAULT_CV * v))) for pid, v in vals.items()}
