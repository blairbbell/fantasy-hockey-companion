"""context_model.py - per-game context multipliers for lineup values (opponent, back-to-backs, line roles).

Pure functions (unit tested, used by the backtest) plus `LiveContext`, which builds the inputs for the live
lineup run from the NHL stats cache (nhl_stats.py) and Daily Faceoff line combinations (line_combos.py).
Everything is behind lineup_model flags and fails soft: no data -> multiplier 1.0.

  opponent   skaters: 1 + opp_k_ga*(opp GA/G / league - 1) + opp_k_sa*(opp SA/G / league - 1)
             goalies: 1 + opp_k_gf_goalie*(opp GF/G / league - 1) + opp_k_sf_goalie*(opp SF/G / league - 1)
  b2b        - b2b_self if the player's team also played yesterday, + b2b_opp if the opponent did
             (goalie start odds already handle which goalie plays a back-to-back)
  line role  skaters: 1 + line_k_pp1*(PP1 now - season PP1 share) + line_k_top*(top-6 F/top-4 D now - season share)
             "now" = today's Daily Faceoff lines (fallback: his last game's NHL ice time); applied to today and
             tomorrow only.
Each multiplier is clamped to [ctx_mult_min, ctx_mult_max].
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from . import nhl_stats as N

CTX_KEYS = ("opp_adjust", "opp_k_ga", "opp_k_sa", "opp_k_gf_goalie", "opp_k_sf_goalie", "b2b_self", "b2b_opp",
            "line_signal", "line_k_pp1", "line_k_top", "ctx_mult_min", "ctx_mult_max")


def _clamp(m, cfg):
    return min(max(m, float(cfg.get("ctx_mult_min", 0.8))), float(cfg.get("ctx_mult_max", 1.2)))


def opp_mult(goalie: bool, opp: dict | None, lg: dict | None, self_b2b: bool, opp_b2b: bool, cfg: dict) -> float:
    if not cfg.get("opp_adjust"):
        return 1.0
    m = 1.0
    if opp and lg:
        if goalie:
            m += float(cfg.get("opp_k_gf_goalie", 0)) * (opp["gf"] / lg["gf"] - 1) \
                 + float(cfg.get("opp_k_sf_goalie", 0)) * (opp["sf"] / lg["sf"] - 1)
        else:
            m += float(cfg.get("opp_k_ga", 0)) * (opp["ga"] / lg["ga"] - 1) \
                 + float(cfg.get("opp_k_sa", 0)) * (opp["sa"] / lg["sa"] - 1)
    if self_b2b and not goalie:
        m -= float(cfg.get("b2b_self", 0))
    if opp_b2b:
        m += float(cfg.get("b2b_opp", 0))
    return round(_clamp(m, cfg), 4)


def role_mult(now: dict | None, base: dict | None, cfg: dict) -> float:
    """now = {'pp1': 0/1, 'top': 0/1}; base = {'pp1': share, 'top': share, 'n': games}."""
    if not cfg.get("line_signal") or not now or not base or not base.get("n"):
        return 1.0
    m = 1.0 + float(cfg.get("line_k_pp1", 0)) * (now["pp1"] - base["pp1"]) \
        + float(cfg.get("line_k_top", 0)) * (now["top"] - base["top"])
    return round(_clamp(m, cfg), 4)


def role_history(days: dict, before: date) -> tuple[dict, dict]:
    """From NHL days before `before`: (base {nhl_pid: {pp1 share, top share, n}}, last {nhl_pid: role in last game})."""
    acc, last = {}, {}
    for d in sorted(x for x in days if x < before):
        roles = N.game_roles(days[d])
        for r in days[d]["skaters"]:
            ro = roles.get((r["gid"], r["pid"]))
            if not ro: continue
            a = acc.setdefault(r["pid"], [0, 0, 0])
            a[0] += ro["pp1"]; a[1] += ro["top"]; a[2] += 1
            last[r["pid"]] = ro
    base = {pid: {"pp1": a[0] / a[2], "top": a[1] / a[2], "n": a[2]} for pid, a in acc.items()}
    return base, last


def name_index(days: dict) -> dict:
    """{(team, norm full name): nhl_pid} and {(team, last name): pid or None if ambiguous} from cached days."""
    idx = {}
    for d in sorted(days):
        for r in days[d]["skaters"] + days[d]["goalies"]:
            idx[(r["team"], N.norm_name(r["name"]))] = r["pid"]
    last = {}
    for (team, nm), pid in idx.items():
        k = (team, nm.split()[-1] if nm else "")
        last[k] = pid if k not in last or last[k] == pid else None
    return {"full": idx, "last": last}


def match_pid(idx: dict, team: str, name: str):
    nm = N.norm_name(name)
    pid = idx["full"].get((team, nm))
    if pid is None and nm:
        pid = idx["last"].get((team, nm.split()[-1]))
    if pid is None:  # traded: any team, full name, unique
        hits = {p for (t, n), p in idx["full"].items() if n == nm}
        pid = next(iter(hits)) if len(hits) == 1 else None
    return pid


class LiveContext:
    """Inputs for the live run. `mult(p, spid, sched, goalie)` -> combined multiplier for that day."""

    def __init__(self, cfg: dict, today: date | None = None, kit: Path | None = None, fetch: bool = True,
                 lines=None, log=None, season_start: date | None = None):
        self.cfg, self.today = cfg, today or date.today()
        self.season_start = season_start or _season_start()
        season_start = self.season_start
        self.log = log or (lambda m: None)
        self.days = N.load_range(season_start, self.today - timedelta(days=1), fetch=fetch, sleep=0.2)
        self.rates, self.lg = N.team_rates(self.days, self.today)
        self.base, self.last = role_history(self.days, self.today)
        self.idx = name_index(self.days)
        self.lines, self.lines_status = {}, "off"
        if cfg.get("line_signal"):
            if lines is None:
                from . import line_combos as LC
                cache = kit / "logs" / "line_combos_cache.json" if kit else None
                try:
                    if fetch:
                        lines, self.lines_status = LC.fetch_all(cache)
                    else:  # pre-game checks: cached lines only (no 32-page fetch minutes before puck drop)
                        lines, self.lines_status = LC.fetch_all(cache, fetch=_no_fetch, ttl=LC.MAX_STALE, sleep=0)
                except Exception as e:  # noqa: BLE001
                    lines, self.lines_status = {}, f"failed: {type(e).__name__}"
            else:
                self.lines_status = "given"
            self.lines = lines or {}
        self.log(f"context: nhl days={len(self.days)} teams={len(self.rates)} lines={self.lines_status} "
                 f"({len(self.lines)} teams)")

    def spid_date(self, spid):
        return (getattr(self, "season_start", None) or _season_start()) + timedelta(days=spid - 1)

    def role_now(self, team, name, pid):
        t = self.lines.get(team) or {}
        if t:
            ro = t.get(N.norm_name(name))
            if ro is None:
                ln = N.last_name_key(name)
                cands = [v for k, v in t.items() if k.split()[-1:] == [ln]]
                ro = cands[0] if len(cands) == 1 else None
            if ro is not None:
                return ro
            return {"pp1": 0, "top": 0} if t.get("_complete") else self.last.get(pid)
        return self.last.get(pid)

    def mult(self, p: dict, spid: int, sched: dict, goalie: bool) -> float:
        try:
            team_s = sched.get(str(p["pro"]), {})
            team = _nhl(team_s.get("abbrev"))
            opps = (team_s.get("opps") or {}).get(str(spid)) or []
            if not opps:
                return 1.0
            opp_s = sched.get(str(opps[0]), {})
            opp = _nhl(opp_s.get("abbrev"))
            self_b2b = bool(team_s.get("games", {}).get(str(spid - 1)))
            opp_b2b = bool(opp_s.get("games", {}).get(str(spid - 1)))
            m = opp_mult(goalie, self.rates.get(opp), self.lg, self_b2b, opp_b2b, self.cfg)
            d = self.spid_date(spid)
            if not goalie and self.cfg.get("line_signal") and self.today <= d <= self.today + timedelta(days=1):
                pid = match_pid(self.idx, team, p["name"])
                if pid is not None:
                    m *= role_mult(self.role_now(team, p["name"], pid), self.base.get(pid), self.cfg)
            return round(_clamp(m, self.cfg), 4)
        except Exception:  # noqa: BLE001 - context never breaks a lineup
            return 1.0


def _no_fetch(url, timeout=0):
    raise OSError("cache only")


def _season_start() -> date:
    try:
        from .config import CFG
        return date.fromisoformat(CFG["season_start"])
    except Exception:  # noqa: BLE001
        return date(2026, 9, 29)


def _nhl(abbr):
    from . import goalie_check as GC
    return GC.normalize_team(abbr)
