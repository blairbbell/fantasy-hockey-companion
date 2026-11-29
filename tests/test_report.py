"""Report tests: fake fixtures only, no network, no cookies.
Run: python3 -m tests.test_report   (or pytest)"""
import copy
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("FH_LEAGUE_ID", "1")
os.environ.setdefault("FH_TEAM_ID", "1")
from fh_companion import report as R
from fh_companion.config import CFG

FIX = Path(__file__).parent / "fixtures" / "report_snapshot.json"
NOW = datetime(2030, 1, 8, 9, 30, 0)
OK_LINE = ("2030-01-08 09:03:46 EST OK mode=run | HTTP 200 sp 43 | team 1: Sample Team | roster 6 | "
           "set: mode=run spids=43..194 ok=2 already=150 partial=0 planned=0 fail=0 | "
           "verify: mode=verify spids=43..194 ok=0 already=152 partial=0 planned=0 fail=0 | not-active: Sample Injured Six=INJURY_RESERVE")


def snap():
    return json.loads(FIX.read_text())


def cfg(tmp, line=None):
    c = dict(CFG)
    logs = Path(tmp) / "logs"
    logs.mkdir(exist_ok=True)
    if line is not None:
        (logs / "LAST_STATUS").write_text(line + "\n")
    (logs / "daily_20300108.log").write_text("===== start\n--- pull exit=0\n")
    c.update(status_file=logs / "LAST_STATUS", log_dir=logs, analysis_file=Path(tmp) / "none.json", adds_limit=None, stale_hours=26)
    return c


def test_status_ok():
    with tempfile.TemporaryDirectory() as t:
        s = R.read_status(*[cfg(t, OK_LINE)[k] for k in ("status_file", "log_dir")], now=NOW)
        assert s["state"] == "ok" and s["level"] == "good" and s["sp"] == 43
        assert s["set"]["days"] == 152 and s["set"]["fail"] == 0 and s["verify"]["fail"] == 0
        assert s["log_name"] == "daily_20300108.log"


def test_status_stale():
    with tempfile.TemporaryDirectory() as t:
        c = cfg(t, OK_LINE)
        s = R.read_status(c["status_file"], c["log_dir"], now=NOW + timedelta(hours=27))
        assert s["state"] == "stale" and s["level"] == "bad"
        html = R.render(R.build_model(snap(), c, now=NOW + timedelta(hours=27)))
        assert "STALE" in html and "card bad" in html


def test_status_missing():
    with tempfile.TemporaryDirectory() as t:
        c = cfg(t, None)
        s = R.read_status(c["status_file"], c["log_dir"], now=NOW)
        assert s["state"] == "missing" and s["level"] == "bad"
        assert "MISSING" in R.render(R.build_model(snap(), c, now=NOW))


def test_status_fail():
    with tempfile.TemporaryDirectory() as t:
        c = cfg(t, "2030-01-08 09:01:00 EST FAIL AUTH (pull): ESPN 401/403 - cookies expired")
        s = R.read_status(c["status_file"], c["log_dir"], now=NOW)
        assert s["state"] == "fail" and s["level"] == "bad"
        c2 = cfg(t, OK_LINE.replace("partial=0 planned=0 fail=0 | verify", "partial=0 planned=0 fail=2 | verify"))
        assert R.read_status(c2["status_file"], c2["log_dir"], now=NOW)["state"] == "fail"


def test_pending_adds_and_ir():
    with tempfile.TemporaryDirectory() as t:
        tx = R.transactions_ir(snap(), cfg(t, OK_LINE))
        assert len(tx["pending"]) == 1
        p = tx["pending"][0]
        assert p["add"] == ["Sample Waiver Claim"] and p["drop"] == ["Sample Wing Two"] and p["processes"]
        assert (tx["adds_limit"], tx["adds_used"], tx["adds_left"]) == (4, 1, 3)
        assert [r["name"] for r in tx["ir"]] == ["Sample Injured Six"] and tx["healthy_in_ir"] == []
        assert "class='alert'" not in R.render(R.build_model(snap(), cfg(t, OK_LINE), now=NOW))


