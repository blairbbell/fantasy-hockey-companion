"""dashboard - LAN-only status page. Read-only: reads local files under data_dir only.

Writes data_dir/dashboard/index.html. Serve it on your LAN only, e.g.
  python3 -m http.server 8137 --bind <your-LAN-IP> --directory data/dashboard
(bind to the LAN address, not 0.0.0.0, and never port-forward it). Sections: points lost by week, accuracy trend, today's lineup
decisions and why, pending pickup plan, IR state, recent automated actions and alerts, model flags.
  python -m fh_companion.dashboard [--out data/dashboard/index.html]
"""
from __future__ import annotations

import argparse, html, json, re
from datetime import datetime
from pathlib import Path

import os
from .config import CFG
KIT = Path(CFG["data_dir"])
E = html.escape


def paths(kit):
    """Where each input lives (data_dir layout). FH_NOTIFY_LOG: optional log of sent alerts to show."""
    acc = kit
    return {"status": Path(CFG["status_file"]) if (CFG.get("status_file") and kit == KIT) else kit / "logs" / "LAST_STATUS", "weekly": kit / "logs" / "weekly_audit.log", "hist": kit / "audit_history.jsonl",
            "lineup_log": kit / "set_lineups.log", "plan": kit / "logs" / "pickup_plan_latest.json", "ir": kit / "logs" / "ir_moves.log",
            "notify": Path(os.environ["FH_NOTIFY_LOG"]) if os.environ.get("FH_NOTIFY_LOG") else None, "news": kit / "logs" / "news_alerts.log", "model": None,
            "context_bt": acc / "context_backtest_latest.json", "valuation_bt": acc / "valuation_backtest_latest.json",
            "matchup_bt": acc / "matchup_backtest_latest.json", "approvals": kit / "logs" / "approvals.json"}


def model_flags(kit):
    return dict(CFG.get("lineup_model") or {})


def _read(p, n=None):
    try:
        t = Path(p).read_text(encoding="utf-8", errors="replace").splitlines()
        return t[-n:] if n else t
    except OSError:
        return []


def _json(p):
    try: return json.loads(Path(p).read_text())
    except Exception: return None


def weeks_lost(kit=KIT):
    """{week: (started, best, lost, right, total)} from weekly_audit.log (last line per week wins)."""
    out = {}
    rx = re.compile(r"week (\S+)\.\.(\S+): started ([\d.]+) of best ([\d.]+) -> lost ([\d.]+); calls right (\d+)/(\d+)")
    P = paths(kit)
    for line in _read(P["weekly"]):
        m = rx.search(line)
        if m: out[m.group(1)] = (float(m.group(3)), float(m.group(4)), float(m.group(5)), int(m.group(6)), int(m.group(7)))
    for line in _read(P["hist"]):
        try: r = json.loads(line)
        except ValueError: continue
        w = (r.get("week") or [None])[0] if isinstance(r.get("week"), list) else r.get("week")
        if w and r.get("started") is not None and w not in out:
            out[w] = (r["started"], r.get("best", 0), r.get("lost", 0), r.get("right", 0), r.get("calls", 0))
    return dict(sorted(out.items()))


def lineup_today(kit=KIT):
    lines = _read(paths(kit)["lineup_log"])
    head = next((l for l in lines if "mode=" in l and "latest=" in l), "")
    players = [l.strip() for l in lines if re.match(r"\s+(C|LW|RW|D|G|UTIL|BN|IR)\s", l)]
    days = [l for l in lines if l.startswith("[")][:3]
    return head, players, days


