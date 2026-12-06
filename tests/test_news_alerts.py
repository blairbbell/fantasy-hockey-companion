"""Offline tests for news_alerts (suggestions only). Synthetic data; no network, no notifications."""
import sys
from datetime import date
from fh_companion import news_alerts as NA
fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

class FakeCM:
    @staticmethod
    def _nhl(a): return a
    @staticmethod
    def match_pid(idx, team, name): return idx.get(name)
class FakeN:
    @staticmethod
    def norm_name(n): return n.lower()

def main():
    t = date(2026, 12, 6)
    fa = [{"id": 1, "name": "New Pp", "pro": 9}, {"id": 2, "name": "Old Pp", "pro": 9}, {"id": 3, "name": "Same Line", "pro": 9}]
    lines = {"AAA": {"new pp": {"pp1": 1, "top": 1}, "old pp": {"pp1": 1, "top": 1}, "same line": {"pp1": 0, "top": 1}}}
    base = {11: {"pp1": 0.1, "top": 0.2, "n": 20}, 12: {"pp1": 0.9, "top": 0.9, "n": 20}, 13: {"pp1": 0.0, "top": 0.2, "n": 20}}
    idx = {"New Pp": 11, "Old Pp": 12, "Same Line": 13}
    prev = {"3": {"pp1": 0, "top": 1}}
    out = NA.promotions(fa, {9: "AAA"}, lines, base, prev, idx, FakeCM, FakeN, last={11: {"pp1": 0, "top": 0}})
    names = [(p["name"], k) for p, k, _, _ in out]
    check("new PP1 promotion found", ("New Pp", "pp1") in names)
    check("player who usually has the role is not news", all(n != "Old Pp" for n, _ in names))
    check("role unchanged since the last poll is not news", all(n != "Same Line" for n, _ in names))
    al = [{"add_id": i, "role": "pp1"} for i in (1, 2, 3)]
    send, st = NA.gate(al, {}, t)
    check("daily cap of 2", len(send) == 2)
    send2, st2 = NA.gate(al, st, t)
    check("cap holds across polls the same day", len(send2) == 0)
    send3, _ = NA.gate(al, st2, date(2026, 12, 7))
    check("next day: deduped players skipped, new one sent", [a["add_id"] for a in send3] == [3])
    send4, _ = NA.gate(al, st2, date(2026, 12, 20))
    check("dedupe expires after 7 days", len(send4) == 2)
    m = NA.message({"add": "X", "add_team": "AAA", "waivers": False, "role": "pp1", "share": 0.1, "drop": "Y", "drop_own": 49.94,
                    "drop_rank": 26, "roster_size": 26, "ros_gain": 20.0}, "Z, W")
    check("message: suggestion only, ownership with a decimal, plural teammates",
          "Suggestion only" in m and "49.9% owned" in m and "teammates Z, W are out" in m)
    src = open(NA.__file__).read()
    check("no transaction code", "post_tx" not in src and "transactions" not in src.replace("NHL injuries/transactions", ""))
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
