"""Offline tests for lineup_model (value blend, stale projection cap, availability, goalie start
probability) and the optimizer hooks used by the skater scratch check. No network."""
import sys
try:
    from fh_companion import lineup_model as LM, lineup_opt
    from fh_companion import set_lineups as SL
except ImportError:
    import lineup_model as LM, lineup_opt
    import set_lineups as SL

OFF = {"availability": False, "goalie_start_prob": False, "stale_proj_gap": 0}


def legacy_value(S, g=False, form_weight=0.0, form_key="last15"):
    """The pre-2026-12-04 set_lineups.value() formula, kept here as the reference."""
    def pg(k):
        x = S.get(k)
        if not x: return None, 0
        n = LM.gp_of(x.get("st"), g)
        return ((x.get("applied") or 0) / n if n else None), n
    proj, _ = pg("proj"); ly, _ = pg("last_year"); cur, n = pg("season")
    parts = [x for x in (proj, ly) if x]
    base = sum(parts) / len(parts) if parts else (cur or 0)
    if n and cur is not None: base = (base * 20 + cur * n) / (20 + n)
    form, _ = pg(form_key)
    return lineup_opt.effective_value(base, form, form_weight)


def sk(applied, gp):
    return {"applied": applied, "st": {"34": gp}}


def stats(season=(60, 25), ly=(150, 80), proj=(160, 82), l7=(8, 3), l15=(15, 7)):
    out = {}
    for k, v in (("season", season), ("last_year", ly), ("proj", proj), ("last7", l7), ("last15", l15)):
        if v is not None: out[k] = sk(*v)
    return out


def test_legacy_matches_old_formula():
    cfg = LM.config(dict(OFF, blend="legacy"))
    for S in (stats(), stats(proj=None), stats(ly=None, proj=None), stats(season=(0, 0)), stats(l15=None)):
        for fw in (0, 0.15):
            v, _ = LM.player_value(S, False, "ACTIVE", False, cfg, fw, effective_value=lineup_opt.effective_value)
            assert abs(v - legacy_value(S, form_weight=fw)) < 1e-6, (S, fw, v, legacy_value(S, form_weight=fw))


def test_availability_multiplier():
    cfg = LM.config()
    S = stats()
    full, _ = LM.player_value(S, False, "ACTIVE", False, cfg)
    dtd, i = LM.player_value(S, False, "DAY_TO_DAY", False, cfg)
    out, _ = LM.player_value(S, False, "OUT", False, cfg)
    low, il = LM.player_value(stats(l15=(3, 2)), False, "ACTIVE", False, cfg)
    assert abs(dtd - round(full * 0.35, 3)) < 2e-3 and i["avail_why"] == "dtd"
    assert out == 0
    assert il["avail"] == 0.5 and "gp15=2" in il["avail_why"]
    forced, fi = LM.player_value(S, False, "INJURY_RESERVE", False, cfg, force_start=True)
    assert forced == full and fi["avail"] == 1.0
    # goalies are not halved for few games in the last 15 days
    m, _ = LM.availability("ACTIVE", False, 1, True, cfg)
    assert m == 1.0


def test_stale_projection_cap():
    # Example: projection 3.82/G, last 15 days 0.6/G over 5 games.
    S = stats(season=(29, 17), ly=(140, 82), proj=(313, 82), l15=(3, 5))
    capped, ic = LM.player_value(S, False, "ACTIVE", False, LM.config({"availability": False}))
    uncapped, iu = LM.player_value(S, False, "ACTIVE", False, LM.config(OFF))
    assert ic["stale_proj"] and not iu["stale_proj"]
    assert capped < uncapped - 0.3, (capped, uncapped)
    # a projection close to the recent rate is left alone
    S2 = stats(proj=(200, 82), l15=(18, 7))
    a, _ = LM.player_value(S2, False, "ACTIVE", False, LM.config({"availability": False}))
    b, _ = LM.player_value(S2, False, "ACTIVE", False, LM.config(OFF))
    assert a == b


