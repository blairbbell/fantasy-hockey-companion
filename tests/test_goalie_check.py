"""Offline tests for starting-goalie classification, swap planning, and timer grouping.
Run: python3 -m tests.test_goalie_check   (or pytest). No network, no cookies."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

os.environ.setdefault("FH_LEAGUE_ID", "1")
os.environ.setdefault("FH_TEAM_ID", "1")

from fh_companion import goalie_check as gc
from fh_companion import espn_common as ec

TZ = ZoneInfo("America/Detroit")


def _dt(s: str) -> datetime:
    return gc.parse_iso(s)


def _game(gid, start, away, home, state="FUT") -> gc.NhlGame:
    return gc.NhlGame(game_id=gid, start=_dt(start), away=away, home=home, state=state)


def _player(pid, name, slot, team, inj="ACTIVE", injured=False) -> dict:
    return {"id": pid, "name": name, "slot": slot, "team": team, "inj": inj, "injured": injured}


def _state(pid, name, slot, team, status, start=None, away="AAA", home="BBB",
           locked=False, unavailable=False, source="", official=None) -> gc.GoalieState:
    game = None
    if start:
        game = _game(pid, start, away, home)
    return gc.GoalieState(
        id=pid, name=name, slot=slot, team=team, status=status,
        source=source, official_starter=official, game=game,
        locked=locked, unavailable=unavailable,
    )


def test_normalize_team_and_names():
    assert gc.normalize_team("TB") == "TBL"
    assert gc.normalize_team("tb") == "TBL"
    assert gc.normalize_team("WPG") == "WPG"
    assert gc.normalize_team("NJ") == "NJD"
    assert gc.normalize_team("LA") == "LAK"
    assert gc.normalize_team("SJ") == "SJS"
    assert gc.names_match("Andrei Vasilevskiy", "A. Vasilevskiy")
    assert gc.names_match("Andrei Vasilevskiy", "Andrei Vasilevskiy")
    assert gc.names_match("Cam Talbot", "C. Talbot")
    assert not gc.names_match("Cam Talbot", "Jet Greaves")
    assert not gc.names_match("Stuart Skinner", "Nico Daws")
    assert gc.names_match("Joonas Korpisalo", "J. Korpisalo")


def test_games_on_local_date_uses_et_not_utc():
    # A 7:00 PM ET game is 00:00 UTC the next calendar day.
    payload = {
        "gameWeek": [
            {"date": "2026-11-30", "games": [
                {"id": 1, "startTimeUTC": "2026-12-01T00:00:00Z",
                 "awayTeam": {"abbrev": "CBJ"}, "homeTeam": {"abbrev": "PIT"}, "gameState": "FUT"},
                {"id": 2, "startTimeUTC": "2026-12-01T00:30:00Z",
                 "awayTeam": {"abbrev": "CHI"}, "homeTeam": {"abbrev": "WPG"}, "gameState": "FUT"},
                {"id": 3, "startTimeUTC": "2026-12-01T18:00:00Z",
                 "awayTeam": {"abbrev": "BOS"}, "homeTeam": {"abbrev": "MTL"}, "gameState": "FUT"},
            ]}
        ]
    }
    nov30 = gc.games_on_local_date(payload, datetime(2026, 11, 30, tzinfo=TZ).date(), TZ)
    assert [g.game_id for g in nov30] == [1, 2]
    assert nov30[0].away == "CBJ" and nov30[0].home == "PIT"
    dec1 = gc.games_on_local_date(payload, datetime(2026, 12, 1, tzinfo=TZ).date(), TZ)
    assert [g.game_id for g in dec1] == [3]


def test_boxscore_starter_flag_and_toi_fallback():
    box = {
        "awayTeam": {"abbrev": "WPG"},
        "homeTeam": {"abbrev": "NJD"},
        "playerByGameStats": {
            "awayTeam": {"goalies": [
                {"playerId": 11, "name": {"default": "N. Daws"}, "starter": True, "toi": "58:10"},
                {"playerId": 12, "name": {"default": "S. Skinner"}, "starter": False, "toi": "00:00"},
            ]},
            "homeTeam": {"goalies": [
                {"playerId": 21, "name": {"default": "C. Hellebuyck"}, "starter": True, "toi": "60:00"},
            ]},
        },
    }
    s = gc.starters_from_boxscore(box)
    assert s["WPG"].confirmed and gc.names_match(s["WPG"].name, "Nico Daws")
    assert s["NJD"].confirmed and "Hellebuyck" in s["NJD"].name

    live = {
        "awayTeam": {"abbrev": "UTA"},
        "homeTeam": {"abbrev": "DAL"},
        "playerByGameStats": {
            "awayTeam": {"goalies": [
                {"playerId": 31, "name": {"default": "S. Cossa"}, "toi": "46:09"},
                {"playerId": 32, "name": {"default": "K. Vejmelka"}, "toi": "00:00"},
            ]},
            "homeTeam": {"goalies": [
                {"playerId": 41, "name": {"default": "J. Oettinger"}, "toi": "46:09"},
            ]},
        },
    }
    s2 = gc.starters_from_boxscore(live)
    assert s2["UTA"].confirmed and s2["UTA"].source == "nhl-boxscore"
    assert gc.names_match(s2["UTA"].name, "Sebastian Cossa")
    assert gc.names_match(s2["DAL"].name, "Jake Oettinger")

    empty = gc.starters_from_boxscore({"awayTeam": {"abbrev": "CBJ"}, "homeTeam": {"abbrev": "PIT"}})
    assert empty == {}


def test_dailyfaceoff_confirmed_only():
    rows = [
        {
            "awayTeamAbbreviation": "CBJ", "homeTeamAbbreviation": "PIT",
            "awayGoalieName": "Jet Greaves", "homeGoalieName": "Arturs Silovs",
            "awayNewsStrengthName": None, "homeNewsStrengthName": None,
        },
        {
            "awayTeamAbbreviation": "TBL", "homeTeamAbbreviation": "FLA",
            "awayGoalieName": "Andrei Vasilevskiy", "homeGoalieName": "Akira Schmid",
            "awayNewsStrengthName": "Confirmed", "homeNewsStrengthName": "Confirmed",
        },
    ]
    confirmed = gc.starters_from_dailyfaceoff(rows, confirmed_only=True)
    assert "CBJ" not in confirmed and "PIT" not in confirmed
    assert confirmed["TBL"].confirmed and gc.names_match(confirmed["TBL"].name, "Andrei Vasilevskiy")
    assert confirmed["TBL"].source == "dailyfaceoff"
    all_named = gc.starters_from_dailyfaceoff(rows, confirmed_only=False)
    assert "CBJ" in all_named and not all_named["CBJ"].confirmed

    html = '<html><script id="__NEXT_DATA__" type="application/json">' + (
        '{"props":{"pageProps":{"data":' + __import__("json").dumps(rows) + "}}}"
    ) + "</script></html>"
    assert gc.parse_dailyfaceoff_html(html) == rows
    assert gc.parse_dailyfaceoff_html("<html>no data</html>") == []


def test_nhl_boxscore_wins_over_dailyfaceoff():
    nhl = {"CBJ": gc.TeamStarter("CBJ", "Cam Talbot", confirmed=True, source="nhl-boxscore")}
    dfo = {"CBJ": gc.TeamStarter("CBJ", "Jet Greaves", confirmed=True, source="dailyfaceoff")}
    merged = gc.merge_starters(nhl, dfo)
    assert merged["CBJ"].name == "Cam Talbot" and merged["CBJ"].source == "nhl-boxscore"
    # NHL empty, DFO confirmed fills in
    merged2 = gc.merge_starters({}, dfo)
    assert merged2["CBJ"].name == "Jet Greaves"


def test_classify_starting_not_starting_unconfirmed():
    now = _dt("2026-11-30T17:00:00-05:00")
    game = _game(10, "2026-12-01T00:00:00Z", "CBJ", "PIT")
    talbot = _player(1, "Cam Talbot", gc.BENCH, "CBJ")
    starter = gc.TeamStarter("CBJ", "Cam Talbot", confirmed=True, source="nhl-boxscore")
    st = gc.classify_goalie(talbot, game, starter, now)
    assert st.status == gc.STATUS_STARTING and not st.locked and st.source == "nhl-boxscore"

    greaves = gc.TeamStarter("CBJ", "Jet Greaves", confirmed=True, source="dailyfaceoff")
    st2 = gc.classify_goalie(talbot, game, greaves, now)
    assert st2.status == gc.STATUS_NOT_STARTING and st2.official_starter == "Jet Greaves"

    st3 = gc.classify_goalie(talbot, game, None, now)
    assert st3.status == gc.STATUS_UNCONFIRMED and not st3.locked

    st4 = gc.classify_goalie(talbot, None, None, now)
    assert st4.status == gc.STATUS_NO_GAME

    # Already started -> locked
    late = _dt("2026-11-30T19:01:00-05:00")
    st5 = gc.classify_goalie(talbot, game, starter, late)
    assert st5.locked


def test_plan_swap_nonstarter_for_confirmed_bench():
    start = "2026-12-01T00:00:00Z"
    goalies = [
        _state(1, "Andrei Vasilevskiy", gc.G_SLOT, "TBL", gc.STATUS_NO_GAME),
        _state(2, "Stuart Skinner", gc.G_SLOT, "WPG", gc.STATUS_NOT_STARTING,
               start=start, away="CHI", home="WPG", official="Nico Daws", source="nhl-boxscore"),
        _state(3, "Cam Talbot", gc.BENCH, "CBJ", gc.STATUS_STARTING,
               start="2026-12-01T00:00:00Z", away="CBJ", home="PIT", source="dailyfaceoff"),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2)
    names = {(m.name, m.from_slot, m.to_slot) for m in plan.moves}
    assert ("Stuart Skinner", gc.G_SLOT, gc.BENCH) in names
    assert ("Cam Talbot", gc.BENCH, gc.G_SLOT) in names
    # Vasilevskiy has no game and is evictable, but only one confirmed bench starter.
    assert all(m.name != "Andrei Vasilevskiy" for m in plan.moves)
    assert any("unconfirmed" not in r.lower() or "Talbot" in r or "Skinner" in r for r in plan.notify_reasons)
    assert any("Start Cam Talbot" in r for r in plan.notify_reasons)


def test_plan_both_starters_already_in_slots_noop():
    goalies = [
        _state(1, "Andrei Vasilevskiy", gc.G_SLOT, "TBL", gc.STATUS_STARTING, start="2026-11-29T00:00:00Z"),
        _state(2, "Stuart Skinner", gc.G_SLOT, "WPG", gc.STATUS_STARTING, start="2026-11-29T00:00:00Z"),
        _state(3, "Cam Talbot", gc.BENCH, "CBJ", gc.STATUS_NO_GAME),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2)
    assert plan.moves == []


def test_plan_does_not_bench_without_replacement():
    goalies = [
        _state(1, "Andrei Vasilevskiy", gc.G_SLOT, "TBL", gc.STATUS_STARTING, start="2026-11-29T00:00:00Z"),
        _state(2, "Stuart Skinner", gc.G_SLOT, "WPG", gc.STATUS_NOT_STARTING,
               start="2026-11-29T00:00:00Z", official="Nico Daws"),
        _state(3, "Cam Talbot", gc.BENCH, "CBJ", gc.STATUS_NO_GAME),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2)
    assert plan.moves == []
    assert any("leaving G slots unchanged" in n for n in plan.notes)


def test_plan_never_moves_locked_or_ir():
    start = "2026-12-01T00:00:00Z"
    # Locked starter in G cannot be benched; locked bench starter cannot come in.
    goalies = [
        _state(1, "Already Playing", gc.G_SLOT, "TBL", gc.STATUS_NOT_STARTING,
               start=start, locked=True),
        _state(2, "Other G", gc.G_SLOT, "WPG", gc.STATUS_UNCONFIRMED, start=start),
        _state(3, "Confirmed Late", gc.BENCH, "CBJ", gc.STATUS_STARTING, start=start),
        _state(4, "IR Goalie", gc.IR, "BOS", gc.STATUS_STARTING, start=start),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2)
    moved = {m.name for m in plan.moves}
    assert "Already Playing" not in moved
    assert "IR Goalie" not in moved
    assert "Confirmed Late" in moved and "Other G" in moved


def test_plan_prefers_confirmed_over_unconfirmed_in_g():
    start = "2026-12-01T00:00:00Z"
    goalies = [
        _state(1, "Locked Starter", gc.G_SLOT, "TBL", gc.STATUS_STARTING, start=start, locked=True),
        _state(2, "Unconfirmed", gc.G_SLOT, "WPG", gc.STATUS_UNCONFIRMED, start=start),
        _state(3, "Confirmed Bench", gc.BENCH, "CBJ", gc.STATUS_STARTING, start=start, source="dailyfaceoff"),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2, window_starts=[_dt(start)])
    names = {(m.name, m.to_slot) for m in plan.moves}
    assert ("Unconfirmed", gc.BENCH) in names
    assert ("Confirmed Bench", gc.G_SLOT) in names
    assert any("unconfirmed" in r.lower() for r in plan.notify_reasons)


def test_plan_skips_unavailable_even_if_listed_starting():
    start = "2026-12-01T00:00:00Z"
    goalies = [
        _state(1, "Healthy Starter", gc.G_SLOT, "TBL", gc.STATUS_NO_GAME),
        _state(2, "Injured Listed", gc.BENCH, "WPG", gc.STATUS_STARTING,
               start=start, unavailable=True),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2)
    assert plan.moves == []


def test_notify_unconfirmed_only_for_window():
    goalies = [
        _state(1, "Early", gc.G_SLOT, "TBL", gc.STATUS_UNCONFIRMED, start="2026-11-30T18:00:00Z"),
        _state(2, "Later", gc.BENCH, "WPG", gc.STATUS_UNCONFIRMED, start="2026-12-01T00:30:00Z"),
        _state(3, "No Game", gc.G_SLOT, "CBJ", gc.STATUS_NO_GAME),
    ]
    plan = gc.plan_swaps(goalies, g_slots=2, window_starts=[_dt("2026-11-30T18:00:00Z")])
    text = " ".join(plan.notify_reasons)
    assert "Early" in text and "Later" not in text and "No Game" not in text


def test_group_check_times_and_calendar():
    now = _dt("2026-11-30T09:00:00-05:00")
    lead = timedelta(minutes=60)
    goalies = [
        _state(1, "Cam Talbot", gc.BENCH, "CBJ", gc.STATUS_UNCONFIRMED,
               start="2026-12-01T00:00:00Z", away="CBJ", home="PIT"),
        _state(2, "Stuart Skinner", gc.G_SLOT, "WPG", gc.STATUS_UNCONFIRMED,
               start="2026-12-01T00:30:00Z", away="CHI", home="WPG"),
        _state(3, "Andrei Vasilevskiy", gc.G_SLOT, "TBL", gc.STATUS_NO_GAME),
        # Same start as Talbot: group together
        _state(4, "Other", gc.BENCH, "PIT", gc.STATUS_UNCONFIRMED,
               start="2026-12-01T00:00:00Z", away="CBJ", home="PIT"),
        _state(5, "IR one", gc.IR, "BOS", gc.STATUS_UNCONFIRMED,
               start="2026-12-01T02:00:00Z", away="BOS", home="NYR"),
    ]
    groups = gc.group_check_times(goalies, lead, now)
    assert len(groups) == 2  # IR game ignored; two distinct starts
    assert groups[0]["check_at"] == _dt("2026-11-30T18:00:00-05:00") or \
        groups[0]["check_at"].astimezone(TZ).strftime("%H:%M") == "18:00"
    names0 = {g.name for g in groups[0]["goalies"]}
    assert names0 == {"Cam Talbot", "Other"}
    names1 = {g.name for g in groups[1]["goalies"]}
    assert names1 == {"Stuart Skinner"}
    unit = gc.timer_unit_name(groups[0]["check_at"], TZ)
    assert unit == "fh-goalie-check-20261130-1800"
    cal = gc.calendar_spec(groups[0]["check_at"], TZ)
    assert cal.startswith("2026-11-30 18:00:00") and "America/Detroit" in cal

    # A game that already started is marked skipped; a later one is still armed.
    late = _dt("2026-11-30T19:05:00-05:00")
    groups_late = gc.group_check_times(goalies, lead, late)
    by_start = {g["game_start"].strftime("%H:%M"): bool(g.get("skipped")) for g in groups_late}
    # 19:00 ET game has started; 19:30 ET has not.
    assert True in by_start.values() and False in by_start.values()
    starts = [g["game_start"].astimezone(TZ).strftime("%H:%M") for g in groups_late]
    skip_map = {g["game_start"].astimezone(TZ).strftime("%H:%M"): bool(g.get("skipped")) for g in groups_late}
    assert skip_map.get("19:00") is True
    assert skip_map.get("19:30") is False


def test_lineup_payload_is_guard_safe():
    moves = [
        gc.Move(1002, "Out", gc.G_SLOT, gc.BENCH),
        gc.Move(1001, "In", gc.BENCH, gc.G_SLOT),
    ]
    payload = gc.lineup_payload(ec.TEAM, 61, moves, tx_type="ROSTER")
    assert payload["type"] == "ROSTER"
    assert payload["executionType"] == "EXECUTE"
    assert payload["isLeagueManager"] is False
    # Bench first
    assert payload["items"][0]["toLineupSlotId"] == gc.BENCH
    assert payload["items"][0]["type"] == "LINEUP"
    roster = {1001: gc.BENCH, 1002: gc.G_SLOT, 1003: gc.IR}
    assert ec.guard_lineup_payload(payload, roster) is True

    class FakeSession:
        def post(self, *a, **k):
            raise AssertionError("POST WOULD HAVE BEEN SENT")

    # IR must still be refused if a caller ever built such a move
    bad = gc.lineup_payload(ec.TEAM, 61, [gc.Move(1003, "IR", gc.IR, gc.G_SLOT)])
    try:
        ec.post_tx(FakeSession(), bad, roster)
        raise AssertionError("IR move was not refused")
    except ec.GuardRefused:
        pass


def test_filter_starters_for_games():
    games = [_game(1, "2026-12-01T00:00:00Z", "CBJ", "PIT")]
    starters = {
        "CBJ": gc.TeamStarter("CBJ", "Cam Talbot", confirmed=True, source="dailyfaceoff"),
        "BOS": gc.TeamStarter("BOS", "Someone", confirmed=True, source="dailyfaceoff"),
    }
    kept = gc.filter_starters_for_games(starters, games)
    assert "CBJ" in kept and "BOS" not in kept


def test_cli_help():
    import io
    from contextlib import redirect_stdout, redirect_stderr
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            gc.main(["--help"])
    except SystemExit as e:
        assert e.code == 0
    text = out.getvalue()
    assert "schedule" in text and "check" in text
    assert "lineup" in text.lower()


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print("GOALIE CHECK TESTS:", "ALL PASS" if fails == 0 else f"{fails} FAILED")
    return fails == 0


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
