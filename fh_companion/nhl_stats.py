"""nhl_stats.py - NHL public stats API (api.nhle.com/stats/rest) per-day game logs, file cached.

Read-only, no login, polite user-agent, short timeouts, every fetch fails soft. One cache file per
finished game day under data/cache/nhl/YYYY-MM-DD.json holding only the compact rows we use:
  teams:   [{gid, team, opp, home, gf, ga, sf, sa}]
  skaters: [{gid, pid, name, team, opp, pos, g, a, ppp, shp, sog, hit, blk, toi, ev, pp}]
  goalies: [{gid, pid, name, team, opp, gs, w, otl, ga, sv, so}]
Aggregations (pure): team rates as of a date, league averages, per-game fantasy points, and per-game
roles (PP1 = top-5 PP time on his team that game, top-6 F / top-4 D by even-strength time).
"""
from __future__ import annotations

import json
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

BASE = "https://api.nhle.com/stats/rest/en"
UA = "fantasy-hockey-companion/0.1 (nhl-stats; polite, cached)"
try:
    from .config import CFG
    CACHE = Path(CFG["data_dir"]) / "cache" / "nhl"
except Exception:  # noqa: BLE001 - config is optional for the pure helpers
    CACHE = Path("data") / "cache" / "nhl"

# League scoring (skaters G3 A2 PPP0.25 SHP0.5 HAT1 SOG0.3 HIT0.3 BLK0.4 DEF0.5; goalies W4 GA-1 SV0.2 SO1 OTL1)
SKATER_PTS = {"g": 3, "a": 2, "ppp": 0.25, "shp": 0.5, "hat": 1, "sog": 0.3, "hit": 0.3, "blk": 0.4, "def": 0.5}
GOALIE_PTS = {"w": 4, "ga": -1, "sv": 0.2, "so": 1, "otl": 1}


def _get(report: str, day: date, start: int = 0, limit: int = 100, timeout: int = 30, opener=None):
    q = {"isAggregate": "false", "isGame": "true", "start": start, "limit": limit,
         "sort": '[{"property":"gameId","direction":"ASC"},{"property":"playerId","direction":"ASC"}]',
         "cayenneExp": f'gameDate>="{day.isoformat()}" and gameDate<"{(day + timedelta(days=1)).isoformat()}" and gameTypeId=2'}
    if report.startswith("team/"):
        q["sort"] = '[{"property":"gameId","direction":"ASC"},{"property":"teamId","direction":"ASC"}]'
    url = f"{BASE}/{report}?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
        return json.loads(r.read())


def _all(report: str, day: date, opener=None, retries=(3, 10)) -> list[dict]:
    rows, start = [], 0
    while True:
        for attempt in range(len(retries) + 1):
            try:
                j = _get(report, day, start, opener=opener); break
            except Exception:
                if attempt >= len(retries): raise
                time.sleep(retries[attempt])
        data = j.get("data") or []
        rows += data
        start += len(data)
        if not data or start >= int(j.get("total") or 0):
            return rows


def compact_day(team_rows, sk_sum, sk_rt, sk_toi, g_sum) -> dict:
    """Pure: merge the five raw reports for one day into the compact cache shape."""
    teams = [{"gid": t["gameId"], "team": t.get("teamAbbrev") or _abbr_from_name(t), "opp": t.get("opponentTeamAbbrev"),
              "home": t.get("homeRoad") == "H", "gf": t.get("goalsFor") or 0, "ga": t.get("goalsAgainst") or 0,
              "sf": t.get("shotsForPerGame") or 0, "sa": t.get("shotsAgainstPerGame") or 0} for t in team_rows]
    rt = {(r["gameId"], r["playerId"]): r for r in sk_rt}
    toi = {(r["gameId"], r["playerId"]): r for r in sk_toi}
    sk = []
    for r in sk_sum:
        k = (r["gameId"], r["playerId"]); x = rt.get(k, {}); t = toi.get(k, {})
        sk.append({"gid": r["gameId"], "pid": r["playerId"], "name": r.get("skaterFullName"), "team": r.get("teamAbbrev"),
                   "opp": r.get("opponentTeamAbbrev"), "pos": r.get("positionCode"), "g": r.get("goals") or 0,
                   "a": r.get("assists") or 0, "ppp": r.get("ppPoints") or 0, "shp": r.get("shPoints") or 0,
                   "sog": r.get("shots") or 0, "hit": x.get("hits") or 0, "blk": x.get("blockedShots") or 0,
                   "toi": r.get("timeOnIcePerGame") or t.get("timeOnIce") or 0, "ev": t.get("evTimeOnIce") or 0,
                   "pp": t.get("ppTimeOnIce") or 0})
    gl = [{"gid": r["gameId"], "pid": r["playerId"], "name": r.get("goalieFullName"), "team": r.get("teamAbbrev"),
           "opp": r.get("opponentTeamAbbrev"), "gs": r.get("gamesStarted") or 0, "w": r.get("wins") or 0,
           "otl": r.get("otLosses") or 0, "ga": r.get("goalsAgainst") or 0, "sv": r.get("saves") or 0,
           "so": r.get("shutouts") or 0} for r in g_sum]
    return {"teams": teams, "skaters": sk, "goalies": gl}


