"""Offline tests for espn_common.get() read retries (no network)."""
import sys
import requests
try:
    from fh_companion import espn_common as EC
except ImportError:
    import espn_common as EC


class R:
    def __init__(self, code, body=None):
        self.status_code = code; self._b = body or {}
    def json(self): return self._b
    def raise_for_status(self):
        if self.status_code >= 400: raise requests.HTTPError(str(self.status_code))


class S:
    def __init__(self, seq): self.seq = list(seq); self.calls = 0
    def get(self, *a, **k):
        self.calls += 1; x = self.seq.pop(0)
        if isinstance(x, Exception): raise x
        return x


def test_retries_connection_errors_then_succeeds():
    s = S([requests.ConnectionError("no route"), requests.Timeout("slow"), R(200, {"ok": 1})])
    waits = []
    assert EC.get(s, "u", sleep=waits.append) == {"ok": 1}
    assert s.calls == 3 and waits == list(EC.GET_RETRIES[:2])


def test_retries_5xx_and_gives_up():
    s = S([R(503)] * 4)
    try:
        EC.get(s, "u", sleep=lambda x: None)
    except requests.HTTPError:
        assert s.calls == 4
        return
    raise AssertionError("expected HTTPError")


def test_auth_failure_not_retried():
    s = S([R(401), R(200)])
    try:
        EC.get(s, "u", sleep=lambda x: None)
    except SystemExit:
        assert s.calls == 1
        return
    raise AssertionError("expected CookiesExpired")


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
