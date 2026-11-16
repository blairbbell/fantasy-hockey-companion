"""Run every offline test module (no network, no cookies).
Usage: python3 -m tests.run_all
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

# Placeholder ids only; tests never contact ESPN or read cookies.
os.environ.setdefault("FH_LEAGUE_ID", "1")
os.environ.setdefault("FH_TEAM_ID", "1")

TEST_DIR = Path(__file__).resolve().parent


def modules():
    names = sorted(p.stem for p in TEST_DIR.glob("test_*.py"))
    return names


def main() -> int:
    failed = []
    for name in modules():
        print(f"===== {name} =====")
        mod = importlib.import_module(f"tests.{name}")
        if not hasattr(mod, "main"):
            print(f"FAIL  {name}: no main()", file=sys.stderr)
            failed.append(name)
            continue
        try:
            result = mod.main()
        except SystemExit as e:
            result = e.code
        # main() may return True / 0 on success, or raise SystemExit(0).
        # Do not use `result in (0, True)` — False == 0 in Python.
        if result is True or result is None:
            ok = True
        elif result is False:
            ok = False
        else:
            ok = result == 0
        if not ok:
            failed.append(name)
        print()
    if failed:
        print("ALL TESTS: FAILED ->", ", ".join(failed))
        return 1
    print("ALL TESTS: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
