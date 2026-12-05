"""Offline tests: goalie check swaps by expected points when lineup values are known. No network."""
import sys
from datetime import datetime, timedelta, timezone
try:
    from fh_companion import goalie_check as GC
except ImportError:
    import goalie_check as GC

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)


def st(i, name, slot, status, value=None, p=None, hours=1):
    g = GC.NhlGame(i, NOW + timedelta(hours=hours), "AAA", f"T{i}", "FUT")
    return GC.GoalieState(id=i, name=name, slot=slot, team=f"T{i}", status=status, game=g, value=value, start_prob=p)


def test_benches_lowest_expected_value_only_when_beaten():
    a = st(1, "Alpha", 5, GC.STATUS_UNCONFIRMED, 5.04, 0.771, hours=6)
    b = st(2, "Bravo", 5, GC.STATUS_UNCONFIRMED, 3.98, 0.691, hours=6)
    c = st(3, "Charlie", 7, GC.STATUS_STARTING, 4.34, 0.54)
    plan = GC.plan_swaps([a, b, c], g_slots=2)
    assert [(m.name, m.to_slot) for m in plan.moves] == [("Bravo", 7), ("Charlie", 5)], plan.moves
    c.value = 2.0
    plan = GC.plan_swaps([a, b, c], g_slots=2)
    assert plan.moves == [] and any("keep Bravo" in n for n in plan.notes), plan.notes


def test_not_starting_always_benched_and_old_rules_without_values():
    a = st(1, "Alpha", 5, GC.STATUS_NOT_STARTING, 6.0, 0.9)
    c = st(3, "Charlie", 7, GC.STATUS_STARTING, 1.0, 0.5)
    plan = GC.plan_swaps([a, c], g_slots=1)
    assert [m.name for m in plan.moves] == ["Alpha", "Charlie"]
    a2 = st(1, "Alpha", 5, GC.STATUS_UNCONFIRMED); b2 = st(2, "Bravo", 5, GC.STATUS_UNCONFIRMED)
    c2 = st(3, "Charlie", 7, GC.STATUS_STARTING)
    plan = GC.plan_swaps([a2, b2, c2], g_slots=2)
    assert [m.name for m in plan.moves] == ["Alpha", "Charlie"]  # name order, as before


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
