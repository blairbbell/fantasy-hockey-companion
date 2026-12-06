"""Package entry: python -m fh_companion <command> [args...]

Lists built-in commands, prints --version, and dispatches to the matching module.
Existing invocations such as `python -m fh_companion.set_lineups` are unchanged.
"""
from __future__ import annotations

import runpy
import sys

from . import __version__

COMMANDS = {
    "pull_espn": "Read-only pull of league, roster, free agents and the NHL schedule",
    "analyze": "Score roster and free agents; write analysis.json, roster.csv, fa.csv",
    "set_lineups": "Plan or apply rest-of-season lineup moves (lineup slots only)",
    "daily": "Cross-platform daily runner: pull -> analyze -> set_lineups -> verify",
    "goalie_check": "Schedule or run a starting-goalie check (lineup slots only)",
    "report": "Write the read-only HTML status report",
    "draft_helper": "Offline draft-day board (no ESPN login)",
    "heal": "Self-healing wrapper: daily run with retries/backoff, notify only on final failure",
    "ir_watch": "Read-only IR alert: open IR slot or a healthy player stuck in IR",
    "ir_moves": "Move players BN<->IR (opt-in via auto_ir; never adds or drops)",
    "pickup_digest": "Read-only weekly add/drop suggestions with expected gain (never transacts)",
    "weekly_audit": "Weekly self-audit of last week's lineups plus candidate model weights",
    "context_backtest": "Backtest opponent/back-to-back/line multipliers against the live model",
    "backtest": "Replay saved pulls with alternative lineup-model settings",
    "pickup_planner": "Read-only schedule-aware weekly add/drop plan with expected gain vs no moves",
    "news_alerts": "Read-only breaking-news pickup alerts (PP1 / top-6 promotions; never transacts)",
    "valuation_backtest": "Backtest the rate-stat value model (rate_model) against the live model",
    "matchup_backtest": "Backtest the head-to-head variance strategy (matchup_strategy)",
    "dashboard": "Write the read-only LAN dashboard page from local logs",
    "approvals": "List / close phone approvals of pickup suggestions (records only; never transacts)",
    "approval_server": "LAN-only tap listener that records one-tap approvals (never transacts)",
}

USAGE = """Usage: python -m fh_companion [--version] [--help] <command> [args...]

Commands:
{cmds}

Each command is the same as `python -m fh_companion.<command> [args...]`.
For command-specific help, run: python -m fh_companion <command> --help
"""


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        cmds = "\n".join(f"  {name:<16} {desc}" for name, desc in COMMANDS.items())
        print(USAGE.format(cmds=cmds).rstrip())
        return 0
    if argv[0] in ("-V", "--version", "version"):
        print(f"fantasy-hockey-companion {__version__}")
        return 0
    cmd = argv[0]
    if cmd not in COMMANDS:
        print(f"Unknown command: {cmd!r}. Try python -m fh_companion --help", file=sys.stderr)
        return 2
    sys.argv = [f"fh_companion.{cmd}", *argv[1:]]
    runpy.run_module(f"fh_companion.{cmd}", run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
