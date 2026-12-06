"""Offline tests for heal (retry wrappers). No network, no ESPN, no real notifications."""
import sys, tempfile, types
from pathlib import Path
from fh_companion import heal as H

H.NOTIFY = ""
_fails = [0]
def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: _fails[0] += 1


def main():
    _fails[0] = 0

    class Mod:  # stands in for goalie_check (module with notify)
        def __init__(self): self.sent = []
        def notify(self, t, m, cmd, dry_run=False, log=None): self.sent.append(t)

    def runner(results, mod):
        it = iter(results)
        def run(args, log):
            r = next(it)
            mod.notify(f"attempt says {r}", "msg", None, False, log)
            if isinstance(r, Exception): raise r
            return r
        return run

    logs = []; log = logs.append; sleeps = []
    m = Mod(); rc = H.retry_check(runner([0], m), None, log, m, (1, 2), sleep=sleeps.append)
    check("success first try: no retry, notification sent", rc == 0 and sleeps == [] and m.sent == ["attempt says 0"])
    m = Mod(); sleeps = []; rc = H.retry_check(runner([1, 0], m), None, log, m, (1, 2), sleep=sleeps.append)
    check("fail then success: failed attempt's alert dropped", rc == 0 and sleeps == [1] and m.sent == ["attempt says 0"])
    m = Mod(); sleeps = []; rc = H.retry_check(runner([1, 1, 1], m), None, log, m, (1, 2), sleep=sleeps.append)
    check("all fail: only the final failure alerts", rc == 1 and sleeps == [1, 2] and m.sent == ["attempt says 1"])
    m = Mod(); sleeps = []; rc = H.retry_check(runner([3], m), None, log, m, (1, 2), sleep=sleeps.append)
    check("guard refused (3) never retried, alert sent", rc == 3 and sleeps == [] and m.sent == ["attempt says 3"])
    m = Mod(); sleeps = []; rc = H.retry_check(runner([2], m), None, log, m, (1, 2), sleep=sleeps.append)
    check("cookies expired (2) never retried", rc == 2 and sleeps == [])
    m = Mod(); sleeps = []; rc = H.retry_check(runner([RuntimeError("blip"), 0], m), None, log, m, (1, 2), sleep=sleeps.append)
    check("exception on an early attempt is retried", rc == 0 and sleeps == [1])
    m = Mod(); raised = False
    try: H.retry_check(runner([1, 1, RuntimeError("down")], m), None, log, m, (1, 2), sleep=lambda s: None)
    except RuntimeError: raised = True
    check("exception on the final attempt propagates to the caller's handler", raised)
    check("notify restored after retries", m.notify.__func__ is Mod.notify)

    check("classify OK", H.classify("OK mode=run | HTTP 200") == "ok")
    check("classify AUTH", H.classify("FAIL AUTH (pull): ESPN 401") == "auth")
    check("classify GUARD", H.classify("FAIL GUARD (set): refused") == "guard")
    check("classify FAIL", H.classify("FAIL (verify) exit=1") == "fail")
    check("arm failure detected in last run only", H.arm_failed_today("x daily_lineups.sh mode=run\n--- pre-game check schedule failed\n daily_lineups.sh mode=run\nok")
          is False and H.arm_failed_today("daily_lineups.sh mode=run\n--- pre-game check schedule failed (lineups already set)") is True)

    with tempfile.TemporaryDirectory() as td:
        H.LOGDIR = Path(td)
        seq = iter(["2026-12-07 09:01:00 EST FAIL (pull) exit=1. Log", "2026-12-07 09:05:00 EST FAIL (verify): fail=1",
                    "2026-12-07 09:20:00 EST OK mode=run | HTTP 200"])
        calls = []
        def fake_run(cmd, env=None, **k):
            calls.append(env["FH_ATTEMPT_STATUS_FILE"])
            Path(env["FH_ATTEMPT_STATUS_FILE"]).write_text(next(seq))
            return types.SimpleNamespace(returncode=0)
        sl = []
        rc = H.daily(delays=(1, 2, 3), sleep=sl.append, run=fake_run, post_steps=False)
        final = (Path(td) / "LAST_STATUS").read_text()
        check("daily: retried twice then OK; LAST_STATUS = final OK only", rc == 0 and sl == [1, 2] and "OK mode=run" in final and len(calls) == 3)
        check("daily: attempts write to a side status file", all(c.endswith(".attempt_status") for c in calls))
        seq = iter(["2026-12-07 09:01:00 EST FAIL AUTH (pull): ESPN 401/403"])
        sl = []
        rc = H.daily(delays=(1, 2, 3), sleep=sl.append, run=fake_run, post_steps=False)
        check("daily: AUTH failure not retried, final status written", rc == 1 and sl == [] and "FAIL AUTH" in (Path(td) / "LAST_STATUS").read_text())
        seq = iter(["x FAIL (pull)"] * 4); sl = []
        rc = H.daily(delays=(1, 2, 3), sleep=sl.append, run=fake_run, post_steps=False)
        check("daily: gives up after 4 attempts", rc == 1 and sl == [1, 2, 3])
    print("ALL PASS" if not _fails[0] else f"{_fails[0]} FAILED")
    return 1 if _fails[0] else 0


if __name__ == "__main__":
    sys.exit(main())
