"""Offline tests for weekly_audit (hindsight audit math and the adoption rule). No network."""
import gzip, json, sys, tempfile
from pathlib import Path
from fh_companion import weekly_audit as WA, lineup_model as LM
from fh_companion import player_overrides as PO
WA.OVERRIDES = PO.parse({"overrides": [{"player": "Never Starter", "action": "force_bench", "until": "2099-01-01"}]})[0]
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    C = [0, 7]
    pl = [{"id": 1, "name": "A", "slot": 0, "elig": C, "inj": None, "injured": False, "pts": 1.0},
          {"id": 2, "name": "B", "slot": 7, "elig": C, "inj": None, "injured": False, "pts": 4.0},
          {"id": 3, "name": "Never Starter", "slot": 7, "elig": C, "inj": None, "injured": False, "pts": 9.0},
          {"id": 4, "name": "C", "slot": 7, "elig": C, "inj": None, "injured": False, "pts": 2.0},
          {"id": 5, "name": "D", "slot": 8, "elig": C, "inj": "INJURY_RESERVE", "injured": True, "pts": 0.0}]
    WA.SLOTS = {0: 1}
    r = WA.day_audit(pl, lambda p, sp: p["id"] != 4, 60)
    check(f"lost = best - started, never-start forced out ({r})", r["started"] == 1.0 and r["best"] == 4.0 and r["lost"] == 3.0)
    check("calls exclude forced/no-game; one wrong call", r["calls"] == 2 and r["wrong"] == 1 and any(f.startswith("start B") for f in r["flips"]))
    live = {"league_bench_lost": 100.0, "my_bench_lost": 5.0}
    full = {"live": live, "x": {"league_bench_lost": 95.0, "my_bench_lost": 5.0}, "y": {"league_bench_lost": 90.0, "my_bench_lost": 6.0},
            "z": {"league_bench_lost": 99.5, "my_bench_lost": 4.0}}
    hold = {"live": {"league_bench_lost": 50.0, "my_bench_lost": 2.0}, "x": {"league_bench_lost": 48.0, "my_bench_lost": 2.0},
            "y": {"league_bench_lost": 40.0, "my_bench_lost": 2.0}, "z": {"league_bench_lost": 45.0, "my_bench_lost": 1.0}}
    best, why = WA.pick(full, hold)
    check(f"adopts only a candidate that wins both windows and not worse for this team ({best}, {why})",
          best == "x" and "this team" in why["y"] and "window gain" in why["z"])
    hold["x"]["league_bench_lost"] = 49.9
    best, why = WA.pick(full, hold)
    check("holdout gain below 2% -> keep live", best is None and "holdout" in why["x"])
    c = WA.candidates({})
    check(f"candidates valid lineup_model configs ({len(c)})", len(c) >= 10 and all(LM.config(v) for v in c.values()))
    with tempfile.TemporaryDirectory() as td:
        k = Path(td); (k / "pull_20261201_0900_raw.json").write_text('{"a":1}'); (k / "pull_latest_raw.json").write_text("{}")
        n = WA.archive_pulls(k, k / "arch"); n2 = WA.archive_pulls(k, k / "arch")
        check("archive gzips dated pulls once", n == 1 and n2 == 0 and json.load(gzip.open(k / "arch" / "pull_20261201_0900_raw.json.gz", "rt")) == {"a": 1})
    from tests import test_no_adddrop as T
    check("no ESPN write path in weekly_audit", not T.write_calls(WA.__file__))
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
