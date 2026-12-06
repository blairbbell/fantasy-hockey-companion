"""Offline tests for approvals + the tap listener. Temp state only; no network, no ESPN, no real notifications."""
import ast, json, os, sys, tempfile, time
from datetime import datetime, timedelta
from pathlib import Path
from fh_companion import approvals as AP
from fh_companion import approval_server as SRV
fails = 0
def check(name, cond):
    global fails
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond: fails += 1

SUG = [{"n": 1, "add": "Add One", "add_id": 11, "add_team": "AAA", "drop": "Drop One", "drop_id": 21, "gain": 4.0, "ros_gain": 12.0},
       {"n": 2, "add": "Add Two", "add_id": 12, "add_team": "BBB", "drop": "Drop Two", "drop_id": 22, "gain": 2.0, "ros_gain": 6.0}]
FORBIDDEN_STR = ("espn", "lm-api", "/transactions", "swid", "cookie", "post_tx", "set_lineups", "add_drop_once", "ir_moves", "FREEAGENT")
FORBIDDEN_CALLS = {"post_tx", "post", "put", "delete", "patch", "system", "Popen", "execv", "exec", "eval", "exec"}
TAP_PATH = ("fh_companion/approvals.py", "fh_companion/approval_server.py")


def tap_path_problems(root):
    """Static check over the tap path and everything local it imports (transitively)."""
    seen, todo, bad = set(), list(TAP_PATH), []
    while todo:
        f = todo.pop()
        if f in seen: continue
        seen.add(f); src = (Path(root) / f).read_text(); tree = ast.parse(src)
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                fn = n.func; nm = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if nm in FORBIDDEN_CALLS: bad.append(f"{f}: call {nm}()")
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
                for m in mods:
                    base = m.split(".")[-1] if isinstance(n, ast.ImportFrom) and n.level else m.split(".")[0]
                    if isinstance(n, ast.ImportFrom) and n.level and not n.module:
                        mods2 = [a.name for a in n.names]
                    else: mods2 = [base]
                    for b2 in mods2:
                        for cand in (f"{Path(f).parent}/{b2}.py", f"{b2}.py"):
                            if (Path(root) / cand).exists(): todo.append(cand); break
                    if base in ("requests", "http_client") or (f.endswith("approval_server.py") and base == "subprocess"): bad.append(f"{f}: import {base}")
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                # config.py (settings loader: names the cookie FILE PATH and the ESPN URL, never reads or calls them) may mention those words; nothing else may
                words = [w for w in FORBIDDEN_STR if not (w in ("cookie", "espn") and f.endswith("config.py"))]
                if any(w.lower() in n.value.lower() for w in words): bad.append(f"{f}: string {n.value[:40]!r}")
    return bad, seen


