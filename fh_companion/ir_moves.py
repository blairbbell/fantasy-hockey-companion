"""ir_moves - automatic IR slot moves (opt-in: config "auto_ir": true).

Runs inside the daily lineup run (after the pull and before set_lineups) and moves players only
between BN and IR on your own roster, as ROSTER / FUTURE_ROSTER LINEUP items through espn_common.post_tx(...,
allow_ir=True). The guard accepts nothing else: no ADD / DROP / trade / claim, and no active-slot<->IR move.
  - an IR slot is open and an IR-eligible (OUT / INJURY_RESERVE) player sits on the bench: move him into IR
    (names in config ir_first go first); players on the force_start list are never moved into IR
  - a cleared player (ACTIVE / day-to-day) sits in IR: swap him for an injured bench player, or move him to the
    bench when it has room
  - a move that would need a drop to make room is NOT made: the script alerts once instead
Notifies (FH_NOTIFY_CMD) only on failure or when a human is needed (deduped in data/logs/ir_moves_state.json).
  python -m fh_companion.ir_moves plan [lo hi]   (reads only)      python -m fh_companion.ir_moves run [lo hi]
"""
from __future__ import annotations

import hashlib, json, os, shlex, subprocess, sys, time
from datetime import datetime
from pathlib import Path

from .config import CFG
KIT = Path(CFG["data_dir"])
IR, BN = 8, 7
IR_OK = {"OUT", "INJURY_RESERVE"}
PREFER_FIRST = list(CFG.get("ir_first") or [])     # these names take the next open IR slot first
NEVER_TO_IR = set(CFG.get("force_start") or [])    # force-start players are started on return, never parked in IR
NOTIFY = os.environ.get("FH_NOTIFY_CMD", "")
LOG = KIT / "logs" / "ir_moves.log"
STATE = KIT / "logs" / "ir_moves_state.json"


def log(m):
    line = f"{datetime.now().isoformat(timespec='seconds')} {m}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f: f.write(line + "\n")


def notify(title, msg):
    if NOTIFY:
        try: subprocess.run(shlex.split(NOTIFY) + [title, msg], timeout=60, check=False)
        except Exception as e: log(f"notify failed: {e}")


def status(p): return p.get("inj") or "ACTIVE"


def plan_moves(players, n_ir, n_bench):
    """Pure. players: [{id,name,slot,inj,elig,locked?}]. Returns (moves, alerts); a move is
    {id,name,from,to} with from/to in {BN, IR}. Never plans a drop: if there is no room it alerts instead."""
    in_ir = [p for p in players if p["slot"] == IR]
    bench = [p for p in players if p["slot"] == BN]
    elig = lambda p: (not p.get("elig")) or IR in p["elig"]
    hurt = [p for p in bench if status(p) in IR_OK and p["name"] not in NEVER_TO_IR and elig(p) and not p.get("locked")]
    hurt.sort(key=lambda p: (p["name"] not in PREFER_FIRST, status(p) != "INJURY_RESERVE", p["name"]))
    cleared = [p for p in in_ir if status(p) not in IR_OK and not p.get("locked")]
    moves, alerts = [], []
    ir_n, bench_n = len(in_ir), len(bench)
    for p in cleared:
        if hurt:                                            # straight swap: no roster spot needed
            q = hurt.pop(0)
            moves += [dict(id=p["id"], name=p["name"], **{"from": IR, "to": BN}), dict(id=q["id"], name=q["name"], **{"from": BN, "to": IR})]
        elif bench_n < n_bench:                             # bench has room
            moves.append(dict(id=p["id"], name=p["name"], **{"from": IR, "to": BN})); ir_n -= 1; bench_n += 1
        else:
            alerts.append(f"{p['name']} ({status(p)}) is healthy in IR and the bench is full; he needs a roster spot (that would take a drop, which I will not do)")
    for q in list(hurt):
        if ir_n >= n_ir: break
        hurt.remove(q)
        moves.append(dict(id=q["id"], name=q["name"], **{"from": BN, "to": IR})); ir_n += 1
    return moves, alerts


