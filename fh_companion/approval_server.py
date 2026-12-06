"""approval_server - LAN-only tap listener. RECORDS APPROVALS ONLY.

POST /approve/<token>  (from the ntfy "Approve" button)  -> approvals.approve(token): marks that one numbered
suggestion approved, then tells the phone / webhook. It has no ESPN code, no cookies, and cannot add, drop or claim.
GET returns a note (a link preview must never approve anything). Bad tokens are rate limited per address.
Bind to your LAN address only (default 127.0.0.1); never port-forward. Run it as a service, e.g.
  python -m fh_companion.approval_server --bind <LAN-IP> --port 8138
"""
from __future__ import annotations

import argparse, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import approvals as AP

FAIL_LIMIT, FAIL_WINDOW = 8, 300
_fails: dict[str, list[float]] = {}
_lock = threading.Lock()


def limited(ip, now=None):
    now = now or time.time()
    with _lock:
        _fails[ip] = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        return len(_fails[ip]) >= FAIL_LIMIT


def note_fail(ip, now=None):
    with _lock: _fails.setdefault(ip, []).append(now or time.time())


def handle(method, path, ip, now=None):
    """Pure-ish request logic: (status, text). Used by the handler and the tests."""
    parts = path.split("?")[0].strip("/").split("/")
    if len(parts) != 2 or parts[0] != "approve": return 404, "not found"
    if method != "POST": return 405, "Use the Approve button in the notification (POST). Nothing was approved."
    if limited(ip, now): return 429, "too many bad attempts; try again later"
    ok, msg, rec = AP.approve(parts[1], now=None, remote=ip)
    if not ok:
        if rec is None: note_fail(ip, now)
        return (409 if rec else 404), msg
    try: AP.confirm(rec)
    except Exception: pass                                   # the approval is already recorded
    return 200, msg


class H(BaseHTTPRequestHandler):
    def _go(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(min(n, 4096))
        code, text = handle(method, self.path, self.client_address[0])
        b = text.encode()
        self.send_response(code); self.send_header("Content-Type", "text/plain; charset=utf-8"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_POST(self): self._go("POST")
    def do_GET(self): self._go("GET")
    def log_message(self, *a): pass                           # request paths hold tokens; never log them


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--bind", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8138)
    a = ap.parse_args(argv)
    ThreadingHTTPServer((a.bind, a.port), H).serve_forever()


if __name__ == "__main__":
    main()
