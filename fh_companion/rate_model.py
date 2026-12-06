"""rate_model - predictive per-game fantasy value from rate stats ("better valuations"; off unless rate_blend > 0).

Inputs (all public, cached, fail soft):
  - this season's game logs from nhl_stats (cache/nhl/YYYY-MM-DD.json): TOI, PP TOI, G, A, PPP, SHP, SOG, HIT, BLK
  - the three previous NHL regular seasons per player (api.nhle.com/stats/rest skater summary / timeonice /
    realtime), fetched once and cached in cache/nhl/prior_<season>.json
  - MoneyPuck's previous-season individual expected goals per shot on goal (shot quality), fetched once per season
    and cached in cache/nhl/moneypuck_<year>.json (this season's xG is current-only, so it cannot be backtested
    without look-ahead and is not used)
Model per skater, as of a date (only games before that date):
  shots/60, assists/60, PPP per PP hour, hits/60, blocks/60 = this season's rate shrunk toward his own prior-season
  rate (which is itself shrunk toward the league F / D rate), with a prior worth K hours of ice time;
  shooting % = this season's G/SOG shrunk toward his career shooting % (itself shrunk toward his previous-season
  xG per shot, else the league F / D rate) with a prior worth K_SH shots;
  TOI and PP TOI per game = half last-5 games, half season (prior seasons when he has < 3 games);
  expected points = league scoring applied to those per-game rates (+ hat-trick chance from a Poisson goal count).
Goalies are not modelled here (the live goalie model is unchanged).
blend_ratio(): multiplier applied to the live value: (1 - w) + w * rate / live_base, clamped to [0.6, 1.5].
"""
from __future__ import annotations

import csv, io, json, math, time, urllib.parse, urllib.request
from datetime import date
from pathlib import Path

from .config import CFG
from . import nhl_stats as N

_S = int(CFG.get("season") or 2027)                      # ESPN season id = the year the season ends
PRIOR_SEASONS = tuple(int(f"{_S - 1 - i - 1}{_S - 1 - i}") for i in range(3))   # most recent first
SEASON_W = (1.0, 0.7, 0.5)
MP_YEAR = _S - 2                                         # MoneyPuck label of the previous season
K_HOURS = {"sog": 4.0, "a": 8.0, "ppp": 6.0, "hit": 3.0, "blk": 3.0, "shp": 20.0}
K_PRIOR_HOURS = 6.0
K_SH, K_SH_PRIOR = 200.0, 100.0
UA = "fantasy-hockey-companion/0.1 (rate model; personal; cached)"
CACHE = N.CACHE
STATS = ("g", "a", "ppp", "shp", "sog", "hit", "blk")


def _get_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _season_report(report, season, sleep=0.4):
    rows, start = [], 0
    while True:
        q = {"isAggregate": "false", "isGame": "false", "start": start, "limit": 100,
             "sort": '[{"property":"playerId","direction":"ASC"}]', "cayenneExp": f"seasonId={season} and gameTypeId=2"}
        j = _get_json(f"{N.BASE}/{report}?" + urllib.parse.urlencode(q))
        data = j.get("data") or []
        rows += data; start += len(data)
        if not data or start >= int(j.get("total") or 0): return rows
        time.sleep(sleep)


def fetch_prior(season, cache_dir=None):
    """{pid: {pos, gp, toi, pp, g, a, ppp, shp, sog, hit, blk}} for one past regular season (seconds for toi/pp)."""
    p = Path(cache_dir or CACHE) / f"prior_{season}.json"
    if p.exists(): return {int(k): v for k, v in json.loads(p.read_text()).items()}
    summ = {r["playerId"]: r for r in _season_report("skater/summary", season)}
    toi = {r["playerId"]: r for r in _season_report("skater/timeonice", season)}
    rt = {r["playerId"]: r for r in _season_report("skater/realtime", season)}
    out = {}
    for pid, r in summ.items():
        t, x = toi.get(pid) or {}, rt.get(pid) or {}
        out[pid] = {"pos": "D" if r.get("positionCode") == "D" else "F", "gp": r.get("gamesPlayed") or 0,
                    "toi": float(t.get("timeOnIce") or (r.get("timeOnIcePerGame") or 0) * (r.get("gamesPlayed") or 0)),
                    "pp": float(t.get("ppTimeOnIce") or 0), "g": r.get("goals") or 0, "a": r.get("assists") or 0,
                    "ppp": r.get("ppPoints") or 0, "shp": r.get("shPoints") or 0, "sog": r.get("shots") or 0,
                    "hit": x.get("hits") or 0, "blk": x.get("blockedShots") or 0}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(out)); tmp.replace(p)
    return out