def table(rows, head):
    h = "".join(f"<th>{E(str(x))}</th>" for x in head)
    b = "".join("<tr>" + "".join(f"<td>{E(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{b}</table>" if rows else "<p class=muted>No data yet.</p>"


def overrides_section(kit, today=None):
    """Active / expired per-player lineup overrides with their expiry (player_overrides.json)."""
    try:
        from . import player_overrides as PO
        ovr, warns = PO.load()
        rows = [(r["player"], r["action"].replace("_", " "), r["expiry"], r["status"].replace("_", " "))
                for r in PO.summary_rows(ovr, today or datetime.now().date())]
    except Exception as e:  # noqa: BLE001
        return f"<h2>Player lineup overrides</h2><p class=muted>Unavailable ({E(type(e).__name__)}).</p>"
    h = "<h2>Player lineup overrides</h2>"
    h += table(rows, ["Player", "Override", "Expiry", "Status"]) if rows else "<p class=muted>None. Every healthy player is lined up by value.</p>"
    if warns:
        h += "<pre>" + E("\n".join("WARNING: " + w for w in warns)) + "</pre>"
    return h


def approvals_section(kit):
    """Pending / approved-awaiting-run / recent approvals. Never shows tokens."""
    items = (_json(paths(kit)["approvals"]) or {}).get("items", {})
    rows = []
    order = {"approved": 0, "pending": 1, "done": 2, "expired": 3, "superseded": 4}
    for r in sorted(items.values(), key=lambda r: (order.get(r["status"], 9), r["created"]), reverse=False)[:14]:
        when = r.get("approved_at") or r["created"]
        rows.append((r["status"].upper(), f"#{r['n']} {r['source']}", f"{r['add']['name']} ({r['add'].get('team') or ''})", r["drop"]["name"],
                     when.replace("T", " ")[:16], r["expires"].replace("T", " ")[:16] if r["status"] == "pending" else (r.get("note") or "")))
    note = "<p class=muted>A phone tap only records approval here. Nothing is added or dropped until the move is run as a separate one-off.</p>"
    return "<h2>Pickup approvals</h2>" + note + (table(rows, ["Status", "Suggestion", "Add", "Drop", "Created / approved", "Expires / note"]) if rows else "<p class=muted>None yet.</p>")


def build(kit=KIT, now=None):
    now = now or datetime.now()
    P = paths(kit)
    s = []
    st = (_read(P["status"]) or [""])[-1]
    s.append(f"<h2>Last daily run</h2><pre>{E(st) or 'none'}</pre>")
    wl = weeks_lost(kit)
    s.append("<h2>Points lost by week (bench that should have started)</h2>" + table(
        [(w, f"{a:.1f}", f"{b:.1f}", f"{c:.1f}", f"{r}/{n}" + (f" ({100 * r / n:.0f}%)" if n else "")) for w, (a, b, c, r, n) in wl.items()],
        ["Week of", "Started pts", "Best possible", "Lost", "Start/sit calls right"]))
    acc = []
    cb, vb, mb = (_json(P[k]) for k in ("context_bt", "valuation_bt", "matchup_bt"))
    if vb:
        live = (vb.get("live") or {}).get("live") or {}
        acc.append(("Value model (live) replay", vb.get("run"), f"league bench lost {live.get('league_bench_lost')}, r={live.get('r_played')}"))
        a = vb.get("tier_a") or {}
        acc.append(("Rate model test", vb.get("run"), f"MSE {a.get('mse_base')} -> {a.get('mse_rate')}; rate_blend chosen {vb.get('chosen_rate_blend')}"))
    if cb:
        dec = cb.get("decision") or {}
        txt = ", ".join(f"{k}: {'on' if (v or {}).get('passes') else 'off'}" for k, v in dec.items() if isinstance(v, dict)) if isinstance(dec, dict) else str(dec)
        acc.append(("Context features (opponent, line role)", cb.get("run") or "", txt[:200]))
    if mb: acc.append(("Matchup strategy", mb.get("run"), f"matchup_lambda chosen {mb.get('chosen')}"))
    s.append("<h2>Accuracy trend</h2>" + table(acc, ["Test", "Run", "Result"]))
    head, players, days = lineup_today(kit)
    why = []
    for p in players:
        m = re.match(r"(\S+)\s+(.+?)\s{2,}(\S+) inj=(\S+) value=([\d.]+)(.*)", p)
        if m:
            reason = m.group(6).strip().replace("NO-START", "never/unable to start")
            why.append((m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), reason))
    s.append(f"<h2>Lineup decisions</h2><p class=muted>{E(head)}</p>" + table(why, ["Slot", "Player", "Team", "Status", "Value/game", "Why"])
             + "<pre>" + E("\n".join(days)) + "</pre>")
    plan = _json(P["plan"])
    if plan and plan.get("moves"):
        s.append(f"<h2>Pending pickup suggestions</h2><p>{E(str(plan.get('date', '')))} - expected +{round(plan['plan_pts'] - plan['base_pts'], 1)} pts vs no moves, "
                 f"{plan.get('adds_left')} adds left. Suggestions only.</p>" + table(
                     [(m["n"], m["day"], f"{m['add']} ({m['add_team']})", m["drop"], m["gain"], m["ros_gain"]) for m in plan["moves"]],
                     ["#", "Day", "Add", "Drop", "Pts this week", "Rest of season"]))
    else:
        s.append("<h2>Pending pickup suggestions</h2><p class=muted>None right now.</p>")
    ir = [l for l in _read(P["ir"], 6)]
    na = re.search(r"not-active: (.*)$", st)
    s.append("<h2>IR state</h2>" + (f"<p>Not active: {E(na.group(1))}</p>" if na else "") + "<pre>" + E("\n".join(ir)) + "</pre>")
    s.append(approvals_section(kit))
    s.append(overrides_section(kit, now.date()))
    notes = [l for l in _read(P["notify"], 400) if "antasy hockey" in l][-12:] if P.get("notify") else []
    news = _read(P["news"], 5)
    s.append("<h2>Recent alerts and automated actions</h2><pre>" + E("\n".join(notes + ["", "news polls:"] + news)) + "</pre>")
    cfg = model_flags(kit)
    flags = {k: cfg.get(k) for k in ("rate_blend", "matchup_lambda", "opp_adjust", "line_signal", "b2b_same_goalie") if k in cfg}
    s.append(f"<h2>Model flags</h2><pre>{E(json.dumps(flags))}</pre>")
    css = ("body{font-family:system-ui,sans-serif;max-width:1000px;margin:1em auto;padding:0 1em;color:#222}"
           "table{border-collapse:collapse;width:100%;font-size:14px}td,th{border:1px solid #ddd;padding:3px 6px;text-align:left}"
           "th{background:#f3f3f3}pre{background:#f7f7f7;padding:6px;white-space:pre-wrap;font-size:13px}.muted{color:#777}")
    return (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>Fantasy hockey dashboard</title><style>{css}</style></head><body><h1>Fantasy hockey dashboard</h1>"
            f"<p class=muted>Updated {now:%a %b} {now.day} {now:%H:%M}. Read-only; LAN only.</p>{''.join(s)}</body></html>")


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default=str(KIT / "dashboard" / "index.html"))
    a = ap.parse_args(argv)
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp"); tmp.write_text(build(), encoding="utf-8"); tmp.replace(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
