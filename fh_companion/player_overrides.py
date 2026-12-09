"""player_overrides.py - the ONE place for per-player lineup overrides (2026-12-09).

Overrides live in player_overrides.json (repo root, next to config.json):
  {"overrides": [
     {"player": "<full name>", "action": "force_start" | "force_bench",
      "until": "YYYY-MM-DD",          # last day (inclusive) the override applies
      "until_healthy": true,          # OR: applies only while the player is not healthy (injured / OUT / IR / SUSP / DTD)
      "note": "..."}
  ]}
Every override must carry "until" or "until_healthy": true. An override without either is IGNORED and a warning is
logged. An override whose "until" date has passed is ignored. force_start wins if a player has both.
Legacy config lists never_start / force_start (plain names, no expiry) are treated as overrides without an
expiry, so they are ignored with a warning; move them into player_overrides.json with an expiry to keep them.
No player name is hard-coded in lineup logic; names only appear in the config file.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .config import CFG, ROOT

PATH = ROOT / "player_overrides.json"   # optional; {"overrides": [...]}
ACTIONS = ("force_start", "force_bench")
NOT_HEALTHY = {"OUT", "INJURY_RESERVE", "SUSPENSION", "DAY_TO_DAY", "DTD", "QUESTIONABLE", "DOUBTFUL", "GAME_TIME_DECISION"}


def _warn(warnings, msg, log=None):
    warnings.append(msg)
    if log:
        try: log("WARNING player_overrides: " + msg)
        except Exception: pass


def parse(data, log=None):
    """Pure. Returns (valid_overrides, warnings)."""
    warnings = []
    items = data.get("overrides") if isinstance(data, dict) else data
    if items is None: items = []
    if not isinstance(items, list):
        _warn(warnings, "overrides is not a list; all overrides ignored", log); return [], warnings
    out = []
    for i, o in enumerate(items):
        if not isinstance(o, dict):
            _warn(warnings, f"override #{i + 1} is not an object; ignored", log); continue
        name, action = o.get("player"), o.get("action")
        if not name or action not in ACTIONS:
            _warn(warnings, f"override #{i + 1} ({name!r}) needs a player and action force_start/force_bench; ignored", log); continue
        until = o.get("until")
        uh = o.get("until_healthy") is True
        if until:
            try: until = date.fromisoformat(str(until)).isoformat()
            except ValueError:
                _warn(warnings, f"override for {name}: bad until date {until!r}; ignored", log); continue
        if not until and not uh:
            _warn(warnings, f"override for {name} ({action}) has no expiry (until date or until_healthy: true); ignored", log); continue
        out.append({"player": name, "action": action, "until": until or None, "until_healthy": uh, "note": o.get("note", "")})
    return out, warnings


def load(path=None, log=None, legacy=True):
    p = Path(path) if path else PATH
    items = []
    warnings = []
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            items = data.get("overrides") if isinstance(data, dict) else data
            if not isinstance(items, list):
                warnings.append("overrides is not a list; file overrides ignored"); items = []
        except Exception as e:  # noqa: BLE001
            warnings.append(f"cannot read {p.name}: {type(e).__name__}: {e}; file overrides ignored")
    if legacy:
        for key, action in (("never_start", "force_bench"), ("force_start", "force_start")):
            for n in CFG.get(key) or []:
                items = list(items) + [{"player": n, "action": action}]
    out, w2 = parse({"overrides": items}, log=None)
    warnings.extend(w2)
    if log:
        for w in warnings: log("WARNING player_overrides: " + w)
    return out, warnings


def healthy(p) -> bool:
    inj = (p.get("inj") or "ACTIVE").upper()
    return inj not in NOT_HEALTHY and not p.get("injured")


def status(o, on: date, p=None):
    """'active' | 'expired' | 'inactive_healthy'."""
    if o.get("until") and on > date.fromisoformat(o["until"]): return "expired"
    if o.get("until_healthy") and p is not None and healthy(p): return "inactive_healthy"
    return "active"


def action_for(name, overrides, on: date, p=None):
    """Active override action for a player on a day: 'force_start' | 'force_bench' | None (force_start wins)."""
    acts = {o["action"] for o in overrides if o["player"] == name and status(o, on, p) == "active"}
    if "force_start" in acts: return "force_start"
    if "force_bench" in acts: return "force_bench"
    return None


def describe(o, on: date, p=None):
    exp = []
    if o.get("until"): exp.append(f"until {o['until']}")
    if o.get("until_healthy"): exp.append("until healthy")
    return {"player": o["player"], "action": o["action"], "expiry": ", ".join(exp), "status": status(o, on, p), "note": o.get("note", "")}


def summary_rows(overrides, on: date, players=None):
    byname = {p["name"]: p for p in (players or [])}
    return [describe(o, on, byname.get(o["player"])) for o in overrides]
