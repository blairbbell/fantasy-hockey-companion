"""Offline tests for pickup_planner (suggestions only). Synthetic pull like the digest test; no network."""
import sys
from datetime import date
from fh_companion import pickup_digest as PD, lineup_model as LM, pickup_planner as PP
PD.NEVER_START.clear(); PD.NEVER_START.add("Never Starter"); PD.FORCE_START.clear(); PD.FORCE_START.add("Force Starter")
PD.NEVER_DROP.update({"Never Starter", "Force Starter"}); PD.ADDS_MAX = 4
fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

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

def main():
    cfg = LM.config()
    d = PD.parse(pull())
    p = PP.plan(d, cfg, MON)
    check(f"Monday plan covers 7 days with 4 adds ({len(p['spids'])}, {p['adds_left']})", len(p["spids"]) == 7 and p["adds_left"] == 4)
    check(f"plan beats no moves ({p['base_pts']} -> {p['plan_pts']})", p["moves"] and p["plan_pts"] > p["base_pts"])
    check("first move adds Hot FA", p["moves"][0]["add"] == "Hot FA")
    bad = ("Never Starter", "Hurt Star", "IR Guy", "Force Starter")
    check("never drops never-start/force-start/injured/IR, never adds an injured FA",
          all(m["drop"] not in bad and m["add"] != "Injured FA" for m in p["moves"]))
    check("each move gains >= 1 pt and has positive rest-of-season gain", all(m["gain"] >= 1.0 and m["ros_gain"] > 0 for m in p["moves"]))
    check("no player added twice", len({m["add"] for m in p["moves"]}) == len(p["moves"]))
    p4 = PP.plan(PD.parse(pull(used=4)), cfg, MON)
    check("no adds left -> no plan", p4["moves"] == [] and "No adds left" in PP.message(p4, MON))
    p3 = PP.plan(PD.parse(pull(used=3)), cfg, MON)
    check("respects adds left", len(p3["moves"]) <= 1)
    msg = PP.message(p, MON)
    check("message shows expected gain vs no moves, suggestions only", "Expected vs no moves: +" in msg and "Suggestions only" in msg)
    check("material: same plan is not material", not PP.material(p, p))
    check("material: a different plan with gain is material", PP.material(p, {"moves": []}) == (p["plan_pts"] - p["base_pts"] >= PP.MATERIAL))
    check("material: empty new plan is never material", not PP.material({"moves": [], "adds_left": 2, "plan_pts": 0, "base_pts": 0}, p))
    src = open(PP.__file__).read()
    check("no transaction code in planner", "post_tx" not in src and "espn_common" not in src)
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
