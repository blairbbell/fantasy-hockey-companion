"""Guard tests for IR moves: adds, drops, trades and claims are still refused (with and without
allow_ir), and the ONLY newly allowed moves are BN<->IR for a player already on the roster, and only with
allow_ir=True. A fake session records POSTs; nothing reaches ESPN."""
import sys
from fh_companion import espn_common as ec
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    class R:
        status_code = 200; text = "{}"
    class FS:
        def __init__(self): self.calls = 0
        def post(self, *a, **k): self.calls += 1; return R()

    roster = {1: 0, 2: 7, 3: 8, 4: 4, 5: 7}   # C, BN, IR, D, BN
    base = {"isLeagueManager": False, "teamId": ec.TEAM, "scoringPeriodId": 22, "executionType": "EXECUTE"}
    def L(pid, fr, to): return {"playerId": pid, "type": "LINEUP", "fromLineupSlotId": fr, "toLineupSlotId": to}
    def pl(items, t="ROSTER", **kw): return {**base, "type": t, "items": items, **kw}

    def refused(payload, allow_ir):
        fs = FS()
        try: ec.post_tx(fs, payload, roster, allow_ir=allow_ir)
        except ec.GuardRefused: return fs.calls == 0
        return False
    def accepted(payload, allow_ir):
        fs = FS(); r = ec.post_tx(fs, payload, roster, allow_ir=allow_ir); return fs.calls == 1 and r["status"] == 200

    # --- still refused, with the IR switch both off and on ---
    bad = {
     "FREEAGENT add/drop": pl([{"playerId": 9, "type": "ADD", "toTeamId": ec.TEAM}, {"playerId": 2, "type": "DROP", "fromTeamId": ec.TEAM}], "FREEAGENT"),
     "WAIVER claim": pl([{"playerId": 9, "type": "ADD", "toTeamId": ec.TEAM}], "WAIVER"),
     "TRADE": pl([{"playerId": 2, "type": "TRADE", "fromTeamId": ec.TEAM, "toTeamId": 5}], "TRADE_PROPOSE"),
     "ROSTER with DROP item": pl([{"playerId": 3, "type": "DROP", "fromLineupSlotId": 8, "toLineupSlotId": 8}]),
     "ROSTER with ADD item": pl([{"playerId": 9, "type": "ADD", "fromLineupSlotId": 7, "toLineupSlotId": 8}]),
     "IR move for a non-roster player": pl([L(9, 7, 8)]),
     "other team": pl([L(2, 7, 8)], teamId=5),
     "league manager": pl([L(2, 7, 8)], isLeagueManager=True),
     "extra payload key": pl([L(2, 7, 8)], bidAmount=5),
     "extra item key": pl([{**L(2, 7, 8), "toTeamId": 5}]),
     "DROP smuggled as slot 9": pl([L(2, 7, 9)]),
     "active -> IR (not via bench)": pl([L(1, 0, 8)]),
     "IR -> active slot": pl([L(3, 8, 0)]),
     "IR -> IR no-op": pl([L(3, 8, 8)]),
     "wrong from slot": pl([L(2, 0, 8)]),
     "move into IR from slot already IR": pl([L(3, 7, 8)]),
    }
    for name, p in bad.items():
        check(f"refused (allow_ir off): {name}", refused(p, False))
        check(f"refused (allow_ir on):  {name}", refused(p, True))
    # --- IR moves: refused by default, accepted only BN<->IR with allow_ir ---
    into, outof = pl([L(2, 7, 8)]), pl([L(3, 8, 7)], "FUTURE_ROSTER")
    swap = pl([L(3, 8, 7), L(2, 7, 8)])
    for name, p in (("BN->IR", into), ("IR->BN", outof), ("IR swap", swap)):
        check(f"{name} refused by default", refused(p, False))
        check(f"{name} accepted with allow_ir=True", accepted(p, True))
    check("normal lineup swap still accepted without allow_ir", accepted(pl([L(2, 7, 0), L(1, 0, 7)], "FUTURE_ROSTER"), False))
    check("mixed: lineup swap + IR move refused without allow_ir", refused(pl([L(2, 7, 0), L(1, 0, 7), L(5, 7, 8)]), False))
    check("transaction types limited", refused({**into, "type": "FREEAGENT"}, True))
    print("GUARD IR TEST:", "ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
