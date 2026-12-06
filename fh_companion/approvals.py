"""approvals - record phone approvals of pickup suggestions. RECORDS ONLY; never transacts.

A tap on "Approve" ONLY marks one numbered suggestion as approved in data/logs/approvals.json (and appends to
data/logs/approvals_log.jsonl). Each suggestion carries its exact add/drop players, an expiry and a random single-use
token. Nothing here (or in approval_server.py, the tap listener) talks to ESPN, holds cookies, or can add, drop or
claim anyone: a person later runs a separate hardcoded one-off script that re-checks the roster first.

States: pending -> approved -> done (set by hand after the one-off ran: `approvals.py done <id> "note"`),
        pending -> expired | superseded (a newer plan replaced it).
  python -m fh_companion.approvals list            approved-but-not-done items (no tokens printed)
  python -m fh_companion.approvals done <id> [note]
  python -m fh_companion.approvals expire          mark overdue pending items expired
  python -m fh_companion.approvals test            send a dummy 'TEST' Approve button to the phone (no real player)
Optional hand-off to a webhook: put its URL in the file named by FH_APPROVAL_WEBHOOK_FILE (mode 600).
Payload: see webhook_payload(). Without that file nothing is sent. Off unless FH_APPROVAL_NTFY_URL is set (the Approve buttons are ntfy actions).
"""
from __future__ import annotations

import fcntl, json, os, secrets, shlex, sys, urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .config import CFG
DATA = Path(CFG["data_dir"])
STATE = DATA / "logs" / "approvals.json"
EVENTS = DATA / "logs" / "approvals_log.jsonl"
NOTIFY = os.environ.get("FH_NOTIFY_CMD", "")
BASE_URL = os.environ.get("FH_APPROVAL_URL", "http://127.0.0.1:8138")           # LAN address of approval_server
NTFY_URL = os.environ.get("FH_APPROVAL_NTFY_URL", "")                             # e.g. http://ntfy.lan:2586 (empty = buttons off)
NTFY_TOPIC = os.environ.get("FH_APPROVAL_NTFY_TOPIC", "fantasy-hockey")
NTFY_TOKEN_FILE = Path(os.environ.get("FH_APPROVAL_NTFY_TOKEN_FILE", str(DATA / "none")))
WEBHOOK_FILE = Path(os.environ.get("FH_APPROVAL_WEBHOOK_FILE", str(DATA / "none")))
TTL_HOURS = {"digest": 48, "midweek": 36, "news": 24}
KEEP_DAYS = 14


def _now(now=None):
    return now or datetime.now()


@contextmanager
def _locked():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE.parent / ".approvals.lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def _load():
    try: return json.loads(STATE.read_text())
    except Exception: return {"items": {}}


def _save(d):
    tmp = STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(d, indent=1)); os.chmod(tmp, 0o600); tmp.replace(STATE)


def _event(kind, rec, now, **extra):
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    line = {"t": now.isoformat(timespec="seconds"), "event": kind, "id": rec["id"], "source": rec["source"], "n": rec["n"],
            "add": rec["add"]["name"], "drop": rec["drop"]["name"], **extra}
    with EVENTS.open("a", encoding="utf-8") as f: f.write(json.dumps(line) + "\n")


def _public(rec):
    """A record without its token (safe to show on the dashboard / print)."""
    return {k: v for k, v in rec.items() if k != "token"}


