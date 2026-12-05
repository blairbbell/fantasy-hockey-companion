"""Offline tests for skater_check (dressed-list parsing, scratch detection, timer times). No network."""
import sys
from datetime import datetime, timedelta, timezone
try:
    from fh_companion import skater_check as SC, goalie_check as GC
except ImportError:
    import skater_check as SC, goalie_check as GC


def pbp(state, n_away, n_home, names=("Alpha One", "Bravo Two")):
    spots = [{"teamId": 1, "firstName": {"default": "Away"}, "lastName": {"default": f"P{i}"}} for i in range(n_away)]
    spots += [{"teamId": 2, "firstName": {"default": "Home"}, "lastName": {"default": f"P{i}"}} for i in range(n_home)]
    for nm in names:
        f, l = nm.split()
        spots.append({"teamId": 2, "firstName": {"default": f}, "lastName": {"default": l}})
    return {"gameState": state, "awayTeam": {"id": 1, "abbrev": "NJ"}, "homeTeam": {"id": 2, "abbrev": "PIT"}, "rosterSpots": spots}


def test_dressed_official_only_when_cut_to_twenty():
    d = SC.dressed_from_pbp(pbp("FUT", 23, 21))
    assert not d["NJD"]["official"] and not d["PIT"]["official"]
    d = SC.dressed_from_pbp(pbp("FUT", 20, 18))
    assert d["NJD"]["official"] and d["PIT"]["official"] and d["PIT"]["count"] == 20
    d = SC.dressed_from_pbp(pbp("PRE", 23, 21))   # PRE starts before the cut to 20
    assert not d["NJD"]["official"]
    d = SC.dressed_from_pbp(pbp("LIVE", 22, 22))
    assert d["NJD"]["official"]


def test_scratch_reason():
    d = SC.dressed_from_pbp(pbp("PRE", 20, 18))
    assert SC.scratch_reason({"name": "Alpha One", "inj": "ACTIVE"}, "PIT", d) == ""
    assert SC.scratch_reason({"name": "A. One", "inj": "ACTIVE"}, "PIT", d) == ""
    assert SC.scratch_reason({"name": "Al One", "inj": "ACTIVE"}, "PIT", d) == ""        # nickname
    assert SC.scratch_reason({"name": "Robert Two", "inj": "ACTIVE"}, "PIT", d) == ""    # unique last name
    assert SC.scratch_reason({"name": "Charlie Three", "inj": "ACTIVE"}, "PIT", d) == "not on the NHL game roster"
    assert SC.scratch_reason({"name": "Alpha One", "inj": "OUT"}, "PIT", d) == "ESPN out"
    nd = SC.dressed_from_pbp(pbp("FUT", 23, 23))
    assert SC.scratch_reason({"name": "Charlie Three", "inj": "DAY_TO_DAY"}, "PIT", nd) == ""


def test_find_scratches_skips_goalies_ir_and_other_games():
    d = SC.dressed_from_pbp(pbp("PRE", 20, 18))
    pl = [{"id": 1, "name": "Charlie Three", "slot": 0, "pro": 2, "elig": [0, 7]},
          {"id": 2, "name": "Goalie Guy", "slot": 5, "pro": 2, "elig": [5, 7]},
          {"id": 3, "name": "Delta Four", "slot": 8, "pro": 2, "elig": [0, 7]},
          {"id": 4, "name": "Echo Five", "slot": 1, "pro": 3, "elig": [1, 7]}]
    team = {2: "PIT", 3: "BOS"}
    out = SC.find_scratches(pl, lambda p: team[p["pro"]], d, {"PIT", "NJD"}, lambda p: p["elig"] == [5, 7], None)
    assert out == {1: "not on the NHL game roster"}, out


def test_check_times_and_leads():
    now = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)
    st = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)
    recs = SC.check_times([st, st, now], [15, 5], now)
    live = [r for r in recs if not r["skipped"]]
    assert [r["check_at"] for r in live] == [st - timedelta(minutes=15), st - timedelta(minutes=5)]
    assert sum(1 for r in recs if r["skipped"]) == 2
    assert GC.timer_unit_name(live[0]["check_at"], GC.local_tz(), SC.PREFIX) == "fh-skater-check-20261205-1445"
    assert SC.parse_leads("15,5") == [15, 5]
    for bad in ("", "0", "500"):
        try:
            SC.parse_leads(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1; print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
