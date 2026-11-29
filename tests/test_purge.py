"""Purge-old-data tests: fake files only, no network, no cookies.
Run: python3 -m tests.test_purge
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "purge_old_data.sh"


def _touch(path: Path, days_ago: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    age = time.time() - days_ago * 86400
    os.utime(path, (age, age))
    return path


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        check=False, text=True, capture_output=True,
    )


def test_help_and_unknown_arg():
    r = _run("--help")
    assert r.returncode == 0 and "never index.html" in r.stdout
    r = _run("--nope")
    assert r.returncode != 0


def test_dry_run_and_live_purge():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        report = root / "report"
        # keep: index.html (even if old), recent dated report, latest pull, recent pull
        index = _touch(report / "index.html", 40)
        recent_html = _touch(report / "report-20300120.html", 2)
        old_html = _touch(report / "report-20291201.html", 20)
        latest = _touch(root / "pull_latest_raw.json", 40)
        recent_pull = _touch(root / "pull_20300120_0900_raw.json", 3)
        old_pull = _touch(root / "pull_20291201_0900_raw.json", 20)
        other = _touch(root / "notes.txt", 40)

        dry = _run("--dry-run", "--root", str(root), "--report-days", "10", "--pull-days", "14")
        assert dry.returncode == 0, dry.stderr + dry.stdout
        assert "would delete" in dry.stdout and str(old_html) in dry.stdout and str(old_pull) in dry.stdout
        assert index.exists() and old_html.exists() and old_pull.exists() and latest.exists()

        live = _run("--root", str(root), "--report-days", "10", "--pull-days", "14")
        assert live.returncode == 0, live.stderr + live.stdout
        assert "deleted" in live.stdout
        assert index.exists() and recent_html.exists() and latest.exists() and recent_pull.exists()
        assert other.exists()
        assert not old_html.exists() and not old_pull.exists()


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("PASS ", name)
            except Exception as e:  # noqa: BLE001
                fails += 1; print("FAIL ", name, type(e).__name__, e)
    print("PURGE TESTS:", "ALL PASS" if not fails else f"{fails} FAILED")
    return not fails


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