def register(source, suggestions, now=None, ttl_hours=None):
    """Create pending approvals for numbered suggestions. Older pending ones from the same source are superseded.
    Each suggestion needs: n, add, add_id, drop, drop_id (add_team, gain, ros_gain optional). Returns records WITH tokens."""
    now = _now(now); ttl = ttl_hours or TTL_HOURS.get(source, 24)
    out = []
    with _locked():
        d = _load(); items = d.setdefault("items", {})
        for it in items.values():
            if it["source"] == source and it["status"] == "pending":
                it["status"] = "superseded"; _event("superseded", it, now)
        for s in suggestions:
            token = secrets.token_urlsafe(18)
            aid = f"{now:%m%d}-{source[:1].upper()}{s['n']}-{secrets.token_hex(2)}"
            rec = {"id": aid, "token": token, "source": source, "n": s["n"], "status": "pending",
                   "created": now.isoformat(timespec="seconds"), "expires": (now + timedelta(hours=ttl)).isoformat(timespec="seconds"),
                   "add": {"id": s["add_id"], "name": s["add"], "team": s.get("add_team")},
                   "drop": {"id": s["drop_id"], "name": s["drop"]},
                   "gain": s.get("gain"), "ros_gain": s.get("ros_gain")}
            items[aid] = rec; out.append(dict(rec)); _event("created", rec, now, expires=rec["expires"])
        cutoff = now - timedelta(days=KEEP_DAYS)
        d["items"] = {k: v for k, v in items.items() if datetime.fromisoformat(v["created"]) > cutoff}
        _save(d)
    return out


def approve(token, now=None, remote=""):
    """Record one approval. Returns (ok, message, public_record_or_None). Single use, exact players, expiring."""
    now = _now(now)
    if not token or len(token) > 80: return False, "unknown or used approval", None
    with _locked():
        d = _load()
        rec = next((r for r in d.get("items", {}).values() if secrets.compare_digest(r["token"], token)), None)
        if rec is None: return False, "unknown or used approval", None
        if rec["status"] != "pending":
            _event("rejected", rec, now, why=rec["status"], remote=remote)
            return False, f"already {rec['status']}", _public(rec)
        if now >= datetime.fromisoformat(rec["expires"]):
            rec["status"] = "expired"; _save(d); _event("expired", rec, now)
            return False, "expired; ask for a fresh suggestion", _public(rec)
        rec["status"] = "approved"; rec["approved_at"] = now.isoformat(timespec="seconds"); rec["approved_from"] = remote
        _save(d); _event("approved", rec, now, remote=remote)
        return True, f"approved #{rec['n']}: add {rec['add']['name']} / drop {rec['drop']['name']}", _public(rec)


def expire_overdue(now=None):
    now = _now(now); n = 0
    with _locked():
        d = _load()
        for r in d.get("items", {}).values():
            if r["status"] == "pending" and now >= datetime.fromisoformat(r["expires"]):
                r["status"] = "expired"; n += 1; _event("expired", r, now)
        if n: _save(d)
    return n


def mark_done(aid, note="", now=None):
    now = _now(now)
    with _locked():
        d = _load(); r = d.get("items", {}).get(aid)
        if not r or r["status"] != "approved": return False
        r["status"] = "done"; r["done_at"] = now.isoformat(timespec="seconds"); r["note"] = note
        _save(d); _event("done", r, now, note=note)
    return True


def listing(statuses=("approved",), path=None):
    try: items = json.loads(Path(path or STATE).read_text()).get("items", {})
    except Exception: items = {}
    return sorted((_public(r) for r in items.values() if r["status"] in statuses), key=lambda r: r["created"])


def approved_message(rec):
    return (f"Approved #{rec['n']} ({rec['id']}): add {rec['add']['name']} / drop {rec['drop']['name']}. Nothing has been "
            "added or dropped yet; the move is re-checked and run separately as a one-off.")


def webhook_payload(rec):
    """JSON a webhook receives. No credentials; the add/drop is NOT performed."""
    return {"event": "fantasy_hockey_pickup_approved", "id": rec["id"], "number": rec["n"], "source": rec["source"],
            "add": rec["add"], "drop": rec["drop"], "weekly_gain": rec.get("gain"), "rest_of_season_gain": rec.get("ros_gain"),
            "approved_at": rec.get("approved_at"), "expires": rec["expires"],
            "instruction": "Re-check roster, ownership, injuries and adds left, then run a separate one-off for exactly this add/drop. Do not run anything else."}