TEAM_NAME_ABBR = {}  # filled lazily from skater rows when team/summary lacks an abbrev


def _abbr_from_name(t):
    return TEAM_NAME_ABBR.get(t.get("teamFullName"), t.get("teamFullName"))


def fetch_day(day: date, opener=None) -> dict:
    team = _all("team/summary", day, opener)
    ss = _all("skater/summary", day, opener)
    out = compact_day(team, ss, _all("skater/realtime", day, opener), _all("skater/timeonice", day, opener),
                      _all("goalie/summary", day, opener))
    # team/summary has no team abbrev: map each (game, opponent) pair to the other team via skater rows
    by_game = {}
    for r in out["skaters"]:
        by_game.setdefault(r["gid"], set()).add(r["team"])
    for t in out["teams"]:
        if t["team"] and len(t["team"]) <= 3:
            continue
        others = by_game.get(t["gid"], set()) - {t["opp"]}
        if len(others) == 1:
            t["team"] = next(iter(others))
    return out


def load_day(day: date, fetch=True, cache_dir: Path | None = None, today: date | None = None, opener=None):
    """Cached compact day; fetches once (only for finished days, i.e. before `today`). None when unavailable."""
    cache_dir = cache_dir or CACHE
    p = cache_dir / f"{day.isoformat()}.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    if not fetch or day >= (today or date.today()):
        return None
    try:
        d = fetch_day(day, opener)
    except Exception:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(d, separators=(",", ":"))); tmp.replace(p)
    return d


def load_range(lo: date, hi: date, fetch=True, cache_dir=None, sleep=0.3) -> dict:
    """{date: compact day} for lo..hi inclusive (days with no games are skipped)."""
    out = {}
    d = lo
    while d <= hi:
        cached = (cache_dir or CACHE) / f"{d.isoformat()}.json"
        day = load_day(d, fetch, cache_dir)
        if day is not None:
            out[d] = day
            if not cached.exists() and sleep: time.sleep(sleep)
        d += timedelta(days=1)
    return out


# ------------------------------------------------------------------ pure aggregations
def skater_fp(r: dict) -> float:
    p = SKATER_PTS
    pts = r["g"] + r["a"]
    v = p["g"] * r["g"] + p["a"] * r["a"] + p["ppp"] * r["ppp"] + p["shp"] * r["shp"] + p["sog"] * r["sog"] \
        + p["hit"] * r["hit"] + p["blk"] * r["blk"] + (p["hat"] if r["g"] >= 3 else 0)
    if r.get("pos") == "D":
        v += p["def"] * pts
    return round(v, 2)


def goalie_fp(r: dict) -> float:
    p = GOALIE_PTS
    return round(p["w"] * r["w"] - r["ga"] + p["sv"] * r["sv"] + p["so"] * r["so"] + p["otl"] * r["otl"], 2)


def team_rates(days: dict, before: date, prior_games: float = 10.0) -> tuple[dict, dict]:
    """Per-team per-game GA, SA, GF, SF from games before `before`, shrunk toward the league average
    with `prior_games` games. Returns ({team: {...,'gp'}}, league_avg)."""
    tot, gp = {}, {}
    for d, day in days.items():
        if d >= before:
            continue
        for t in day["teams"]:
            a = tot.setdefault(t["team"], {"ga": 0.0, "sa": 0.0, "gf": 0.0, "sf": 0.0})
            for k in a: a[k] += t[k]
            gp[t["team"]] = gp.get(t["team"], 0) + 1
    n = sum(gp.values())
    if not n:
        return {}, {}
    lg = {k: sum(a[k] for a in tot.values()) / n for k in ("ga", "sa", "gf", "sf")}
    out = {}
    for team, a in tot.items():
        g = gp[team]
        out[team] = {k: (a[k] + lg[k] * prior_games) / (g + prior_games) for k in a}
        out[team]["gp"] = g
    return out, lg


def game_roles(day: dict) -> dict:
    """{(gid, pid): {'pp1': 0/1, 'top': 0/1}} for one day's skaters (pp1: top-5 PP TOI on his team with
    PP TOI > 0; top: forwards top-6 / defense top-4 by EV TOI)."""
    out, groups = {}, {}
    for r in day["skaters"]:
        groups.setdefault((r["gid"], r["team"]), []).append(r)
    for _, rows in groups.items():
        pp = sorted([r for r in rows if (r.get("pp") or 0) > 0], key=lambda r: -r["pp"])[:5]
        pp_ids = {r["pid"] for r in pp}
        fw = sorted([r for r in rows if r.get("pos") in ("C", "L", "R")], key=lambda r: -(r.get("ev") or 0))
        df = sorted([r for r in rows if r.get("pos") == "D"], key=lambda r: -(r.get("ev") or 0))
        top = {r["pid"] for r in fw[:6]} | {r["pid"] for r in df[:4]}
        for r in rows:
            out[(r["gid"], r["pid"])] = {"pp1": int(r["pid"] in pp_ids), "top": int(r["pid"] in top)}
    return out


def norm_name(s: str | None) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " ".join("".join(ch if ch.isalnum() or ch == " " else " " for ch in s).split())


def last_name_key(s: str | None) -> str:
    n = norm_name(s).split()
    return n[-1] if n else ""