def test_healthy_player_in_ir_warns():
    with tempfile.TemporaryDirectory() as t:
        s = snap()
        bad = copy.deepcopy(s["team"]["entries"][0])
        bad.update(playerId=9050, lineupSlotId=8, injuryStatus="NORMAL")
        bad["player"].update(id=9050, fullName="Sample Healthy In IR", injuryStatus="ACTIVE", injured=False)
        s["team"]["entries"].append(bad)
        dtd = copy.deepcopy(bad)
        dtd.update(playerId=9051)
        dtd["player"].update(id=9051, fullName="Sample Day To Day In IR", injuryStatus="DAY_TO_DAY")
        s["team"]["entries"].append(dtd)
        c = cfg(t, OK_LINE)
        tx = R.transactions_ir(s, c)
        assert {h["name"] for h in tx["healthy_in_ir"]} == {"Sample Healthy In IR", "Sample Day To Day In IR"}
        html = R.render(R.build_model(s, c, now=NOW))
        assert html.count("class='alert'") == 2 and "blocks every add" in html


def test_adds_limit_config_override_and_zero_left():
    with tempfile.TemporaryDirectory() as t:
        c = cfg(t, OK_LINE)
        c["adds_limit"] = 1
        tx = R.transactions_ir(snap(), c)
        assert tx["adds_left"] == 0 and tx["adds_limit_source"] == "config"


def test_recent_form():
    with tempfile.TemporaryDirectory() as t:
        rows = {r["name"]: r for r in R.recent_form(snap(), cfg(t, OK_LINE), {9001: "AAA"})}
        c1 = rows["Sample Center One"]
        assert (c1["ppg7"], c1["ppg15"], c1["proj_ppg"], c1["team"]) == (3.0, 2.7, 2.5, "AAA")
        assert c1["trend"] == 0.2
        g = rows["Sample Goalie Four"]   # 2 GS: 4*1 -5 +0.2*50 +0 +1 = 10 -> 5.0
        assert g["ppg7"] == 5.0 and g["gp7"] == 2
        assert rows["Sample Bench Five"]["ppg7"] is None


def test_render_has_all_sections_and_escapes():
    with tempfile.TemporaryDirectory() as t:
        s = snap()
        s["team"]["entries"][0]["player"]["fullName"] = "<script>x</script>"
        html = R.render(R.build_model(s, cfg(t, OK_LINE), now=NOW))
        for sid in ("id='status'", "id='transactions'", "id='games'", "id='form'"):
            assert sid in html
        assert "<script>" not in html and "&lt;script&gt;" in html


def test_read_only_no_write_methods():
    assert not any(hasattr(R.ReadOnlySession, m) for m in ("post", "put", "patch", "delete"))
    src = Path(R.__file__).read_text()
    assert "lm-api-writes" not in src and "post_tx" not in src and "espn_common" not in src
    assert '"GET"' in src and ".post(" not in src


def test_cli_fixture_writes_html():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "index.html"
        assert R.main(["--fixture", str(FIX), "--out", str(out), "--json", str(Path(t) / "m.json")]) == 0
        html = out.read_text()
        assert "Pending moves" in html and json.loads((Path(t) / "m.json").read_text())["tx"]["pending"]
        dated = Path(t) / "report-20300108.html"
        assert dated.exists() and "Pending moves" in dated.read_text()
        assert "Previous reports" in html and "report-20300108.html" in html



def test_alert_quiet_when_ok_and_ir_clean():
    with tempfile.TemporaryDirectory() as t:
        model = R.build_model(snap(), cfg(t, OK_LINE), now=NOW)
        assert R.alert_events(model) == []
        assert R.alert_event(model) is None
        assert R.maybe_notify(model, notify_cmd="", dry_run=False) == 0


def test_alert_healthy_in_ir():
    with tempfile.TemporaryDirectory() as t:
        s = snap()
        bad = copy.deepcopy(s["team"]["entries"][0])
        bad.update(playerId=9050, lineupSlotId=8, injuryStatus="NORMAL")
        bad["player"].update(id=9050, fullName="Sample Healthy In IR", injuryStatus="ACTIVE", injured=False)
        s["team"]["entries"].append(bad)
        model = R.build_model(s, cfg(t, OK_LINE), now=NOW)
        ev = R.alert_event(model)
        assert ev is not None and ev["kind"] == "healthy_in_ir"
        assert ev["title"] == "Fantasy hockey: healthy player in IR"
        assert "Sample Healthy In IR" in ev["message"]
        assert "daily job cannot make IR moves" in ev["message"]