def test_weighted_blend_renormalises():
    cfg = LM.config({"blend": "weighted", "weights": {"season": 1, "last_year": 1, "last7": 0, "last15": 0, "proj": 0},
                     "season_full_games": 1})
    v, _ = LM.blend({"season": (2.0, 20), "last_year": (None, 0)}, cfg)
    assert abs(v - 2.0) < 1e-9
    v, _ = LM.blend({"season": (2.0, 20), "last_year": (4.0, 80)}, cfg)
    assert abs(v - 3.0) < 1e-9


def test_shrink_high_only():
    assert LM.shrink(4.0, 2.0, 0.25) == 3.5
    assert LM.shrink(1.0, 2.0, 0.25) == 1.0
    assert LM.shrink(4.0, None, 0.25) == 4.0


def test_goalie_start_prob():
    cfg = LM.config()
    starter = LM.goalie_start_prob(21, 25, False, cfg)
    starter_b2b = LM.goalie_start_prob(21, 25, True, cfg)
    backup_b2b = LM.goalie_start_prob(4, 25, True, cfg)
    assert starter > 0.75 and starter_b2b < 0.5 < backup_b2b
    assert LM.goalie_start_prob(0, 0, False, cfg) == 0.5
    assert LM.goalie_start_prob(10, 25, False, LM.config({"goalie_start_prob": False})) == 1.0


def test_config_validation():
    for bad in ({"nope": 1}, {"blend": "x"}, {"weights": {"zz": 1}}, {"weights": {"season": -1}}):
        try:
            LM.config(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def _p(pid, name, slot, elig, pro=1, inj="ACTIVE"):
    return {"id": pid, "name": name, "slot": slot, "elig": elig, "pro": pro, "inj": inj, "injured": False, "stats": []}


def test_optimize_scratch_swap_with_shift():
    """A scratched C is replaced by a bench LW because a C/LW starter shifts to C (dual eligibility);
    keep_active keeps the other starters in, the goalie is frozen."""
    slots = {0: 1, 1: 1, 5: 1}
    pl = [_p(1, "Scratched C", 0, [0, 6, 7]), _p(2, "Dual CLW", 1, [0, 1, 6, 7]), _p(3, "Bench LW", 7, [1, 6, 7]),
          _p(4, "G", 5, [5, 7]), _p(5, "Bench C no game", 7, [0, 7], pro=2)]
    sched = {"1": {"abbrev": "AAA", "games": {"10": [9e15]}}, "2": {"abbrev": "BBB", "games": {}}}
    vals = {1: 3.0, 2: 2.0, 3: 1.0, 4: 4.0, 5: 5.0}
    desired, info = SL.optimize(pl, 10, sched, vals, 0, 10, slots, 6, vinfo={}, extra_forced={1}, freeze={4}, keep_active={2})
    assert desired[1] == 7 and desired[2] == 0 and desired[3] == 1 and desired[4] == 5 and desired[5] == 7, desired


def test_optimize_goalie_start_probability():
    """With one G slot, a back-to-back starter loses the slot to a well-rested starter of similar value."""
    slots = {5: 1}
    g1 = _p(1, "B2B starter", 7, [5, 7], pro=1); g2 = _p(2, "Rested starter", 7, [5, 7], pro=2)
    sched = {"1": {"games": {"9": [1], "10": [9e15]}}, "2": {"games": {"8": [1], "10": [9e15]}}}
    vinfo = {1: {"starts": 8}, 2: {"starts": 8}}
    desired, _ = SL.optimize([g1, g2], 10, sched, {1: 5.0, 2: 4.5}, 0, 10, slots, 6, vinfo=vinfo)
    assert desired[2] == 5 and desired[1] == 7, desired
    desired, _ = SL.optimize([g1, g2], 10, sched, {1: 5.0, 2: 4.5}, 0, 10, slots, 6)  # no vinfo = old behaviour
    assert desired[1] == 5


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
