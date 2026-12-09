"""Offline tests for player_overrides.py and lineup_sanity.py (2026-12-09). No network, no ESPN writes."""
import sys
from datetime import date
from pathlib import Path
from fh_companion import player_overrides as PO
from fh_companion import lineup_sanity as LS

fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

D = date(2026, 12, 9)
# 1. override with no expiry is rejected (ignored + warning)
valid, warns = PO.parse({"overrides": [{"player": "No Expiry Guy", "action": "force_bench"}]})
check("override with no expiry is rejected", valid == [] and len(warns) == 1 and "no expiry" in warns[0])
check("rejected override never applies", PO.action_for("No Expiry Guy", valid, D) is None)

# 2. expired override is ignored; unexpired applies
valid, warns = PO.parse({"overrides": [
    {"player": "Old Bench", "action": "force_bench", "until": "2026-12-08"},
    {"player": "Edge Bench", "action": "force_bench", "until": "2026-12-09"},
    {"player": "Return Guy", "action": "force_start", "until_healthy": True}]})
check("valid overrides parsed without warnings", len(valid) == 3 and warns == [])
check("expired override is ignored", PO.action_for("Old Bench", valid, D) is None)
check("until date is inclusive", PO.action_for("Edge Bench", valid, D) == "force_bench")
hurt = {"name": "Return Guy", "inj": "INJURY_RESERVE", "injured": True}
well = {"name": "Return Guy", "inj": "ACTIVE", "injured": False}
check("until_healthy applies while injured", PO.action_for("Return Guy", valid, D, hurt) == "force_start")
check("until_healthy inactive once healthy", PO.action_for("Return Guy", valid, D, well) is None)

# legacy plain-name lists (never_start / force_start) carry no expiry, so they are ignored with a warning
_saved = dict(PO.CFG)
try:
    PO.CFG.clear(); PO.CFG.update(_saved, never_start=["Legacy Bench"], force_start=[])
    lv, lw = PO.load(path=Path("/nonexistent/player_overrides.json"))
    check("legacy never_start names without expiry are ignored with a warning", lv == [] and any("no expiry" in w for w in lw))
finally:
    PO.CFG.clear(); PO.CFG.update(_saved)

# 3. sanity check catches a healthy benched player with an open slot (fixture shaped like Dec 10 2026)
C, LW, RW, D_, G, UTIL = 0, 1, 2, 4, 5, 6
slots = {C: 3, LW: 3, RW: 3, D_: 5, G: 2, UTIL: 2}
def P(i, name, slot, elig, inj="ACTIVE", injured=False):
    return {"id": i, "name": name, "slot": slot, "elig": elig, "inj": inj, "injured": injured}
players = [
    P(1, "C1", C, [C]), P(2, "C2", C, [C]), P(3, "C3", C, [C]),
    P(4, "LW Jenner", LW, [C, LW]), P(5, "LW Pospisil", LW, [LW]),
    P(6, "RW Pinto", RW, [RW]), P(7, "RW Leonard", RW, [RW]), P(8, "RW Johnson", RW, [LW, RW]),
    P(9, "D1", D_, [D_]), P(10, "D2", D_, [D_]), P(11, "D3", D_, [D_]), P(12, "D4", D_, [D_]), P(13, "D5", D_, [D_]),
    P(14, "UTIL Brown (no game)", UTIL, [RW, UTIL]), P(15, "UTIL Moore", UTIL, [D_, UTIL]),
    P(16, "G1", G, [G]), P(17, "G2", G, [G]),
    P(18, "Bench Star", 7, [LW, RW, UTIL]),
    P(19, "Hurt Guy", 7, [C], inj="OUT", injured=True),
    P(20, "No Game Bench", 7, [C]),
    P(21, "IR Guy", 8, [C], inj="INJURY_RESERVE", injured=True),
]
games = {14: False, 20: False}
vals = {18: 3.305, 5: 2.8, 4: 3.255}
info = {}
for p in players:
    if p["slot"] == 8: continue
    has = games.get(p["id"], True)
    forced = p["inj"] in ("OUT", "INJURY_RESERVE", "SUSPENSION") or p["injured"]
    info[p["id"]] = dict(has=has, locked=False, forced=forced, w=vals.get(p["id"], 3.0) if has else 0.0)
probs = LS.find_problems(players, info, slots, [], D)
names = [p["player"] for p in probs]
check("sanity flags healthy benched Bench Star with an open LW slot " + str([(p["player"], p["kind"], p["detail"]) for p in probs]),
      "Bench Star" in names and any(p["kind"] == "empty_slot" for p in probs if p["player"] == "Bench Star"))
check("injured / no-game bench players are not flagged", "Hurt Guy" not in names and "No Game Bench" not in names)

players2 = [dict(p) for p in players]
players2.append(P(22, "LW Extra", LW, [LW]))
info[22] = dict(has=True, locked=False, forced=False, w=2.5)
probs2 = LS.find_problems(players2, info, slots, [], D)
m = [p for p in probs2 if p["player"] == "Bench Star"]
check("sanity flags a lower-valued starter " + str([(p["kind"], p["detail"]) for p in m]), bool(m) and m[0]["kind"] == "lower_valued_starter")

ovr = PO.parse({"overrides": [{"player": "Bench Star", "action": "force_bench", "until": "2027-04-10"}]})[0]
probs3 = LS.find_problems(players, info, slots, ovr, D)
m = [p for p in probs3 if p["player"] == "Bench Star"]
check("override-caused bench is marked with the override", bool(m) and m[0]["override"] == "force_bench")

st = {}
check("first alert allowed", LS.alert_allowed(st, "2026-12-09"))
st = LS.record_alert(st, "2026-12-09")
check("second alert same day blocked", not LS.alert_allowed(st, "2026-12-09"))
check("next day allowed", LS.alert_allowed(st, "2026-12-10"))

from tests import test_no_adddrop as T
check("no ESPN write path in lineup_sanity", not T.write_calls(LS.__file__))
check("no ESPN write path in player_overrides", not T.write_calls(PO.__file__))
print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
