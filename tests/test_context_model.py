"""Offline tests for context_model / line_combos / nhl_stats aggregations and the set_lineups hook. No network."""
import json, sys, tempfile
from datetime import date, timedelta
from pathlib import Path
from fh_companion import context_model as CM, line_combos as LC, nhl_stats as N, lineup_model as LM

_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    ON = LM.config({"opp_adjust": True, "opp_k_ga": 0.2, "opp_k_sa": 0.5, "b2b_self": 0.03, "b2b_opp": 0.06,
                    "opp_k_gf_goalie": -0.6, "opp_k_sf_goalie": -0.2, "line_signal": True, "line_k_pp1": 0.15, "line_k_top": 0.1})
    OFF = LM.config()
    lg = {"ga": 3.0, "sa": 30.0, "gf": 3.0, "sf": 30.0}
    weak = {"ga": 3.6, "sa": 33.0, "gf": 2.4, "sf": 27.0}

    check("flags off -> 1.0 (opp)", CM.opp_mult(False, weak, lg, True, True, OFF) == 1.0)
    check("flags off -> 1.0 (role)", CM.role_mult({"pp1": 1, "top": 1}, {"pp1": 0, "top": 0, "n": 10}, OFF) == 1.0)
    m = CM.opp_mult(False, weak, lg, False, False, ON)
    check(f"skater vs weak defense > 1 ({m})", abs(m - (1 + 0.2 * 0.2 + 0.5 * 0.1)) < 1e-6)
    check("skater own back-to-back lowers", CM.opp_mult(False, weak, lg, True, False, ON) < m)
    check("opponent back-to-back raises", CM.opp_mult(False, weak, lg, False, True, ON) > m)
    g = CM.opp_mult(True, weak, lg, True, False, ON)
    check(f"goalie vs weak offense > 1 and ignores own b2b ({g})", abs(g - (1 + -0.6 * -0.2 + -0.2 * -0.1)) < 1e-6)
    big = LM.config({"opp_adjust": True, "opp_k_ga": 5.0})
    check("clamped to ctx_mult_max", CM.opp_mult(False, weak, lg, False, False, big) == 1.2)
    check("missing opponent data -> only b2b", CM.opp_mult(False, None, lg, True, False, ON) == round(1 - 0.03, 4))
    r = CM.role_mult({"pp1": 1, "top": 1}, {"pp1": 0.2, "top": 0.5, "n": 12}, ON)
    check(f"promoted to PP1/top-6 raises ({r})", abs(r - (1 + 0.15 * 0.8 + 0.1 * 0.5)) < 1e-6)
    check("demoted lowers", CM.role_mult({"pp1": 0, "top": 0}, {"pp1": 1, "top": 1, "n": 12}, ON) < 1)
    check("no base games -> 1.0", CM.role_mult({"pp1": 1, "top": 1}, {"pp1": 0, "top": 0, "n": 0}, ON) == 1.0)

    def sk(gid, pid, name, team, opp, pos, ev, pp, g=0, a=0, sog=0):
        return {"gid": gid, "pid": pid, "name": name, "team": team, "opp": opp, "pos": pos, "g": g, "a": a, "ppp": 0, "shp": 0,
                "sog": sog, "hit": 0, "blk": 0, "toi": ev + pp, "ev": ev, "pp": pp}
    day1 = {"teams": [{"gid": 1, "team": "AAA", "opp": "BBB", "home": True, "gf": 4, "ga": 1, "sf": 35, "sa": 20},
                      {"gid": 1, "team": "BBB", "opp": "AAA", "home": False, "gf": 1, "ga": 4, "sf": 20, "sa": 35}],
            "skaters": [sk(1, 10 + i, f"Fwd {i}", "AAA", "BBB", "C", 1000 - i * 50, 200 - i * 20) for i in range(9)]
                       + [sk(1, 30 + i, f"Def {i}", "AAA", "BBB", "D", 1200 - i * 50, 100 - i * 30 if i < 3 else 0) for i in range(6)],
            "goalies": []}
    roles = N.game_roles(day1)
    check("PP1 = top-5 PP time", sum(v["pp1"] for v in roles.values()) == 5 and roles[(1, 10)]["pp1"] == 1)
    check("top-6 F + top-4 D", sum(v["top"] for v in roles.values()) == 10 and roles[(1, 16)]["top"] == 0 and roles[(1, 33)]["top"] == 1)
    check("defense points bonus in FP", N.skater_fp(sk(1, 1, "x", "A", "B", "D", 0, 0, g=1, a=1, sog=2)) == round(3 + 2 + 0.6 + 0.5 * 2, 2))
    check("hat trick bonus", N.skater_fp(sk(1, 1, "x", "A", "B", "C", 0, 0, g=3)) == 10)
    check("goalie FP", N.goalie_fp({"w": 1, "ga": 2, "sv": 30, "so": 0, "otl": 0}) == 8.0)
    rates, L = N.team_rates({date(2026, 11, 1): day1}, date(2026, 11, 2), prior_games=1)
    check("team rates shrink to league mean", abs(rates["BBB"]["ga"] - (4 + 2.5) / 2) < 1e-9 and L["ga"] == 2.5)
    check("rates exclude games on/after the date", N.team_rates({date(2026, 11, 1): day1}, date(2026, 11, 1))[0] == {})
    base, last = CM.role_history({date(2026, 11, 1): day1}, date(2026, 11, 2))
    check("role history share + last game", base[10]["pp1"] == 1.0 and base[10]["n"] == 1 and last[16]["top"] == 0)
    idx = CM.name_index({date(2026, 11, 1): day1})
    check("name match full / last / accent", CM.match_pid(idx, "AAA", "Fwd 3") == 13 and N.norm_name("Pierre-Édouard Bellemare") == "pierre edouard bellemare")

    # line combos parser + cache fallback
    page = {"props": {"pageProps": {"sortedTeams": [{"slug": "tampa-bay-lightning"}], "combinations": {"teamAbbreviation": "TB", "players": (
        [{"name": f"F{i}", "groupIdentifier": f"f{i // 3 + 1}"} for i in range(12)] + [{"name": f"D{i}", "groupIdentifier": f"d{i // 2 + 1}"} for i in range(6)]
        + [{"name": n, "groupIdentifier": "pp1"} for n in ("F0", "F1", "F2", "D0", "F7")])}}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(page) + "</script>"
    abbr, ro, slugs = LC.parse_page(html)
    check("DF parse: TB->TBL, PP1, top-6, complete", abbr == "TBL" and ro["f7"]["pp1"] == 1 and ro["f7"]["top"] == 0 and ro["f5"]["top"] == 1 and ro.get("_complete"))
    check("DF parse: no __NEXT_DATA__ -> empty", LC.parse_page("<html></html>") == (None, {}, []))
    with tempfile.TemporaryDirectory() as td:
        cp = Path(td) / "lc.json"
        teams, st = LC.fetch_all(cp, fetch=lambda u, timeout=20: html.replace('"TB"', '"' + u.split("/")[-2][:3].upper() + '"'), sleep=0)
        check(f"fetch_all ok + cached ({st})", st.startswith("ok") and cp.exists())
        def boom(u, timeout=20): raise OSError("down")
        t2, st2 = LC.fetch_all(cp, fetch=boom, now=__import__("time").time() + 4 * 3600, sleep=0)
        check(f"source down -> stale cache ({st2})", t2 == teams and "stale" in st2)
        t3, st3 = LC.fetch_all(Path(td) / "none.json", fetch=boom, sleep=0)
        check(f"source down, no cache -> empty ({st3})", t3 == {})

    # LiveContext.mult with prepared inputs (no network)
    ctx = CM.LiveContext.__new__(CM.LiveContext)
    ctx.cfg, ctx.today, ctx.log = ON, date(2026, 12, 5), (lambda m: None)
    ctx.rates, ctx.lg = {"BBB": weak, "AAA": lg}, lg
    ctx.base, ctx.last = {13: {"pp1": 0.0, "top": 0.0, "n": 10}}, {13: {"pp1": 1, "top": 1}}
    ctx.idx = idx; ctx.lines = {}
    spid = (date(2026, 12, 5) - date(2026, 9, 29)).days + 1
    sched = {"1": {"abbrev": "AAA", "games": {str(spid): [1]}, "opps": {str(spid): [2]}},
             "2": {"abbrev": "BBB", "games": {str(spid): [1], str(spid - 1): [1]}, "opps": {str(spid): [1]}}}
    mm = ctx.mult({"pro": 1, "name": "Fwd 3"}, spid, sched, False)
    exp = min(CM.opp_mult(False, weak, lg, False, True, ON) * CM.role_mult({"pp1": 1, "top": 1}, ctx.base[13], ON), 1.2)
    check(f"LiveContext.mult combines opp, b2b and role ({mm})", abs(mm - round(exp, 4)) < 1e-4)
    check("role not applied 3+ days out", ctx.mult({"pro": 1, "name": "Fwd 3"}, spid + 3, sched, False) == 1.0)
    check("no game / bad input -> 1.0", ctx.mult({"pro": 99, "name": "x"}, spid, sched, False) == 1.0)
    ctx.lines = {"AAA": {"fwd 3": {"pp1": 0, "top": 0}, "_complete": True}}
    check("Daily Faceoff role overrides last game", ctx.mult({"pro": 1, "name": "Fwd 3"}, spid, sched, False) < mm)

    # set_lineups hook: off by default, and a context multiplier can flip a close call
    from fh_companion import set_lineups as SL
    check("live config has context off by default", not LM.DEFAULTS["opp_adjust"] and not LM.DEFAULTS["line_signal"])
    SL.MODEL = dict(SL.MODEL, opp_adjust=False, line_signal=False)
    check("ctx_mult is 1.0 when flags off", SL.ctx_mult({"pro": 1, "name": "Fwd 3", "elig": [0]}, spid, sched) == 1.0)
    SL._CTX.update(built=True, obj=ctx); SL.MODEL = dict(SL.MODEL, opp_adjust=True, line_signal=True)
    pl = [{"id": 1, "slot": 0, "name": "Fwd 3", "elig": [0, 7], "pro": 1, "inj": None, "injured": False},
          {"id": 2, "slot": 7, "name": "Other", "elig": [0, 7], "pro": 3, "inj": None, "injured": False}]
    sched["3"] = {"abbrev": "CCC", "games": {str(spid): [1]}, "opps": {str(spid): [4]}}
    sched["4"] = {"abbrev": "DDD", "games": {str(spid): [1]}, "opps": {str(spid): [3]}}
    vinfo = {1: {}, 2: {}}
    d, info = SL.optimize(pl, spid, sched, {1: 2.0, 2: 2.1}, 0, spid - 5, {0: 1}, 6, vinfo=vinfo)
    check(f"context flips a close call (w={info[1]['w']} vs {info[2]['w']})", d[1] == 0 and d[2] == 7)
    SL.MODEL = dict(SL.MODEL, opp_adjust=False, line_signal=False)
    d, info = SL.optimize(pl, spid, sched, {1: 2.0, 2: 2.1}, 0, spid - 5, {0: 1}, 6, vinfo=vinfo)
    check("flags off -> original call", d[2] == 0 and d[1] == 7)
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
