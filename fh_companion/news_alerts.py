"""news_alerts - breaking-news pickup alerts. SUGGESTIONS ONLY; never adds, drops or claims.

Meant to run a few times a day (e.g. cron 11:30 / 15:30 / 18:15) at low cost:
  - Daily Faceoff line combinations (shared 3-hour cache data/logs/line_combos_cache.json; 32 polite page reads at most)
  - this morning's read-only ESPN pull (pull_latest_raw.json): free agents, every team's roster + injury status
  - the cached NHL game logs (cache/nhl) for each player's season role (PP1 / top-6 F / top-4 D share)
A free agent triggers a candidate when he is NOW on PP1 or in the top-6 F / top-4 D on Daily Faceoff, his season
share of that role is under 50%, and he was not in that role at the previous poll (first poll: share under 34%).
A teammate listed OUT / injured reserve is named as the likely reason. The alert fires only if his rest-of-season
value (talent value x remaining games x the tuned PP1 role factor, clamped 0.8-1.2) beats the weakest DROPPABLE
roster player (same drop protection as the digest: never_drop / force_start names, >50% or unknown owned, top-half ROS, injured
top-half) by at least max(15 pts, 10%). Before the first poll the "previous role" is his role in his last NHL game.
Dedupe: one alert per player+role per 7 days; at most 2 alerts/day.
  python -m fh_companion.news_alerts [--dry-run] [--no-fetch]   (alerts go to FH_NOTIFY_CMD)
"""
from __future__ import annotations

import argparse, json, shlex, subprocess, sys
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import CFG
from . import lineup_model as LM, lineup_opt
from . import pickup_digest as PD

DATA = Path(CFG["data_dir"])
STATE = DATA / "logs" / "news_alerts_state.json"
LOG = DATA / "logs" / "news_alerts.log"
LINES_CACHE = DATA / "logs" / "line_combos_cache.json"
DAILY_CAP, DEDUPE_DAYS = 2, 7
MARGIN_PTS, MARGIN_FRAC = 15.0, 0.10
NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION"}


def log(m):
    line = f"{datetime.now().isoformat(timespec='seconds')} {m}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f: f.write(line + "\n")


def role_label(r):
    return "PP1" if r.get("pp1") else ("top-6 F / top-4 D" if r.get("top") else None)


def promotions(fa, abbrev, lines, base, prev, idx, CM, N, last=None):
    """Pure-ish: [(player, role_key, now_role, share)] for free agents newly in a bigger role."""
    out = []
    for p in fa:
        team = CM._nhl(abbrev.get(p["pro"]) or "")
        t = lines.get(team) or {}
        if not t: continue
        ro = t.get(N.norm_name(p["name"]))
        if ro is None: continue
        pid = CM.match_pid(idx, team, p["name"])
        b = base.get(pid) or {"pp1": 0.0, "top": 0.0, "n": 0}
        before = prev.get(str(p["id"])) or (last or {}).get(pid) or {}   # previous poll, else his last NHL game
        for key in ("pp1", "top"):
            if not ro.get(key): continue
            share = b.get(key, 0.0)
            was = before.get(key)
            if share < 0.5 and (was == 0 or (was is None and share < 0.34)):
                out.append((p, key, ro, share))
                break
    return out


def evaluate(data, cfg, today, cands, line_k_pp1):
    """For each candidate, the best droppable roster player to swap and the rest-of-season gain (after role factor)."""
    spids = [PD.spid_of(today)]
    roster, fa, sched = data["roster"], data["fa"], data["sched"]
    cfg = LM.config(dict({k: v for k, v in cfg.items() if k in LM.DEFAULTS}, low_gp_mult=1.0))
    hv = PD.values(roster + fa, cfg, healthy=True)
    ros = PD.ros_points(roster + fa, hv, sched, spids[0], cfg)
    rank, prot = PD.ros_rank(roster, ros), PD.protection(roster, ros)
    ok = [p for p in roster if not prot[p["id"]]]
    res = []
    for p, key, ro, share in cands:
        if p["inj"] in NO_START or p["injured"]: continue
        mult = 1.0 + (line_k_pp1 * (1 - share) if key == "pp1" else 0.0)
        mult = max(0.8, min(1.2, mult))
        adj = ros[p["id"]] * mult
        same = [d for d in ok if lineup_opt.is_goalie(d) == lineup_opt.is_goalie(p)]
        if not same: continue
        d = min(same, key=lambda x: ros[x["id"]])
        gain = adj - ros[d["id"]]
        if ros[p["id"]] <= ros[d["id"]] * 0.9: continue          # talent must already be close
        if gain >= max(MARGIN_PTS, MARGIN_FRAC * ros[d["id"]]):
            res.append({"add": p["name"], "add_id": p["id"], "add_team": data["abbrev"].get(p["pro"]), "role": key,
                        "share": round(share, 2), "drop": d["name"], "drop_id": d["id"], "drop_own": d.get("own"),
                        "drop_rank": rank[d["id"]], "roster_size": len(roster), "ros_gain": round(gain, 1),
                        "add_ros": round(adj, 1), "drop_ros": ros[d["id"]], "waivers": p.get("status") == "WAIVERS"})
    return sorted(res, key=lambda r: -r["ros_gain"])


