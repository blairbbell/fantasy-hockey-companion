"""Safety: scheduled scripts carry no add/drop/claim code, and the lineup-only guard is unchanged.
Python files are checked on code only (AST: calls, imports, string constants other than docstrings);
shell scripts with comment lines removed."""
import ast, re, sys
from pathlib import Path
K = Path(__file__).resolve().parent.parent
WRITE_URL = re.compile(r"lm-api-writes|/transactions/")


def write_calls(path):
    """List of write-capable constructs found in code (empty = none)."""
    path = Path(path); src = path.read_text()
    if path.suffix != ".py":
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        return re.findall(r"post_tx|lm-api-writes|/transactions/|curl[^\n]*-X\s*POST", code)
    tree = ast.parse(src); hits = []
    docs = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body \
                and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant):
            docs.add(id(n.body[0].value))
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in ("post_tx", "post", "put", "delete", "patch"): hits.append(f"call {name}()")
        elif isinstance(n, ast.ImportFrom) and n.module and n.module.endswith("espn_common"):
            bad = [a.name for a in n.names if a.name in ("post_tx", "WRITES", "*")]
            if bad: hits.append(f"import {bad}")
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and WRITE_URL.search(n.value):
            hits.append("write URL")
    return hits


def main():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS  " if cond else "FAIL  ") + name)
        if not cond: fails += 1
    NO_WRITE = [f"fh_companion/{m}.py" for m in ("heal", "pickup_digest", "ir_watch", "weekly_audit", "context_model", "line_combos",
                "nhl_stats", "context_backtest", "backtest", "analyze", "pull_espn", "report", "daily",
                "pickup_planner", "news_alerts", "dashboard", "approvals", "approval_server", "matchup_strategy", "rate_model", "valuation_backtest",
                "matchup_backtest")] + \
               ["scripts/daily_lineups.sh", "scripts/schedule_goalie_checks.sh", "scripts/report_after_daily.sh"]
    for f in NO_WRITE:
        h = write_calls(K / f)
        check(f"{f}: no ESPN write path {h or ''}", not h)
    # report.py is exempt here only: it counts ADD/DROP items in the league's read-only transaction history
    for f in [f for f in NO_WRITE if not f.endswith("report.py")] + \
             ["fh_companion/set_lineups.py", "fh_companion/goalie_check.py", "fh_companion/skater_check.py"]:
        s = (K / f).read_text()
        check(f"{f}: no ADD/DROP/FREEAGENT/WAIVER payload", not re.search(r"""["'](ADD|DROP)["']|["']type["']\s*:\s*["'](FREEAGENT|WAIVER|TRADE)""", s))
    g = (K / "fh_companion" / "espn_common.py").read_text()
    check("guard: active/bench slot set unchanged", "ACTIVE_OR_BENCH = {0, 1, 2, 3, 4, 5, 6, 7}" in g)
    check("guard: IR needs allow_ir=True (default False)", "def post_tx(s, payload, roster_slots=None, allow_ir=False)" in g and "def guard_lineup_payload(payload, roster_slots, team_id=None, allow_ir=False)" in g)
    for f in ("set_lineups", "goalie_check", "skater_check"):
        check(f"{f}: never opts into IR moves", "allow_ir" not in (K / "fh_companion" / f"{f}.py").read_text())
    check("ir_moves: LINEUP items only, no ADD/DROP", not re.search(r"""["'](ADD|DROP)["']|FREEAGENT|WAIVER|TRADE""", (K / "fh_companion" / "ir_moves.py").read_text())
          and write_calls(K / "fh_companion" / "ir_moves.py") == ["call post_tx()"])
    opt = sorted(f.name for f in (K / "fh_companion").glob("*.py") if "allow_ir" in f.read_text())
    check(f"only espn_common and ir_moves mention allow_ir {opt}", opt == ["espn_common.py", "ir_moves.py"])
    check("guard: only ROSTER/FUTURE_ROSTER", 'ALLOWED_TX_TYPES = {"ROSTER", "FUTURE_ROSTER"}' in g)
    check("self-test: detector sees a post_tx call", write_calls(K / "fh_companion" / "set_lineups.py") != [])
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
