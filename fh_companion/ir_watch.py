"""ir_watch - read-only IR slot watch. Never moves anyone. Used when config "auto_ir" is false
(with "auto_ir": true, fh_companion.ir_moves makes these moves itself and this watch is skipped).

This watch reads the morning pull and sends ONE alert (FH_NOTIFY_CMD) when an IR move would help and the situation changed:
  - an IR slot is open and an IR-eligible (OUT / INJURY_RESERVE) player sits on the bench or in the lineup
  - a healthy player sits in an IR slot (ESPN blocks adds until he leaves it); paired with an injured bench
    player when one exists (a straight swap needs no drop)
Suggestions are numbered so an approved number maps to one move. State: data/logs/ir_watch_state.json.
  python -m fh_companion.ir_watch [--dry-run]
"""
from __future__ import annotations

import argparse, hashlib, json, os, shlex, subprocess, sys
from pathlib import Path

from .config import CFG
DATA = Path(CFG["data_dir"])
TEAM, IR = CFG["team_id"], 8
IR_OK = {"OUT", "INJURY_RESERVE"}
PREFER_FIRST = list(CFG.get("ir_first") or [])   # optional config: names that take the next open IR slot first
NOTIFY = os.environ.get("FH_NOTIFY_CMD", "")


def plan(j):
    """Pure: list of suggestion strings from a raw pull."""
    L = j["league"]["j"]
    n_ir = int(L["settings"]["rosterSettings"]["lineupSlotCounts"].get("8", 0))
    me = next(t for t in L["teams"] if t["id"] == TEAM)
    ents = [(e["lineupSlotId"], e["playerPoolEntry"]["player"]) for e in me["roster"]["entries"]]
    in_ir = [p for s, p in ents if s == IR]
    healthy_ir = [p for p in in_ir if (p.get("injuryStatus") or "ACTIVE") not in IR_OK]
    hurt = [p for s, p in ents if s != IR and (p.get("injuryStatus") or "ACTIVE") in IR_OK]
    hurt.sort(key=lambda p: (p["fullName"] not in PREFER_FIRST, p.get("injuryStatus") != "INJURY_RESERVE", p["fullName"]))
    out = []
    for p in healthy_ir:
        if hurt:
            q = hurt.pop(0)
            out.append(f"Swap {p['fullName']} ({p.get('injuryStatus') or 'ACTIVE'}) out of IR for {q['fullName']} ({q['injuryStatus']})")
        else:
            out.append(f"{p['fullName']} is healthy in IR; he needs a roster spot (that would need a drop)")
    for _ in range(max(n_ir - len(in_ir), 0)):
        if not hurt: break
        q = hurt.pop(0)
        out.append(f"Move {q['fullName']} ({q['injuryStatus']}) into the open IR slot")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pull", default=str(DATA / "pull_latest_raw.json"))
    a = ap.parse_args(argv)
    sug = plan(json.loads(Path(a.pull).read_text()))
    state_p = DATA / "logs" / "ir_watch_state.json"
    key = hashlib.sha256(json.dumps(sug).encode()).hexdigest()[:16]
    old = json.loads(state_p.read_text()).get("key") if state_p.exists() else None
    msg = "\n".join(f"{i}. {s}" for i, s in enumerate(sug, 1))
    print(msg or "IR: nothing to do")
    if not a.dry_run:
        state_p.parent.mkdir(exist_ok=True)
        state_p.write_text(json.dumps({"key": key, "suggestions": sug}))
        if sug and key != old and NOTIFY:
            subprocess.run(shlex.split(NOTIFY) + ["Fantasy hockey: IR move needed",
                           msg + "\nThe lineup script can't make IR moves; make the move in the ESPN app."],
                           timeout=60, check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