def fetch_moneypuck(year=MP_YEAR, cache_dir=None):
    """{pid: xG per shot on goal} from MoneyPuck's season summary (situation=all), cached forever."""
    p = Path(cache_dir or CACHE) / f"moneypuck_{year}.json"
    if p.exists(): return {int(k): v for k, v in json.loads(p.read_text()).items()}
    url = f"https://moneypuck.com/moneypuck/playerData/seasonSummary/{year}/regular/skaters.csv"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = r.read().decode("utf-8", "replace")
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("situation") != "all": continue
        try:
            sog, xg = float(row["I_F_shotsOnGoal"]), float(row["I_F_xGoals"])
            out[int(row["playerId"])] = [round(xg, 3), int(sog)]
        except (KeyError, ValueError):
            continue
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(out)); tmp.replace(p)
    return out


def load_priors(fetch=True, cache_dir=None, log=None):
    """(priors list most-recent-first, moneypuck) - missing pieces become empty dicts (fail soft)."""
    pri, mp = [], {}
    for s in PRIOR_SEASONS:
        try:
            pri.append(fetch_prior(s, cache_dir) if fetch or (Path(cache_dir or CACHE) / f"prior_{s}.json").exists() else {})
        except Exception as e:  # noqa: BLE001
            (log or (lambda m: None))(f"rate_model: prior {s} unavailable ({type(e).__name__})"); pri.append({})
    try:
        if fetch or (Path(cache_dir or CACHE) / f"moneypuck_{MP_YEAR}.json").exists(): mp = fetch_moneypuck(cache_dir=cache_dir)
    except Exception as e:  # noqa: BLE001
        (log or (lambda m: None))(f"rate_model: MoneyPuck unavailable ({type(e).__name__})")
    return pri, mp


# ------------------------------------------------------------------ pure model
def league_rates(priors):
    """{'F'|'D': {per-hour rates, sh%, toi/gp, pp/gp}} from the most recent prior season with data."""
    for pr in priors:
        if not pr: continue
        out = {}
        for pos in ("F", "D"):
            rows = [r for r in pr.values() if r["pos"] == pos and r["gp"] >= 20]
            hrs = sum(r["toi"] for r in rows) / 3600 or 1.0
            pph = sum(r["pp"] for r in rows) / 3600 or 1.0
            gp = sum(r["gp"] for r in rows) or 1
            sog = sum(r["sog"] for r in rows) or 1
            out[pos] = {"sog": sum(r["sog"] for r in rows) / hrs, "a": sum(r["a"] for r in rows) / hrs,
                        "ppp": sum(r["ppp"] for r in rows) / pph, "hit": sum(r["hit"] for r in rows) / hrs,
                        "blk": sum(r["blk"] for r in rows) / hrs, "shp": sum(r["shp"] for r in rows) / gp,
                        "sh": sum(r["g"] for r in rows) / sog, "toi": sum(r["toi"] for r in rows) / gp,
                        "pp": sum(r["pp"] for r in rows) / gp}
        return out
    return {"F": {"sog": 7.0, "a": 1.2, "ppp": 3.0, "hit": 4.5, "blk": 1.8, "shp": 0.01, "sh": 0.105, "toi": 900, "pp": 90},
            "D": {"sog": 4.4, "a": 1.1, "ppp": 2.4, "hit": 3.6, "blk": 4.6, "shp": 0.01, "sh": 0.05, "toi": 1200, "pp": 70}}


def player_prior(pid, pos, priors, lg, mp):
    """Shrunk prior rates for one player from up to three past seasons (weighted toward the most recent)."""
    L = lg[pos]
    acc = {k: 0.0 for k in STATS + ("toi", "pp", "gp")}
    for w, pr in zip(SEASON_W, priors):
        r = pr.get(pid) if pr else None
        if not r: continue
        for k in acc: acc[k] += w * r.get(k, 0)
    hrs, pph = acc["toi"] / 3600, acc["pp"] / 3600
    out = {k: (acc[k] + K_PRIOR_HOURS * L[k]) / (hrs + K_PRIOR_HOURS) for k in ("sog", "a", "hit", "blk")}
    out["ppp"] = (acc["ppp"] + K_PRIOR_HOURS * L["ppp"] * 0.5) / (pph + K_PRIOR_HOURS * 0.5)
    out["shp"] = (acc["shp"] + 20 * L["shp"]) / (acc["gp"] + 20)
    base_sh = L["sh"]
    x = mp.get(pid) if mp else None
    if x and x[1] >= 30: base_sh = 0.5 * base_sh + 0.5 * (x[0] / x[1])
    out["sh"] = (acc["g"] + K_SH_PRIOR * base_sh) / (acc["sog"] + K_SH_PRIOR)
    out["toi"] = acc["toi"] / acc["gp"] if acc["gp"] else L["toi"]
    out["pp"] = acc["pp"] / acc["gp"] if acc["gp"] else L["pp"]
    out["has_prior"] = acc["gp"] > 0
    return out


