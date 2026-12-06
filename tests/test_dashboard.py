"""Offline test for dashboard.py using a temp kit directory."""
import sys, tempfile, json
from pathlib import Path
from fh_companion import dashboard as DB
fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

def main():
    with tempfile.TemporaryDirectory() as t:
        k = Path(t); (k / "logs").mkdir(); (k / "accuracy").mkdir()
        (k / "logs" / "LAST_STATUS").write_text("2026-12-05 09:03:32 EST OK mode=run | sp 68 | not-active: A=OUT\n")
        (k / "logs" / "weekly_audit.log").write_text("2026-12-05 20:36:42 EST week 2026-11-23..2026-11-29: started 205.25 of best 219.75 -> lost 14.5; calls right 62/68\n")
        (k / "set_lineups.log").write_text("2026-12-05T09:00:00 mode=run latest=68 final=194\n  BN   Never Starter          FLA inj=ACTIVE value=3.322 form=3.02 NO-START\n[68 2026-12-05] ok sit=['Never Starter']\n")
        (k / "logs" / "pickup_plan_latest.json").write_text(json.dumps({"date": "2026-12-07", "adds_left": 4, "plan_pts": 110, "base_pts": 100,
            "moves": [{"n": 1, "day": "Tue", "add": "X", "add_team": "AAA", "drop": "Y", "gain": 5.0, "ros_gain": 20.0}]}))
        (k / "logs" / "approvals.json").write_text(json.dumps({"items": {
            "a1": {"id": "a1", "token": "SECRETTOKEN123", "source": "digest", "n": 1, "status": "approved", "created": "2026-12-07T09:35:00",
                   "approved_at": "2026-12-07T10:00:00", "expires": "2026-12-09T09:35:00", "add": {"id": 1, "name": "Add One", "team": "AAA"}, "drop": {"id": 2, "name": "Drop One"}},
            "a2": {"id": "a2", "token": "OTHERSECRET456", "source": "news", "n": 1, "status": "pending", "created": "2026-12-07T11:30:00",
                   "expires": "2026-12-08T11:30:00", "add": {"id": 3, "name": "Add Two", "team": "BBB"}, "drop": {"id": 4, "name": "Drop Two"}}}}))
        h = DB.build(k)
        check("approvals shown (approved first, pending with expiry), tokens never shown",
              "Pickup approvals" in h and "APPROVED" in h and "PENDING" in h and "Add One" in h and "2026-12-08 11:30" in h
              and "SECRETTOKEN" not in h and "OTHERSECRET" not in h)
        check("points lost by week row", "2026-11-23" in h and "14.5" in h and "62/68 (91%)" in h)
        check("lineup decision and why", "Never Starter" in h and "never/unable to start" in h)
        check("pending pickups with expected gain", "+10 pts vs no moves" in h and "Suggestions only" in h)
        check("IR state from LAST_STATUS", "Not active: A=OUT" in h)
        out = k / "d" / "index.html"
        DB.main(["--out", str(out)])
        check("writes index.html", out.exists() and out.read_text().startswith("<!doctype html>"))
    src = open(DB.__file__).read()
    check("read-only: no ESPN or network code", "espn" not in src.lower() and "urllib" not in src and "requests" not in src)
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