def injured_teammates(pull, pro, exclude):
    out = []
    for t in pull["league"]["j"]["teams"]:
        for e in t["roster"]["entries"]:
            pl = e["playerPoolEntry"]["player"]
            if pl.get("proTeamId") == pro and pl.get("injuryStatus") in ("OUT", "INJURY_RESERVE") and pl["fullName"] != exclude:
                out.append(pl["fullName"])
    return out[:2]


def gate(alerts, state, today):
    """Dedupe (player+role per DEDUPE_DAYS) and the daily cap. Returns (to_send, new_state)."""
    sent = {k: v for k, v in (state.get("sent") or {}).items() if date.fromisoformat(v) > today - timedelta(days=DEDUPE_DAYS)}
    n_today = sum(1 for v in (state.get("sent_days") or {}).get(today.isoformat(), []))
    out = []
    for a in alerts:
        k = f"{a['add_id']}:{a['role']}"
        if k in sent: continue
        if n_today + len(out) >= DAILY_CAP: break
        out.append(a); sent[k] = today.isoformat()
    days = {d: v for d, v in (state.get("sent_days") or {}).items() if date.fromisoformat(d) > today - timedelta(days=DEDUPE_DAYS)}
    days.setdefault(today.isoformat(), []).extend(f"{a['add_id']}:{a['role']}" for a in out)
    return out, dict(state, sent=sent, sent_days=days)


def message(a, why):
    role = "PP1" if a["role"] == "pp1" else "the top 6 F / top 4 D"
    own = "?" if a["drop_own"] is None else f"{a['drop_own']:.1f}%"
    w = " (on waivers)" if a["waivers"] else ""
    return (f"{a['add']} ({a['add_team']}){w} moved to {role} on Daily Faceoff lines (season share {a['share']:.0%})"
            + (f"; {'teammates' if ',' in why else 'teammate'} {why} {'are' if ',' in why else 'is'} out" if why else "") + f". Add {a['add']} / drop {a['drop']} ({own} owned, "
            f"#{a['drop_rank']} of {a['roster_size']} rest of season): +{a['ros_gain']} rest-of-season pts. "
            "Suggestion only; nothing was added or dropped.")


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--pull", default=str(DATA / "pull_latest_raw.json"))
    a = ap.parse_args(argv)
    from . import context_model as CM, nhl_stats as N, line_combos as LC
    today = date.today()
    pull = json.loads(Path(a.pull).read_text())
    data = PD.parse(pull)
    if a.no_fetch: lines, st = LC.fetch_all(LINES_CACHE, fetch=CM._no_fetch, ttl=LC.MAX_STALE, sleep=0)
    else: lines, st = LC.fetch_all(LINES_CACHE)
    # fetches only missing days (normally just yesterday) - this also keeps cache/nhl fresh for the weekly tests
    days = N.load_range(date.fromisoformat(CFG["season_start"]), today - timedelta(days=1), fetch=not a.no_fetch, sleep=0.3)
    base, last = CM.role_history(days, today)
    idx = CM.name_index(days)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    prev = state.get("roles") or {}
    cands = promotions(data["fa"], data["abbrev"], lines, base, prev, idx, CM, N, last)
    cfg = LM.config(CFG.get("lineup_model") or {})
    k = float(cfg.get("line_k_pp1") or 0.15)
    alerts = evaluate(data, cfg, today, cands, k)
    # remember every FA's current role for the next poll
    roles = {}
    for p in data["fa"]:
        t = lines.get(CM._nhl(data["abbrev"].get(p["pro"]) or "")) or {}
        ro = t.get(N.norm_name(p["name"]))
        if t: roles[str(p["id"])] = {"pp1": int(bool(ro and ro.get("pp1"))), "top": int(bool(ro and ro.get("top")))}
    send, new_state = gate(alerts, state, today)
    new_state["roles"] = roles; new_state["last_run"] = datetime.now().isoformat(timespec="seconds")
    log(f"lines={st} ({len(lines)} teams) promotions={len(cands)} worth_it={len(alerts)} send={len(send)}"
        + "".join(f" | {x['add']}->{x['role']} +{x['ros_gain']} vs {x['drop']}" for x in alerts[:4]))
    if a.dry_run:
        for x in alerts: print(message(x, ", ".join(injured_teammates(pull, next(p['pro'] for p in data['fa'] if p['id'] == x['add_id']), x['add']))))
        return 0
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(new_state)); tmp.replace(STATE)
    for x in send:
        pro = next(p["pro"] for p in data["fa"] if p["id"] == x["add_id"])
        msg = message(x, ", ".join(injured_teammates(pull, pro, x["add"])))
        if PD.NOTIFY:
            subprocess.run(shlex.split(PD.NOTIFY) + ["Fantasy hockey: breaking pickup", msg], timeout=60, check=False)
    if send and PD.NOTIFY:
        from . import approvals as AP   # records approvals only; never transacts
        AP.offer("news", [dict(x, n=i) for i, x in enumerate(send, 1)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
