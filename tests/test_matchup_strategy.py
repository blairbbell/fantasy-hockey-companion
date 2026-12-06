"""Offline tests for matchup_strategy (pure)."""
import sys
from fh_companion import matchup_strategy as MS
fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

def main():
    check("even matchup -> 50%", abs(MS.win_prob(0, 100, 100, 200, 200) - 0.5) < 1e-9)
    check("behind -> under 50%", MS.win_prob(-30, 100, 100, 200, 200) < 0.2)
    check("no adjustment in the close band", MS.lam_for(0.55, 0.5) == 0 and MS.lam_for(0.4, 0.5) == 0)
    check("behind -> positive lam (seek variance)", MS.lam_for(0.2, 0.5) > 0)
    check("ahead -> negative lam (prefer steady)", MS.lam_for(0.8, 0.5) < 0)
    check("off -> 0", MS.lam_for(0.1, 0) == 0)
    sniper = {"g_pg": 0.5, "a_pg": 0.2, "sog_pg": 3.5, "hit_pg": 0.3, "blk_pg": 0.2, "ppp_pg": 0.2, "pos": "F"}
    grinder = {"g_pg": 0.1, "a_pg": 0.2, "sog_pg": 1.5, "hit_pg": 4.0, "blk_pg": 2.0, "ppp_pg": 0.0, "pos": "F"}
    fs = 3 * .5 + 2 * .2 + .3 * 3.5 + .3 * .3 + .4 * .2 + .25 * .2
    fg = 3 * .1 + 2 * .2 + .3 * 1.5 + .3 * 4 + .4 * 2
    check("goal scorer is higher-variance than a hits/blocks grinder", MS.cv_of(fs, sniper) > MS.cv_of(fg, grinder))
    w = MS.adjust({1: 3.0, 2: 3.0, 3: 4.0}, {1: 4.0, 2: 2.0, 3: 3.0}, 0.3, skip={3})
    check("behind: high-SD player now ranks first among equals; skip list untouched", w[1] > w[2] and w[3] == 4.0)
    check("lam 0 returns the same values", MS.adjust({1: 2.0}, {1: 9.0}, 0) == {1: 2.0})
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