def post_webhook(rec, url=None, opener=urllib.request.urlopen):
    """POST the payload if a webhook URL is configured. Never raises. Returns True/False/None (not configured)."""
    try:
        url = url or WEBHOOK_FILE.read_text().strip()
    except OSError:
        return None
    if not url.startswith(("http://", "https://")): return None
    try:
        req = urllib.request.Request(url, data=json.dumps(webhook_payload(rec)).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        opener(req, timeout=15).read(); return True
    except Exception:  # noqa: BLE001
        return False


def push(title, msg):
    import subprocess
    if NOTIFY:
        try: subprocess.run(shlex.split(NOTIFY) + [title, msg], timeout=60, check=False)
        except Exception: pass


def publish_actions(recs, opener=urllib.request.urlopen, base=None, now=None):
    """One silent ntfy item per suggestion with an Approve button (POSTs the token to the LAN listener)."""
    base = (base or BASE_URL).rstrip("/")
    if not NTFY_URL: return 0
    try: tok = NTFY_TOKEN_FILE.read_text().strip()
    except OSError: tok = ""
    sent = 0
    for r in recs:
        body = {"topic": NTFY_TOPIC, "priority": 1 if (_now(now).hour >= 22 or _now(now).hour < 8) else 2,
                "title": f"Approve pickup #{r['n']}?",
                "message": f"Add {r['add']['name']} / drop {r['drop']['name']}"
                           + (f" (+{r['ros_gain']} rest of season)" if r.get("ros_gain") is not None else "")
                           + f". Expires {datetime.fromisoformat(r['expires']):%a %-I:%M %p} ET. A tap only records approval.",
                "tags": ["white_check_mark"],
                "actions": [{"action": "http", "label": f"Approve #{r['n']}", "url": f"{base}/approve/{r['token']}", "method": "POST", "clear": True}]}
        try:
            req = urllib.request.Request(NTFY_URL, data=json.dumps(body).encode(), method="POST",
                                         headers=dict({"Content-Type": "application/json"}, **({"Authorization": "Bearer " + tok} if tok else {})))
            opener(req, timeout=8).read(); sent += 1
        except Exception:  # noqa: BLE001
            pass
    return sent


def offer(source, suggestions, now=None, publish=True):
    """Register approvals for the suggestions and put an Approve button on the phone. Fail-soft: returns [] on error."""
    if not NTFY_URL: return []                      # opt-in: no buttons configured, no approvals offered
    try:
        recs = register(source, suggestions, now)
        if publish: publish_actions(recs, now=now)
        return recs
    except Exception as e:  # noqa: BLE001
        print(f"approvals unavailable ({type(e).__name__}: {e})")
        return []


def confirm(rec):
    """After a tap: tell the phone, and hand to the webhook if one is configured."""
    push("Fantasy hockey: pickup approved", approved_message(rec))
    return post_webhook(rec)


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    cmd = a[0] if a else "list"
    if cmd == "list":
        for r in listing(("approved",)):
            print(f"{r['id']}  #{r['n']} ({r['source']}) add {r['add']['name']} ({r['add']['id']}) / drop {r['drop']['name']} ({r['drop']['id']})  "
                  f"approved {r.get('approved_at')}")
        return 0
    if cmd == "done" and len(a) >= 2:
        return 0 if mark_done(a[1], " ".join(a[2:])) else 1
    if cmd == "test":   # a clearly labelled dummy item to try the phone button; involves no real player
        recs = register("test", [{"n": 1, "add": "TEST Add (no real player)", "add_id": 0, "drop": "TEST Drop (no real player)", "drop_id": 0}], ttl_hours=1)
        print("sent buttons:", publish_actions(recs)); return 0
    if cmd == "expire":
        print(expire_overdue()); return 0
    print(__doc__); return 2


if __name__ == "__main__":
    raise SystemExit(main())
