"""Offline tests for pickup_digest (suggestions only). Synthetic pull; no network, no notifications."""
import sys
from datetime import date
from fh_companion import pickup_digest as PD, lineup_model as LM
PD.NEVER_START.clear(); PD.NEVER_START.add("Never Starter"); PD.NEVER_DROP.add("Never Starter"); PD.ADDS_MAX = 4
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    MON = date(2026, 12, 7); SP = PD.spid_of(MON)
    def player(pid, name, elig, pro, pg, gp=20, inj="ACTIVE"):
        st = {"34": gp}
        return {"id": pid, "fullName": name, "eligibleSlots": elig, "proTeamId": pro, "injuryStatus": inj, "injured": inj in ("OUT", "INJURY_RESERVE"),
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
    check("message: numbered add/drop lines with weekly gain", "1. Add Hot FA" in msg and "/ drop Ok C" in msg and "pts this week" in msg)
    from tests import test_no_adddrop as T
    check("no ESPN write path in pickup_digest", not T.write_calls(PD.__file__))
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
