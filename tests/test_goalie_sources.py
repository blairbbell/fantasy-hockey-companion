"""Offline tests for goalie_sources: saved sample pages (invented names), blending, cache, fail-soft fetch."""
import json
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
try:
    from fh_companion import goalie_sources as GS, goalie_check as GC
except ImportError:
    import goalie_sources as GS, goalie_check as GC

TZ = GC.local_tz()

DFO_ROWS = [
    {"homeTeamAbbreviation": "BOS", "homeGoalieName": "Sam Netminder", "homeNewsStrengthName": "Confirmed",
     "awayTeamAbbreviation": "DET", "awayGoalieName": "Pat Stopper", "awayNewsStrengthName": None},
    {"homeTeamAbbreviation": "TBL", "homeGoalieName": "Vic Wall", "homeNewsStrengthName": "Likely",
     "awayTeamAbbreviation": "NJ", "awayGoalieName": "Lou Pad", "awayNewsStrengthName": "Unconfirmed"},
]
DFO_HTML = '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps(
    {"props": {"pageProps": {"data": DFO_ROWS}}}) + "</script></html>"


def rw_box(away, home, ga, sa, gh, sh):
    def lst(side, name, st):
        word = {"confirmed": "Confirmed", "expected": "Expected", "unknown": "Unknown"}[st]
        return (f'<ul class="lineup__list is-{side}"><li class="lineup__player-highlight">'
                f'<div class="lineup__player-highlight-name"><a href="/p/1">{name}</a></div>'
                f'<div class="flex-row align-center is-{st}"><div class="dot"></div>{word}</div></li>'
                f'<li class="lineup__title">POWER PLAY #1</li><li class="lineup__player"><div class="lineup__pos">C</div></li></ul>')
    return (f'<div class="lineup is-nhl"><div class="lineup__meta"><div class="lineup__time">1:00 PM ET</div></div>'
            f'<a class="lineup__team is-visit"><div class="lineup__abbr">{away}</div></a>'
            f'<a class="lineup__team is-home"><div class="lineup__abbr">{home}</div></a>'
            + lst("visit", ga, sa) + lst("home", gh, sh) + "</div>")


RW_TODAY = "<html>" + rw_box("SJS", "NYI", "A. Other", "confirmed", "Ben Island", "expected") + "</html>"
RW_TOMORROW = "<html>" + rw_box("DET", "BOS", "Pat Stopper", "expected", "S. Netminder", "confirmed") \
    + rw_box("TBL", "OTT", "V. Wall", "expected", "Q. Senator", "unknown") + "</html>"


def test_parse_dailyfaceoff():
    reads = GS.parse_dailyfaceoff(DFO_HTML)
    d = {(r.team, r.name): r.status for r in reads}
    assert d[("BOS", "Sam Netminder")] == "confirmed"
    assert d[("TBL", "Vic Wall")] == "likely"
    assert d[("DET", "Pat Stopper")] == "unconfirmed"      # a name with no strength is only a default pick
    assert d[("NJD", "Lou Pad")] == "unconfirmed"          # NJ normalised
    assert GS.parse_dailyfaceoff("<html>no data</html>") == []


def test_parse_rotowire_and_page_choice():
    today, tomorrow = GS.parse_rotowire(RW_TODAY), GS.parse_rotowire(RW_TOMORROW)
    assert today[0]["teams"] == ("SJS", "NYI") and len(tomorrow) == 2
    got = {(r.team, r.name): r.status for g in tomorrow for r in g["reads"]}
    assert got[("BOS", "S. Netminder")] == "confirmed" and got[("DET", "Pat Stopper")] == "likely"
    assert got[("OTT", "Q. Senator")] == "unconfirmed"
    reads = GS.rotowire_reads_for_games([today, tomorrow], {("DET", "BOS"), ("TBL", "OTT")})
    assert {r.team for r in reads} == {"DET", "BOS", "TBL", "OTT"}
    assert GS.rotowire_reads_for_games([today, tomorrow], {("AAA", "BBB")}) == []
    assert GS.parse_rotowire("<html></html>") == []


def R(src, team, name, st):
    return GS.Read(src, team, name, st)


def test_blend_mapping():
    c = GS.cfg()
    p, _, conf = GS.blend("Sam Netminder", 0.5, [R("dailyfaceoff", "BOS", "Sam Netminder", "confirmed")], c)
    assert 0.93 <= p <= 0.97 and conf == "Sam Netminder"
    p, _, _ = GS.blend("Backup Guy", 0.5, [R("dailyfaceoff", "BOS", "Sam Netminder", "confirmed")], c)
    assert p <= 0.08
    p, _, conf = GS.blend("Sam Netminder", 0.4, [R("rotowire", "BOS", "S. Netminder", "likely")], c)
    assert 0.6 < p < 0.8 and conf is None
    p, _, _ = GS.blend("Backup Guy", 0.4, [R("rotowire", "BOS", "S. Netminder", "likely")], c)
    assert p < 0.4
    # unconfirmed reads carry no information: prior stands (or None when there is none)
    assert GS.blend("X", 0.42, [R("dailyfaceoff", "BOS", "Y", "unconfirmed")], c)[0] == 0.42
    assert GS.blend("X", None, [], c)[0] is None