def test_alert_run_failed_and_combined():
    with tempfile.TemporaryDirectory() as t:
        fail_line = "2030-01-08 09:01:00 EST FAIL AUTH (pull): ESPN 401/403 - cookies expired"
        ev = R.alert_event(R.build_model(snap(), cfg(t, fail_line), now=NOW))
        assert ev is not None and ev["kind"] == "run_failed"
        assert ev["title"] == "Fantasy hockey: lineup run needs a look"
        assert ev["message"]

        s = snap()
        bad = copy.deepcopy(s["team"]["entries"][0])
        bad.update(playerId=9050, lineupSlotId=8)
        bad["player"].update(id=9050, fullName="Sample Healthy In IR", injuryStatus="ACTIVE", injured=False)
        s["team"]["entries"].append(bad)
        ev2 = R.alert_event(R.build_model(s, cfg(t, fail_line), now=NOW))
        assert ev2 is not None and ev2["kind"] == "multiple"
        assert ev2["title"] == "Fantasy hockey: needs a look"
        assert "lineup run needs a look" in ev2["message"] and "healthy player in IR" in ev2["message"]


def test_notify_cmd_and_dry_run():
    with tempfile.TemporaryDirectory() as t:
        helper = Path(t) / "n.py"
        dest = Path(t) / "out.txt"
        helper.write_text(
            "import sys\nfrom pathlib import Path\n"
            "Path(sys.argv[1]).write_text(sys.argv[2] + chr(10) + sys.argv[3] + chr(10))\n"
        )
        s = snap()
        bad = copy.deepcopy(s["team"]["entries"][0])
        bad.update(playerId=9050, lineupSlotId=8)
        bad["player"].update(id=9050, fullName="Sample Healthy In IR", injuryStatus="ACTIVE", injured=False)
        s["team"]["entries"].append(bad)
        model = R.build_model(s, cfg(t, OK_LINE), now=NOW)
        cmd = f"{sys.executable} {helper} {dest}"
        assert R.maybe_notify(model, notify_cmd=cmd, dry_run=True) == 0
        assert not dest.exists()
        assert R.maybe_notify(model, notify_cmd=cmd, dry_run=False) == 0
        body = dest.read_text()
        assert "Fantasy hockey: healthy player in IR" in body
        assert "Sample Healthy In IR" in body
        quiet = R.build_model(snap(), cfg(t, OK_LINE), now=NOW)
        dest2 = Path(t) / "quiet.txt"
        cmd2 = f"{sys.executable} {helper} {dest2}"
        assert R.maybe_notify(quiet, notify_cmd=cmd2, dry_run=False) == 0
        assert not dest2.exists()


def test_cli_notify_dry_run_quiet_on_clean_fixture():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "index.html"
        assert R.main(["--fixture", str(FIX), "--out", str(out), "--notify-dry-run"]) == 0
        assert out.exists()


def test_week_schedule_counts_and_open_days():
    with tempfile.TemporaryDirectory() as t:
        week = R.week_schedule(snap(), cfg(t, OK_LINE))
        assert week is not None and week["start_slots"] == 13 and week["matchup"] == 7
        assert week["remaining"] == [43, 44, 45, 46, 47, 48, 49]
        by_name = {r["name"]: r for r in week["players"]}
        assert by_name["Sample Center One"]["games_week"] == 3
        assert by_name["Sample Center One"]["games_left"] == 3
        assert by_name["Sample Goalie Four"]["games_week"] == 2
        assert by_name["Sample Injured Six"]["ir"] is True
        # IR player is not counted toward filling start slots
        day = {d["spid"]: d for d in week["days"]}
        assert day[43]["players_with_games"] == 5 and day[43]["unused_slots"] == 8 and day[43]["open"]
        assert day[44]["players_with_games"] == 0 and day[44]["open"]
        assert day[46]["players_with_games"] == 1
        assert len(week["open_days"]) == 7
        html = R.render(R.build_model(snap(), cfg(t, OK_LINE), now=NOW))
        assert "id='games'" in html and "unused start slots" in html and "Games left this week" in html


