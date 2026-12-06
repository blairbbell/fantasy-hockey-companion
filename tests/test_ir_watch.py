"""Offline tests for ir_watch.plan (read-only IR suggestions)."""
import sys
from fh_companion import ir_watch as W
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    def pull(entries, n_ir=2):
        return {"league": {"j": {"settings": {"rosterSettings": {"lineupSlotCounts": {"8": n_ir}}},
                "teams": [{"id": W.TEAM, "roster": {"entries": [{"lineupSlotId": s, "playerPoolEntry": {"player": {"fullName": n, "injuryStatus": i}}} for s, n, i in entries]}}]}}}
    full = [(8, "Alpha Center", "INJURY_RESERVE"), (8, "Bravo Wing", "INJURY_RESERVE"), (7, "Charlie First", "INJURY_RESERVE"),
            (7, "Able Defense", "INJURY_RESERVE"), (7, "Echo Forward", "OUT"), (0, "Foxtrot Healthy", "ACTIVE")]
    W.PREFER_FIRST[:] = ["Charlie First"]   # config ir_first: this name takes the next open slot
    check("IR full and all injured -> nothing", W.plan(pull(full)) == [])
    open_slot = [e for e in full if e[1] != "Bravo Wing"]
    p = W.plan(pull(open_slot))
    check(f"open slot -> ir_first name first ({p})", p == ["Move Charlie First (INJURY_RESERVE) into the open IR slot"])
    healthy = [(8, "Alpha Center", "ACTIVE")] + full[1:]
    p = W.plan(pull(healthy))
    check(f"healthy in IR -> swap with ir_first name ({p})", p == ["Swap Alpha Center (ACTIVE) out of IR for Charlie First (INJURY_RESERVE)"])
    p = W.plan(pull([(8, "Alpha Center", None), (8, "Bravo Wing", "INJURY_RESERVE"), (0, "Foxtrot Healthy", "ACTIVE")]))
    check(f"healthy in IR with nobody hurt -> needs a spot ({p})", len(p) == 1 and "needs a roster spot" in p[0])
    p = W.plan(pull([(7, "Charlie First", "DAY_TO_DAY"), (8, "Bravo Wing", "INJURY_RESERVE")]))
    check("day-to-day is not IR-eligible", p == [])
    from tests import test_no_adddrop as T
    check("no ESPN write path in ir_watch", not T.write_calls(W.__file__))
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
