"""Offline tests for rate_model (shrinkage + blend flag). No network."""
import sys
from fh_companion import rate_model as RM
fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

def main():
    check("blend off (w=0) is exactly 1.0", RM.blend_ratio(3.0, 1.0, 0) == 1.0)
    check("blend no data is 1.0", RM.blend_ratio(None, 1.0, 1.0) == 1.0 and RM.blend_ratio(2.0, 0, 1.0) == 1.0)
    check("blend clamps high", RM.blend_ratio(9.0, 1.0, 1.0) == 1.5)
    check("blend clamps low", RM.blend_ratio(0.1, 1.0, 1.0) == 0.6)
    check("blend half way", abs(RM.blend_ratio(1.2, 1.0, 0.5) - 1.1) < 1e-9)
    prior = {"sog": 8.0, "a": 1.5, "ppp": 3.0, "hit": 4.0, "blk": 3.0, "shp": 0.01, "sh": 0.10, "toi": 1000.0, "pp": 120.0}
    fp0, i0 = RM.predict([], prior, "F")
    check("no games -> prior rates", i0["sh"] == 0.10 and fp0 > 0)
    hot = [{"g": 2, "a": 0, "ppp": 0, "shp": 0, "sog": 3, "hit": 0, "blk": 0, "toi": 1000, "pp": 120} for _ in range(5)]
    fp1, i1 = RM.predict(hot, prior, "F")
    check("10 goals on 15 shots: shooting % shrunk toward prior (stays under 20%)", 0.10 < i1["sh"] < 0.20)
    check("hot streak raises value but far less than raw", fp0 < fp1 < 3 * 5)
    fpd, _ = RM.predict([], prior, "D")
    check("defense bonus applies", fpd > fp0)
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