def test_week_schedule_absent_without_pro_teams():
    s = snap()
    s.pop("proTeams")
    assert R.week_schedule(s, {}) is None
    with tempfile.TemporaryDirectory() as t:
        html = R.render(R.build_model(s, cfg(t, OK_LINE), now=NOW))
        assert "id='games'" not in html


def test_report_history_links_and_dated_copy():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "index.html"
        older = Path(t) / "report-20300107.html"
        older.write_text("<html>old</html>")
        hist = R.list_report_history(out, when=NOW)
        hrefs = [h["href"] for h in hist]
        assert hrefs[0] == "report-20300108.html" and "report-20300107.html" in hrefs
        model = R.build_model(snap(), cfg(t, OK_LINE), now=NOW, history=hist)
        R.write_report_with_history(out, R.render(model), when=NOW)
        assert out.exists() and (Path(t) / "report-20300108.html").exists()
        assert "report-20300107.html" in out.read_text()
        # never deletes index.html; dated copy is a sibling
        assert "Fantasy hockey report" in (Path(t) / "report-20300108.html").read_text()


def test_weekly_summary_sunday_only():
    with tempfile.TemporaryDirectory() as t:
        sun_line = ("2030-01-13 09:03:46 EST OK mode=run | HTTP 200 sp 48 | team 1: Sample Team | roster 6 | "
                    "set: mode=run spids=48..194 ok=1 already=150 partial=0 planned=0 fail=0 | "
                    "verify: mode=verify spids=48..194 ok=0 already=151 partial=0 planned=0 fail=0 | not-active: Sample Injured Six=INJURY_RESERVE")
        c = cfg(t, sun_line)
        c["season_start"] = "2029-11-27"  # scoring period 43 = 2030-01-08
        logs = Path(c["log_dir"])
        (logs / "daily_20300108.log").write_text("[43 2030-01-08] ok sit=[]\n[44 2030-01-09] already sit=[]\n")
        (logs / "daily_20300110.log").write_text("[45 2030-01-10] ok sit=[]\n")
        (logs / "goalie_check_20300108.log").write_text("swap: Sample Goalie Four G->BN, Other BN->G\n")
        tue = R.build_model(snap(), c, now=NOW)
        assert tue["weekly"] is None
        sun = datetime(2030, 1, 13, 9, 30, 0)
        model = R.build_model(snap(), c, now=sun)
        w = model["weekly"]
        assert w is not None and w["points"] == 12.5
        assert w["lineup_days"] == 2 and w["lineup_periods"] == 2
        assert w["goalie_swaps"] == 1
        assert "Week 7" in w["message"] and "12.5 points" in w["message"]
        assert "2 day(s)" in w["message"] and "Starting-goalie swaps: 1" in w["message"]
        assert "No alerts" in w["message"]
        # maybe_notify sends the weekly message on Sunday even when IR is clean
        helper = Path(t) / "n.py"
        dest = Path(t) / "week.txt"
        helper.write_text(
            "import sys\nfrom pathlib import Path\n"
            "Path(sys.argv[1]).write_text(sys.argv[2] + chr(10) + sys.argv[3] + chr(10))\n"
        )
        cmd = f"{sys.executable} {helper} {dest}"
        assert R.maybe_notify(model, notify_cmd=cmd, dry_run=False) == 0
        body = dest.read_text()
        assert "Fantasy hockey: weekly summary" in body
        assert "12.5 points" in body
        # Tuesday stays quiet
        dest2 = Path(t) / "tue.txt"
        cmd2 = f"{sys.executable} {helper} {dest2}"
        assert R.maybe_notify(tue, notify_cmd=cmd2, dry_run=False) == 0
        assert not dest2.exists()


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("PASS ", name)
            except Exception as e:  # noqa: BLE001
                fails += 1; print("FAIL ", name, type(e).__name__, e)
    print("REPORT TESTS:", "ALL PASS" if not fails else f"{fails} FAILED")
    return not fails


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
