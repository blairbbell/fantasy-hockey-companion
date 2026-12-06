"""Offline tests for ir_moves (automatic IR moves, BN<->IR only; never a drop). No network."""
import sys
from fh_companion import ir_moves as M, espn_common as ec
M.PREFER_FIRST[:] = ["Charlie First"]; M.NEVER_TO_IR.clear(); M.NEVER_TO_IR.add("Force Starter")
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    _n = [0]
    def P(slot, name, inj="ACTIVE", elig=(0, 7, 8), locked=False):
        _n[0] += 1
        return {"id": _n[0], "name": name, "slot": slot, "inj": inj, "elig": list(elig), "locked": locked}
    def names(ms): return [(m["name"], m["from"], m["to"]) for m in ms]
    IR, BN = 8, 7

    # open IR slot + injured bench players: first-choice player first
    ps = [P(IR, "Alpha", "INJURY_RESERVE"), P(BN, "Bravo", "OUT"), P(BN, "Charlie First", "INJURY_RESERVE"), P(BN, "Delta", "INJURY_RESERVE"), P(0, "Echo")]
    m, a = M.plan_moves(ps, 2, 6)
    check("open slot -> first-choice player moves BN->IR", names(m) == [("Charlie First", BN, IR)] and not a)
    # IR full and everyone injured -> nothing
    ps = [P(IR, "Alpha", "INJURY_RESERVE"), P(IR, "Bravo", "OUT"), P(BN, "Charlie First", "INJURY_RESERVE")]
    check("IR full -> no moves, no alerts", M.plan_moves(ps, 2, 6) == ([], []))
    # two open slots, three hurt: first-choice player then INJURY_RESERVE before OUT
    ps = [P(BN, "Zed", "OUT"), P(BN, "Yan", "INJURY_RESERVE"), P(BN, "Charlie First", "INJURY_RESERVE")]
    m, a = M.plan_moves(ps, 2, 6)
    check("two open slots fill first-choice player then IR-tagged first", [x[0] for x in names(m)] == ["Charlie First", "Yan"])
    # cleared player swaps with an injured bench player (no roster spot needed, even with a full bench)
    ps = [P(IR, "Alpha", "ACTIVE"), P(IR, "Bravo", "INJURY_RESERVE")] + [P(BN, f"B{i}") for i in range(5)] + [P(BN, "Charlie First", "INJURY_RESERVE")]
    m, a = M.plan_moves(ps, 2, 6)
    check("cleared player out of IR swaps for first-choice player on a full bench", names(m) == [("Alpha", IR, BN), ("Charlie First", BN, IR)] and not a)
    # cleared player, nobody hurt, bench has room -> moved out
    ps = [P(IR, "Alpha", "DAY_TO_DAY"), P(IR, "Bravo", "INJURY_RESERVE")] + [P(BN, f"B{i}") for i in range(3)]
    m, a = M.plan_moves(ps, 2, 6)
    check("cleared player moves to bench when there is room", names(m) == [("Alpha", IR, BN)] and not a)
    # cleared player, bench full, nobody hurt -> alert, NO move (would need a drop)
    ps = [P(IR, "Alpha", "ACTIVE"), P(IR, "Bravo", "INJURY_RESERVE")] + [P(BN, f"B{i}") for i in range(6)]
    m, a = M.plan_moves(ps, 2, 6)
    check("bench full -> no move, alert instead", m == [] and len(a) == 1 and "drop" in a[0] and "Alpha" in a[0])
    # a move out of IR frees a slot that an injured bench player takes (bench has room)
    ps = [P(IR, "Alpha", "ACTIVE"), P(IR, "Bravo", "INJURY_RESERVE"), P(BN, "Zed", "OUT")]
    m, a = M.plan_moves(ps, 2, 6)
    check("hurt bench player and cleared player: swap", names(m) == [("Alpha", IR, BN), ("Zed", BN, IR)])
    # Force-start player (force start) is never moved into IR; non-IR-eligible and locked players are skipped; active players untouched
    ps = [P(BN, "Force Starter", "INJURY_RESERVE"), P(BN, "NoIR", "OUT", elig=(0, 7)), P(BN, "Locked", "OUT", locked=True), P(0, "Starter", "OUT")]
    check("Force-start player / non-IR-eligible / locked / active players never moved to IR", M.plan_moves(ps, 2, 6) == ([], []))
    check("day-to-day bench player is not IR-eligible", M.plan_moves([P(BN, "Dtd", "DAY_TO_DAY")], 2, 6) == ([], []))
    # every planned move is BN<->IR only
    import random
    random.seed(7)
    ok = True
    for _ in range(300):
        ps = [P(random.choice([0, 4, 5, 7, 7, 8]), f"P{i}", random.choice(["ACTIVE", "OUT", "INJURY_RESERVE", "DAY_TO_DAY", None])) for i in range(random.randint(4, 14))]
        m, a = M.plan_moves(ps, 2, 6)
        ok &= all({x["from"], x["to"]} == {BN, IR} for x in m)
        ir_after = sum(1 for p in ps if p["slot"] == IR) + sum(1 for x in m if x["to"] == IR) - sum(1 for x in m if x["from"] == IR)
        bn_after = sum(1 for p in ps if p["slot"] == BN) + sum(1 for x in m if x["to"] == BN) - sum(1 for x in m if x["from"] == BN)
        bn_before = sum(1 for p in ps if p["slot"] == BN)
        ok &= ir_after <= max(2, sum(1 for p in ps if p["slot"] == IR)) and (bn_after <= 6 or bn_after <= bn_before)
    check("300 random rosters: only BN<->IR, never over IR capacity, never over bench size", ok)
    # payload: type by period, IR->BN item first, passes the guard only with allow_ir
    mv = [{"id": 2, "name": "B", "from": BN, "to": IR}, {"id": 3, "name": "A", "from": IR, "to": BN}]
    pay = M.payload_for(mv, 70, 69, ec.TEAM)
    check("future period uses FUTURE_ROSTER, current uses ROSTER", pay["type"] == "FUTURE_ROSTER" and M.payload_for(mv, 69, 69, ec.TEAM)["type"] == "ROSTER")
    check("out-of-IR item is first; items are LINEUP only", pay["items"][0]["toLineupSlotId"] == BN and all(i["type"] == "LINEUP" for i in pay["items"]))
    slots = {2: BN, 3: IR}
    check("payload passes guard with allow_ir", ec.guard_lineup_payload(pay, slots, allow_ir=True))
    try: ec.guard_lineup_payload(pay, slots); check("payload refused without allow_ir", False)
    except ec.GuardRefused: check("payload refused without allow_ir", True)
    from tests import test_no_adddrop as T
    check("ir_moves only writes through post_tx", T.write_calls(M.__file__) == ["call post_tx()"])
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