def payload_for(moves, spid, latest, team):
    items = sorted([{"playerId": m["id"], "type": "LINEUP", "fromLineupSlotId": m["from"], "toLineupSlotId": m["to"]} for m in moves],
                   key=lambda it: 0 if it["toLineupSlotId"] == BN else 1)       # out of IR first
    return {"isLeagueManager": False, "teamId": team, "type": "ROSTER" if spid == latest else "FUTURE_ROSTER",
            "scoringPeriodId": spid, "executionType": "EXECUTE", "items": items}


def read_roster(s, spid):
    from .espn_common import league, TEAM
    j = league(s, ["mRoster", "mStatus"], scoringPeriodId=spid, _=int(time.time() * 1000))
    t = next(x for x in j["teams"] if x["id"] == TEAM)
    out = []
    for e in t["roster"]["entries"]:
        p = e["playerPoolEntry"]["player"]
        out.append({"id": e["playerId"], "name": p["fullName"], "slot": e["lineupSlotId"], "inj": p.get("injuryStatus"),
                    "elig": p.get("eligibleSlots") or [], "locked": bool(e["playerPoolEntry"].get("lineupLocked"))})
    return out, j["status"]["latestScoringPeriod"], j["status"]["finalScoringPeriod"]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode = argv[0] if argv else "plan"
    if mode not in ("plan", "run"): sys.exit(__doc__)
    from . import espn_common as ec
    s = ec.session()
    cnt = {int(k): v for k, v in ec.league(s, ["mSettings"])["settings"]["rosterSettings"]["lineupSlotCounts"].items()}
    n_ir, n_bench = cnt.get(IR, 0), cnt.get(BN, 6)
    _, latest, final = read_roster(s, 0)
    lo = int(argv[1]) if len(argv) > 1 else latest
    hi = int(argv[2]) if len(argv) > 2 else final
    failures, alerts_all, done = [], [], []
    for spid in range(lo, hi + 1):
        try:
            pl, _, _ = read_roster(s, spid)
            moves, alerts = plan_moves(pl, n_ir, n_bench)
            if spid == latest: alerts_all += alerts
            if not moves: continue
            desc = "; ".join(f"{m['name']} {'IR' if m['from'] == IR else 'BN'}->{'IR' if m['to'] == IR else 'BN'}" for m in moves)
            log(f"[{spid}] {mode}: {desc}")
            if mode == "plan": continue
            payload = payload_for(moves, spid, latest, ec.TEAM)
            r = ec.post_tx(s, payload, {p["id"]: p["slot"] for p in pl}, allow_ir=True)
            if r["status"] not in (200, 201):
                log(f"[{spid}] POST {r['status']} {r['body'][:200]}")
                if spid == latest: failures.append(f"IR move POST {r['status']}: {desc}")
                continue
            want = {m["id"]: m["to"] for m in moves}
            ok = False
            for _ in range(4):
                time.sleep(4)
                now = {p["id"]: p["slot"] for p in read_roster(s, spid)[0]}
                if all(now.get(i) == t for i, t in want.items()): ok = True; break
            log(f"[{spid}] {'verified' if ok else 'NOT VERIFIED after POST 200'}: {desc}")
            if spid == latest:
                (done if ok else failures).append(desc if ok else f"IR move sent but not visible yet: {desc}")
        except ec.GuardRefused as e:
            log(f"[{spid}] {e}"); failures.append(str(e)); break
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"[{spid}] EXCEPTION {type(e).__name__}: {e}")
            if spid == latest: failures.append(f"IR step error: {type(e).__name__}: {e}")
    log(f"DONE {mode} spids={lo}..{hi} moved_today={done} alerts={alerts_all} failures={failures}")
    if mode == "run":
        if failures:
            notify("Fantasy hockey: IR move failed", "\n".join(failures)[:900])
        key = hashlib.sha256(json.dumps(alerts_all).encode()).hexdigest()[:16]
        old = json.loads(STATE.read_text()).get("key") if STATE.exists() else None
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"key": key, "alerts": alerts_all}))
        if alerts_all and key != old:
            notify("Fantasy hockey: IR needs you", "\n".join(alerts_all))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