def test_blend_agreement_and_conflict():
    c = GS.cfg()
    one, _, _ = GS.blend("Sam Netminder", 0.3, [R("rotowire", "BOS", "Sam Netminder", "likely")], c)
    two, _, _ = GS.blend("Sam Netminder", 0.3, [R("rotowire", "BOS", "Sam Netminder", "likely"),
                                                R("dailyfaceoff", "BOS", "Sam Netminder", "likely")], c)
    assert two > one
    # confirmed beats a conflicting projection
    p, _, _ = GS.blend("Sam Netminder", 0.5, [R("rotowire", "BOS", "Sam Netminder", "likely"),
                                              R("nhl", "BOS", "Other Guy", "confirmed")], c)
    assert p < 0.2
    p, _, _ = GS.blend("Sam Netminder", 0.5, [R("rotowire", "BOS", "Other Guy", "likely"),
                                              R("nhl", "BOS", "Sam Netminder", "confirmed")], c)
    assert p > 0.9
    for bad in ({"nope": 1},):
        try:
            GS.cfg(bad)
        except ValueError:
            continue
        raise AssertionError


def _game_json(day):
    st = datetime(day.year, day.month, day.day, 18, 0, tzinfo=timezone.utc)
    return json.dumps({"gameWeek": [{"games": [
        {"id": 11, "startTimeUTC": st.strftime("%Y-%m-%dT%H:%M:%SZ"), "awayTeam": {"abbrev": "DET"}, "homeTeam": {"abbrev": "BOS"}, "gameState": "FUT"},
        {"id": 12, "startTimeUTC": st.strftime("%Y-%m-%dT%H:%M:%SZ"), "awayTeam": {"abbrev": "TBL"}, "homeTeam": {"abbrev": "OTT"}, "gameState": "FUT"}]}]})


def test_fetch_day_blends_sources_caches_and_fails_soft():
    day = date(2026, 12, 5)
    now = datetime(2026, 12, 5, 9, 0, tzinfo=TZ).timestamp()
    calls = []

    def fetch(url, timeout, accept):
        calls.append(url)
        if "/schedule/" in url: return 200, _game_json(day), ""
        if "dailyfaceoff" in url: return 200, DFO_HTML, ""
        if "rotowire" in url: return 200, (RW_TOMORROW if "tomorrow" in url else RW_TODAY), ""
        raise RuntimeError("boxscore not up")   # NHL source down

    with tempfile.TemporaryDirectory() as d:
        cp = Path(d) / "cache.json"
        out = GS.fetch_day(day, TZ, cp, ttl=600, fetch=fetch, now=now)
        assert out["status"]["rotowire"].startswith("ok") and out["status"]["dailyfaceoff"].startswith("ok")
        assert out["status"]["nhl"].startswith("failed") or out["status"]["nhl"].startswith("ok 0")
        assert {r.source for r in out["reads"]["BOS"]} == {"dailyfaceoff", "rotowire"}
        n = len(calls)
        again = GS.fetch_day(day, TZ, cp, ttl=600, fetch=fetch, now=now + 60)
        assert again["status"]["rotowire"].startswith("cached") and len(again["reads"]["BOS"]) == 2
        assert sum(1 for u in calls[n:] if "rotowire" in u) == 0
        assert "Netminder" in cp.read_text() and "<html" not in cp.read_text()   # parsed reads only, never pages
        # site down: stale cache is used, then nothing when no cache
        def down(url, timeout, accept):
            if "/schedule/" in url: return 200, _game_json(day), ""
            raise RuntimeError("down")
        stale = GS.fetch_day(day, TZ, cp, ttl=0, fetch=down, now=now + 3600)
        assert stale["status"]["rotowire"].startswith("stale") and stale["reads"]["BOS"]
        none = GS.fetch_day(day, TZ, Path(d) / "other.json", ttl=0, fetch=down, now=now)
        assert none["reads"] == {} and none["status"]["rotowire"].startswith("failed")


def test_goalie_check_swaps_to_projected_backup_on_b2b():
    """Web says the bench goalie starts a back-to-back: he comes in only if clearly better in expected points."""
    st = datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc)
    def g(i, name, slot, status, v, p, likely=False):
        game = GC.NhlGame(i, st, "AAA", f"T{i}", "FUT")
        return GC.GoalieState(id=i, name=name, slot=slot, team=f"T{i}", status=status, game=game, value=v, start_prob=p, web_likely=likely)
    a = g(1, "Starter", 5, GC.STATUS_UNCONFIRMED, 5.0, 0.15)             # web: backup will start
    b = g(2, "Backup", 7, GC.STATUS_UNCONFIRMED, 3.5, 0.80, likely=True)
    plan = GC.plan_swaps([a, b], g_slots=1)
    assert [(m.name, m.to_slot) for m in plan.moves] == [("Starter", 7), ("Backup", 5)], plan.notes
    assert any("projected by web" in n for n in plan.notify_reasons)
    b.start_prob = 0.45                                                   # 3.5*.45=1.6 vs 5*.15=.75: but not "likely"
    b.web_likely = False
    assert GC.plan_swaps([a, b], g_slots=1).moves == []
    a.start_prob, b.start_prob, b.web_likely = 0.6, 0.8, True            # 3.0 vs 2.8 -> inside the 25% margin
    assert GC.plan_swaps([a, b], g_slots=1).moves == []


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"PASS  {name}")
            except Exception as e:  # noqa: BLE001
                import traceback; traceback.print_exc()
                fails += 1; print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