def main():
    global fails
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        AP.STATE, AP.EVENTS = t / "logs" / "approvals.json", t / "logs" / "approvals_log.jsonl"
        AP.NOTIFY = ""; AP.NTFY_URL = "http://ntfy.test"; AP.NTFY_TOKEN_FILE = t / "none"; AP.WEBHOOK_FILE = t / "nohook"
        now = datetime(2026, 12, 7, 9, 35)
        recs = AP.register("digest", SUG, now)
        check("register: one record per numbered suggestion with exact add/drop ids, expiry and a random token",
              len(recs) == 2 and recs[0]["add"] == {"id": 11, "name": "Add One", "team": "AAA"} and recs[0]["drop"]["id"] == 21
              and recs[0]["expires"] == (now + timedelta(hours=48)).isoformat(timespec="seconds") and recs[0]["token"] != recs[1]["token"] and len(recs[0]["token"]) >= 20)
        check("state file is private (0600)", oct(os.stat(AP.STATE).st_mode)[-3:] == "600")
        ok, msg, r = AP.approve(recs[0]["token"], now + timedelta(hours=1), "10.0.0.5")
        check("approve records exactly that suggestion", ok and r["n"] == 1 and r["status"] == "approved" and "Add One" in msg and "token" not in r)
        ok2, msg2, _ = AP.approve(recs[0]["token"], now + timedelta(hours=2))
        check("single use: the same token cannot approve twice", not ok2 and "already approved" in msg2)
        check("approving #1 leaves #2 pending", [x["status"] for x in AP.listing(("pending",))] == ["pending"] and AP.listing(("pending",))[0]["n"] == 2)
        ok3, msg3, _ = AP.approve(recs[1]["token"], now + timedelta(hours=49))
        check("expired tokens are refused and marked expired", not ok3 and "expired" in msg3 and len(AP.listing(("expired",))) == 1)
        ok4, _, rr = AP.approve("not-a-real-token", now)
        check("unknown token refused", not ok4 and rr is None)
        n2 = AP.register("digest", SUG[:1], now + timedelta(days=3))
        s2 = AP.register("news", SUG[:1], now)
        s3 = AP.register("digest", SUG[1:], now + timedelta(days=4))
        check("superseded items cannot be approved", not AP.approve(n2[0]["token"], now + timedelta(days=4, hours=1))[0])
        check("other sources are not superseded", AP.approve(s2[0]["token"], now + timedelta(hours=1))[0])
        check("list shows approved, not done; no tokens printed", all("token" not in x for x in AP.listing(("approved",))) and len(AP.listing(("approved",))) == 2)
        done_id = AP.listing(("approved",))[0]["id"]
        check("mark done only from approved", AP.mark_done(done_id, "ran one-off") and not AP.mark_done(done_id) and not AP.mark_done("nope"))
        ev = [json.loads(l) for l in AP.EVENTS.read_text().splitlines()]
        check("event log: created/approved/rejected/expired/superseded/done recorded",
              {e["event"] for e in ev} >= {"created", "approved", "rejected", "expired", "superseded", "done"} and all("token" not in e for e in ev))
        # listener logic
        SRV._fails.clear()
        fresh = AP.register("midweek", SUG, datetime.now())
        code, text = SRV.handle("GET", f"/approve/{fresh[0]['token']}", "10.0.0.5")
        check("GET never approves (link previews are safe)", code == 405 and AP.listing(("pending",))[-1]["status"] == "pending")
        code, text = SRV.handle("POST", f"/approve/{fresh[0]['token']}", "10.0.0.5")
        check("POST approves once", code == 200 and "approved #1" in text)
        code, _ = SRV.handle("POST", f"/approve/{fresh[0]['token']}", "10.0.0.5")
        check("second POST is refused (409)", code == 409)
        check("other paths 404", SRV.handle("POST", "/etc/passwd", "10.0.0.5")[0] == 404 and SRV.handle("POST", "/approve", "10.0.0.5")[0] == 404)
        for i in range(SRV.FAIL_LIMIT): SRV.handle("POST", f"/approve/bad{i}", "10.0.0.9")
        code, _ = SRV.handle("POST", f"/approve/{fresh[1]['token']}", "10.0.0.9")
        check("bad-token flood from one address is rate limited", code == 429)
        # webhook + ntfy publishing with fakes
        sent = []
        class Resp:
            def read(self): return b""
        fake = lambda req, timeout=0: (sent.append((req.full_url, json.loads(req.data))), Resp())[1]
        rec = AP.listing(("approved",))[-1]
        check("webhook not configured -> nothing sent", AP.post_webhook(rec, opener=fake) is None and not sent)
        check("webhook payload has exact players, no credentials, an instruction to re-check",
              AP.post_webhook(rec, url="https://example.invalid/hook", opener=fake) is True and sent[-1][1]["event"] == "fantasy_hockey_pickup_approved"
              and sent[-1][1]["add"]["id"] == rec["add"]["id"] and "re-check" in sent[-1][1]["instruction"].lower()
              and not any(k in json.dumps(sent[-1][1]).lower() for k in ("cookie", "espn_s2", "swid", "token")))
        (t / "tok").write_text("tk"); AP.NTFY_TOKEN_FILE = t / "tok"
        pend = AP.register("news", SUG[:1], now)
        n = AP.publish_actions(pend, opener=fake, base="http://lan.test:8138", now=now)
        body = sent[-1][1]
        check("ntfy item: one http POST action to the LAN listener with the token, silent",
              n == 1 and body["actions"][0]["action"] == "http" and body["actions"][0]["method"] == "POST"
              and body["actions"][0]["url"] == f"http://lan.test:8138/approve/{pend[0]['token']}" and body["priority"] <= 2 and len(body["actions"]) == 1)
        check("offer() is fail-soft", AP.offer("news", [{"bad": 1}], now) == [])
    bad, seen = tap_path_problems(Path(__file__).resolve().parent.parent)
    check(f"static: tap path ({', '.join(sorted(seen))}) has no add/drop, ESPN, cookie or exec code and imports nothing that does ({bad})", not bad)
    check("static: tap path never imports espn_common or the lineup scripts", not any(x.endswith(("espn_common.py", "set_lineups.py", "ir_moves.py")) for x in seen))
    with tempfile.TemporaryDirectory() as d2:
        (Path(d2) / "fh_companion").mkdir()
        for f in TAP_PATH: (Path(d2) / f).write_text("")
        (Path(d2) / TAP_PATH[0]).write_text("from . import espn_common\nfrom .espn_common import post_tx\npost_tx({})\n")
        (Path(d2) / "fh_companion/espn_common.py").write_text("U = 'https://lm-api-writes.fantasy.espn.com/x'\n")
        b2, s2 = tap_path_problems(d2)
        check("the static check itself catches a planted add/drop path", b2 and any(x.endswith("espn_common.py") for x in s2))
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
