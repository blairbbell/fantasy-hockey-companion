"""Offline tests for pickup_digest (suggestions only). Synthetic pull; no network, no notifications."""
import sys
from datetime import date
from fh_companion import pickup_digest as PD, lineup_model as LM
PD.NEVER_START.clear(); PD.NEVER_START.add("Never Starter"); PD.NEVER_DROP.update({"Never Starter", "Never Dropper"}); PD.ADDS_MAX = 4
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    MON = date(2026, 12, 7); SP = PD.spid_of(MON)
    def player(pid, name, elig, pro, pg, gp=20, inj="ACTIVE", own=10.0):
        st = {"34": gp}
        return {"id": pid, "fullName": name, "eligibleSlots": elig, "proTeamId": pro, "injuryStatus": inj, "injured": inj in ("OUT", "INJURY_RESERVE"), "ownership": {"percentOwned": own},
                "stats": [{"id": "002027", "appliedTotal": pg * gp, "stats": st}, {"id": "002026", "appliedTotal": pg * 80, "stats": {"34": 80}},
                          {"id": "102027", "appliedTotal": pg * 80, "stats": {"34": 80}}]}
    C = [0, 3, 6, 7]
    roster = [(0, player(1, "Good C", C, 1, 3.0)), (0, player(2, "Ok C", C, 1, 2.0)), (0, player(3, "Weak C", C, 2, 0.5)),
              (7, player(4, "Never Starter", C, 2, 0.1)), (7, player(5, "Hurt Star", C, 1, 3.5, inj="OUT")), (8, player(6, "IR Guy", C, 1, 3.0, inj="INJURY_RESERVE"))]
    fa = [player(100, "Hot FA", C, 1, 2.6), player(101, "Cold FA", C, 2, 0.2), player(102, "Injured FA", C, 1, 4.0, inj="OUT")]
    pro = [{"id": 1, "abbrev": "AAA", "proGamesByScoringPeriod": {str(SP + i): [{"date": 0}] for i in range(0, 7, 2)}},
           {"id": 2, "abbrev": "BBB", "proGamesByScoringPeriod": {str(SP + 1): [{"date": 0}]}}]
    def pull(used=0):
        return {"league": {"j": {"status": {"currentMatchupPeriod": 10, "latestScoringPeriod": SP},
                "settings": {"rosterSettings": {"lineupSlotCounts": {"0": 2, "7": 6, "8": 2}}},
                "teams": [{"id": PD.TEAM, "transactionCounter": {"matchupAcquisitionTotals": {"10": used}},
                           "roster": {"entries": [{"lineupSlotId": s, "playerPoolEntry": {"player": p, "status": "ONTEAM"}} for s, p in roster]}}]}},
                "fa": {"bySeason": {"j": {"players": [{"player": p, "onTeamId": 0, "status": "FREEAGENT"} for p in fa]}}},
                "pro": {"settings": {"proTeams": pro}}}
    cfg = LM.config()
    d = PD.parse(pull())
    check("parse: adds used, slots, FA list", d["adds_used"] == 0 and d["slots"] == {0: 2} and len(d["fa"]) == 3)
    spids, left, sug = PD.suggest(d, cfg, MON)
    check(f"Monday covers 7 days, 4 adds left ({len(spids)}, {left})", len(spids) == 7 and left == 4)
    # Ok C (same team/schedule as Good C) is the redundant one; Weak C still fills the one night AAA is off
    check(f"top suggestion adds Hot FA / drops the redundant Ok C ({sug[:1]})", sug and sug[0]["add"] == "Hot FA" and sug[0]["drop"] == "Ok C" and sug[0]["gain"] > 0)
    check("never drops never-start, injured or IR players", all(s["drop"] not in ("Never Starter", "Hurt Star", "IR Guy") for s in sug))
    check("never adds an injured FA", all(s["add"] != "Injured FA" for s in sug))
    check("numbered 1..n, no player twice", [s["n"] for s in sug] == list(range(1, len(sug) + 1)) and len({s["add"] for s in sug}) == len(sug))
    _, left3, sug3 = PD.suggest(PD.parse(pull(used=3)), cfg, MON)
    check("respects adds left (3 used -> at most 1)", left3 == 1 and len(sug3) <= 1)
    _, left4, sug4 = PD.suggest(PD.parse(pull(used=4)), cfg, MON)
    check("no adds left -> no suggestions", left4 == 0 and sug4 == [] and "No adds left" in PD.message(sug4, left4, MON))
    msg = PD.message(sug, left, MON)
    check("message: add/drop line with ownership, rank, weekly and rest-of-season gain",
          "1. Add Hot FA" in msg and "/ drop Ok C (10% owned, #4 of 6 rest of season)" in msg and "pts this week, +" in msg and "rest of season" in msg)
    check("suggestion carries ros_gain > 0 and the drop's ownership/rank", sug[0]["ros_gain"] > 0 and sug[0]["drop_own"] == 10.0 and sug[0]["drop_rank"] == 4)

    # ---- drop protection rules ----
    def rp(name, pid, own=10.0, inj="ACTIVE", slot=0, pro=1):
        return {"id": pid, "name": name, "own": own, "inj": inj, "injured": inj in ("OUT", "INJURY_RESERVE"), "slot": slot, "pro": pro}
    R = [rp(f"Star{i}", i, own=10.0) for i in range(1, 5)] + [rp("Low1", 11), rp("Low2", 12), rp("Low3", 13), rp("Low4", 14)]
    ROS = {1: 100, 2: 90, 3: 80, 4: 70, 11: 40, 12: 30, 13: 20, 14: 10}      # 8 players -> top half = ranks 1..4
    P = PD.protection(R, ROS)
    check("(c) top half by rest-of-season points is protected, bottom half is droppable",
          all(P[i] for i in (1, 2, 3, 4)) and not any(P[i] for i in (11, 12, 13, 14)) and any("top half" in w for w in P[1]))
    R2 = [dict(p) for p in R]; R2[4]["own"] = 50.1; R2[5]["own"] = 50.0; R2[6]["own"] = None
    P2 = PD.protection(R2, ROS)
    check("(b) above 50% owned is protected", any("owned" in w for w in P2[11]))
    check("(b) exactly 50% is not protected", P2[12] == [])
    check("(b) unknown ownership is protected (fail safe)", any("unknown" in w for w in P2[13]))
    R3 = [dict(p) for p in R]; R3[0]["inj"] = "OUT"; R3[0]["injured"] = True; R3[1]["slot"] = 8; R3[2]["inj"] = "DAY_TO_DAY"
    P3 = PD.protection(R3, ROS)
    check("(d) injured / IR / day-to-day players that would rank in the top half are protected", all(any("while injured" in w for w in P3[i]) for i in (1, 2, 3)))
    R4 = [dict(p) for p in R]; R4[7]["inj"] = "OUT"; R4[7]["injured"] = True
    check("(d) a hurt low-ranked player is not protected by rank (and is still never a drop candidate in suggest)", PD.protection(R4, ROS)[14] == [])
    R6 = [rp("Never Dropper", 31, own=10.0, inj="INJURY_RESERVE", slot=7)] + R
    P6 = PD.protection(R6, {**ROS, 31: 1})
    check("(a) a never_drop name is protected even last by rest-of-season value, low owned and injured", any("never-drop" in w for w in P6[31]))
    R5 = [rp("Never Starter", 21), rp("Never Dropper", 22)] + R
    P5 = PD.protection(R5, {**ROS, 21: 1, 22: 1})
    check("(a) never_start and never_drop names are protected even at the bottom of the roster", any("never-drop" in w for w in P5[21]) and any("never-drop" in w for w in P5[22]))
    # end to end: a >50% owned low-value player is never suggested, an unprotected one is
    roster_hi = [(0, player(1, "Good C", C, 1, 3.0)), (0, player(2, "Ok C", C, 1, 2.0, own=60.0)), (0, player(3, "Weak C", C, 2, 0.5, own=75.0)),
                 (7, player(4, "Never Starter", C, 2, 0.1)), (7, player(5, "Hurt Star", C, 1, 3.5, inj="OUT")), (8, player(6, "IR Guy", C, 1, 3.0, inj="INJURY_RESERVE"))]
    roster_bak = list(roster); roster[:] = roster_hi
    _, _, sug_hi = PD.suggest(PD.parse(pull()), cfg, MON)
    check(f"over-50% owned players are never suggested as drops ({[x['drop'] for x in sug_hi]})", all(x["drop"] not in ("Ok C", "Weak C") for x in sug_hi))
    roster[:] = roster_bak
    # rest-of-season gate: weekly gain but the drop is better over the season -> no suggestion
    pro_bak = [dict(t) for t in pro]
    pro[0]["proGamesByScoringPeriod"] = {**pro[0]["proGamesByScoringPeriod"], **{str(SP + 30 + i): [{"date": 0}] for i in range(0, 60)}}
    pro.append({"id": 3, "abbrev": "CCC", "proGamesByScoringPeriod": {str(SP + i): [{"date": 0}] for i in range(7)}})
    roster[2] = (0, player(3, "Weak C", C, 2, 0.5, own=60.0))     # only Ok C is droppable here
    fa_bak = list(fa); fa[:] = [player(103, "Sprint FA", C, 3, 2.3)]
    _, _, sug_ros = PD.suggest(PD.parse(pull()), cfg, MON)
    check(f"swap with a weekly gain but a lower rest-of-season total is not suggested ({sug_ros})", sug_ros == [])
    fa[:] = fa_bak; pro[:] = pro_bak; roster[:] = roster_bak
    from tests import test_no_adddrop as T
    check("no ESPN write path in pickup_digest", not T.write_calls(PD.__file__))
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