def season_logs(days, before):
    """{pid: [game rows sorted by date]} from cached days strictly before `before`."""
    logs = {}
    for d in sorted(days):
        if d >= before: continue
        for r in days[d]["skaters"]:
            logs.setdefault(r["pid"], []).append(r)
    return logs


def predict(games, prior, pos, pts=None):
    """Expected fantasy points per game (league scoring) from this season's game rows + the shrunk prior."""
    pts = pts or N.SKATER_PTS
    n = len(games)
    tot = {k: sum(g.get(k, 0) for g in games) for k in STATS}
    hrs = sum(g.get("toi", 0) for g in games) / 3600
    pph = sum(g.get("pp", 0) for g in games) / 3600
    rate = {k: (tot[k] + K_HOURS[k] * prior[k]) / (hrs + K_HOURS[k]) for k in ("sog", "a", "hit", "blk")}
    rate["ppp"] = (tot["ppp"] + K_HOURS["ppp"] * prior["ppp"] * 0.5) / (pph + K_HOURS["ppp"] * 0.5)
    shp_pg = (tot["shp"] + K_HOURS["shp"] * prior["shp"]) / (n + K_HOURS["shp"])
    sh = (tot["g"] + K_SH * prior["sh"]) / (tot["sog"] + K_SH)
    if n >= 3:
        last = games[-5:]
        toi = 0.5 * sum(g.get("toi", 0) for g in last) / len(last) + 0.5 * hrs * 3600 / n
        pp = 0.5 * sum(g.get("pp", 0) for g in last) / len(last) + 0.5 * pph * 3600 / n
    else:
        w = n / 3
        toi = w * (hrs * 3600 / n if n else 0) + (1 - w) * prior["toi"]
        pp = w * (pph * 3600 / n if n else 0) + (1 - w) * prior["pp"]
    h, ph = toi / 3600, pp / 3600
    sog = rate["sog"] * h
    g = sog * sh
    a = rate["a"] * h
    ppp = rate["ppp"] * ph
    hit, blk = rate["hit"] * h, rate["blk"] * h
    p_hat = 1 - math.exp(-g) * (1 + g + g * g / 2) if g > 0 else 0.0
    fp = pts["g"] * g + pts["a"] * a + pts["ppp"] * ppp + pts["shp"] * shp_pg + pts["sog"] * sog \
        + pts["hit"] * hit + pts["blk"] * blk + pts["hat"] * p_hat
    if pos == "D": fp += pts["def"] * (g + a)
    return round(fp, 3), {"toi_min": round(toi / 60, 1), "pp_min": round(pp / 60, 2), "s60": round(rate["sog"], 2),
                          "sh": round(sh, 4), "gp": n, "g_pg": round(g, 3), "a_pg": round(a, 3),
                          "sog_pg": round(sog, 3), "hit_pg": round(hit, 3), "blk_pg": round(blk, 3), "ppp_pg": round(ppp, 3),
                          "shp_pg": round(shp_pg, 4), "pos": pos}


class RateBook:
    """Rate-model values as of `day` for ESPN players matched to NHL ids by team + name."""

    def __init__(self, days, day, priors, mp):
        self.day = day
        self.logs = season_logs(days, day)
        self.priors, self.mp = priors, mp
        self.lg = league_rates(priors)
        from . import context_model as CM
        self.CM = CM
        self.idx = CM.name_index({k: v for k, v in days.items() if k < day})
        self.pos = {}
        for d in sorted(days):
            if d >= day: continue
            for r in days[d]["skaters"]: self.pos[r["pid"]] = "D" if r.get("pos") == "D" else "F"
        self._memo = {}

    def nhl_pid(self, espn_abbrev, name):
        return self.CM.match_pid(self.idx, self.CM._nhl(espn_abbrev), name) if espn_abbrev else None

    def value(self, pid):
        if pid in self._memo: return self._memo[pid]
        pos = self.pos.get(pid)
        if pos is None:
            for pr in self.priors:
                if pr and pid in pr: pos = pr[pid]["pos"]; break
        if pos is None: self._memo[pid] = (None, {}); return self._memo[pid]
        prior = player_prior(pid, pos, self.priors, self.lg, self.mp)
        self._memo[pid] = predict(self.logs.get(pid, []), prior, pos)
        return self._memo[pid]


def blend_ratio(rate_fp, live_base, w, lo=0.6, hi=1.5):
    """Multiplier for the live value: (1 - w) + w * rate / base, clamped. 1.0 when off or no data."""
    if not w or rate_fp is None or not live_base or live_base <= 0: return 1.0
    return max(lo, min(hi, (1 - w) + w * rate_fp / live_base))
