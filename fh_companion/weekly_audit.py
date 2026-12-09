"""weekly_audit - Monday self-audit of last week's lineups + candidate model weights.

Read-only toward ESPN (GET only, never posts). Steps:
 1. Archive: gzip each dated 9:00 AM pull into data/archive/ (purge_old_data.sh deletes dated pulls after N days).
 2. Real audit of last week (Mon-Sun): reads each day's actual lineup and points from ESPN (mRoster for that
    scoring period). Points lost = hindsight-best lineup (same slot rules, same rosters) minus points started.
    Calls = start/sit decisions for players with a game (forced sits excluded); wrong = players the hindsight-best
    lineup would have flipped. Appended to data/audit_history.jsonl (running score).
 3. Candidate weights: replays every archived day with the live model (config lineup_model + form_weight)
    and candidate variations (fh_companion.backtest). A candidate is adopted into data/lineup_model.json only if it
    loses fewer league-wide bench points than the live model on the whole window AND on the last 7 days
    (holdout), by at least MIN_GAIN, and this team's bench points lost are not higher. Otherwise the live model
    stays and the reason is logged. The previous file is backed up first. To use an adopted set, copy it into the
    config's lineup_model object (config.json stays yours; this tool never edits it).
  python -m fh_companion.weekly_audit [--no-espn] [--dry-run] [--week-end YYYY-MM-DD]
"""
from __future__ import annotations

import argparse, copy, gzip, json, os, shutil, sys, time
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import CFG
from . import lineup_model as LM, lineup_opt
KIT = Path(CFG["data_dir"])
ARCH = KIT / "archive"
HIST = KIT / "audit_history.jsonl"
MODEL_PATH = KIT / "lineup_model.json"
MIN_GAIN = 0.02            # candidate must cut league bench points lost by >= 2% (whole window and holdout)
SLOTS = dict(CFG["lineup_slots"])
from . import player_overrides as PO  # per-player lineup overrides with expiry
OVERRIDES, _ = PO.load()
TEAM = CFG["team_id"]
SEASON_DAY1 = date.fromisoformat(CFG["season_start"])


def log(msg):
    line = f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z} {msg}"
    print(line, flush=True)
    (KIT / "logs").mkdir(parents=True, exist_ok=True)
    with open(KIT / "logs" / "weekly_audit.log", "a", encoding="utf-8") as f: f.write(line + "\n")


def spid_of(d: date) -> int: return (d - SEASON_DAY1).days + 1


def archive_pulls(kit=KIT, arch=ARCH):
    arch.mkdir(parents=True, exist_ok=True); n = 0
    for p in sorted(kit.glob("pull_*_0900_raw.json")):
        out = arch / (p.name + ".gz")
        if out.exists(): continue
        tmp = out.with_suffix(".tmp")
        with open(p, "rb") as f, gzip.open(tmp, "wb") as g: shutil.copyfileobj(f, g)
        tmp.replace(out); n += 1
    return n


# ------------------------------------------------------------------ real audit
def day_audit(players, sched_games, spid):
    """players: [{id,name,slot,elig,inj,injured,pts}] for one scoring period (actual slots & points).
    Returns {started, best, lost, calls, wrong, flips:[...]}."""
    mov = [p for p in players if p["slot"] != 8]
    has = {p["id"]: bool(sched_games(p, spid)) for p in mov}
    def forced(p):
        act = PO.action_for(p["name"], OVERRIDES, SEASON_DAY1 + timedelta(days=int(spid) - 1), p)
        return (act == "force_bench" or LM.availability(p.get("inj"), p.get("injured"), 99, True, LM.config())[0] == 0) \
            and act != "force_start"
    info = {p["id"]: dict(has=has[p["id"]], locked=False, forced=forced(p), w=max(p["pts"], 0) + 1e-3 if has[p["id"]] else 0.0) for p in mov}
    best = lineup_opt.assign(mov, info, SLOTS, CFG["bench_slots"])
    started = sum(p["pts"] for p in mov if p["slot"] != 7 and has[p["id"]])
    best_pts = sum(p["pts"] for p in mov if best[p["id"]] != 7 and has[p["id"]])
    calls = [p for p in mov if has[p["id"]] and not info[p["id"]]["forced"]]
    flips = [p for p in calls if (p["slot"] == 7) != (best[p["id"]] == 7)]
    wrong = [p for p in flips if p["slot"] == 7]          # benched, hindsight would start
    return {"started": round(started, 2), "best": round(best_pts, 2), "lost": round(best_pts - started, 2),
            "calls": len(calls), "wrong": len(wrong),
            "flips": [f"{'start' if p['slot'] == 7 else 'sit'} {p['name']} ({p['pts']:+.1f})" for p in flips]}


def real_week(week_start: date, week_end: date, sess=None):
    from . import espn_common as ec
    s = sess or ec.session()
    sched = ec.pro_schedule(s)
    games = {t["id"]: {int(sp): gs for sp, gs in (t.get("proGamesByScoringPeriod") or {}).items()} for t in sched["settings"]["proTeams"]}
    out = []
    d = week_start
    while d <= week_end:
        spid = spid_of(d)
        j = ec.league(s, ["mRoster"], scoringPeriodId=spid)
        t = next(x for x in j["teams"] if x["id"] == TEAM)
        pl = []
        for e in t["roster"]["entries"]:
            ppe = e["playerPoolEntry"]; p = ppe["player"]
            pl.append({"id": e["playerId"], "name": p["fullName"], "slot": e["lineupSlotId"], "elig": p.get("eligibleSlots") or [],
                       "pro": p.get("proTeamId"), "inj": p.get("injuryStatus"), "injured": bool(p.get("injured")),
                       "pts": float(ppe.get("appliedStatTotal") or 0)})
        r = day_audit(pl, lambda p, sp: games.get(p["pro"], {}).get(sp), spid)
        r["date"] = d.isoformat(); out.append(r)
        d += timedelta(days=1); time.sleep(0.3)
    tot = {k: round(sum(x[k] for x in out), 2) for k in ("started", "best", "lost", "calls", "wrong")}
    return {"week": [week_start.isoformat(), week_end.isoformat()], "days": out, **tot}


# ------------------------------------------------------------------ candidates
def candidates(cur: dict) -> dict:
    """One-key-at-a-time variations of the live config (kept small so the Pi finishes in minutes)."""
    out = {}
    def add(name, **ov):
        c = copy.deepcopy(cur); c.update(ov)
        try: LM.config(c)
        except ValueError: return
        out[name] = c
    for v in (1.0, 2.0): add(f"stale_proj_gap={v}", stale_proj_gap=v)
    for v in (0.25, 0.5): add(f"dtd_mult={v}", dtd_mult=v)
    for v in (0.35, 0.7): add(f"low_gp_mult={v}", low_gp_mult=v)
    for v in (10, 30): add(f"season_prior_games={v}", season_prior_games=v)
    for v in (0.15, 0.35): add(f"b2b_same_goalie={v}", b2b_same_goalie=v)
    add("shrink_high=0.1", shrink_high=0.1)
    W = {"season": 0.44, "last_year": 0.23, "last7": 0.11, "last15": 0.17, "proj": 0.05}
    add("weighted", blend="weighted", weights=W)
    add("weighted_no_l15_proj", blend="weighted", weights=dict(W, last15=0.0, proj=0.0))
    return out


def context_candidates(cur: dict, latest=KIT / "context_backtest_latest.json") -> dict:
    """Context feature sets that passed the season signal test (tier A) but are off: try them in the replay too."""
    out = {}
    try:
        cb = json.loads(Path(latest).read_text())
    except Exception:  # noqa: BLE001
        return out
    dec, params = cb.get("decision", {}), cb.get("params", {})
    for name in ("opp", "line", "opp+line"):
        if not (dec.get(name) or {}).get("tier_a"): continue
        c = copy.deepcopy(cur)
        if "opp" in name: c.update(params.get("opp", {})); c["opp_adjust"] = True
        if "line" in name: c.update(params.get("line", {})); c["line_signal"] = True
        if c != cur:
            try: LM.config(c); out[f"context:{name}"] = c
            except ValueError: pass
    return out


def evaluate(cands: dict, live: dict, days: list[date], fw=None):
    fw = float(CFG.get("form_weight") or 0) if fw is None else fw
    from . import backtest as BT
    try:
        from . import context_backtest as CB, nhl_stats
        nd = nhl_stats.load_range(SEASON_DAY1, date.today() - timedelta(days=1), fetch=False)
        BT.values = CB.patched_values(nd)
    except Exception as e:  # noqa: BLE001 - context replay optional
        log(f"context replay unavailable ({type(e).__name__}); evaluating without context multipliers")
    BT.MODELS.clear()
    BT.MODELS["live"] = (LM.config(live), fw)
    for k, c in cands.items(): BT.MODELS[k] = (LM.config(c), fw)
    return BT.run(days, list(BT.MODELS))


def pick(full: dict, hold: dict, min_gain=MIN_GAIN):
    """Best candidate that beats live on both windows, or (None, reasons)."""
    lf, lh = full["live"], hold["live"]
    ok, why = [], {}
    for k in full:
        if k == "live": continue
        f, h = full[k], hold.get(k)
        if not h: why[k] = "no holdout result"; continue
        fg = (lf["league_bench_lost"] - f["league_bench_lost"]) / max(lf["league_bench_lost"], 1e-9)
        hg = (lh["league_bench_lost"] - h["league_bench_lost"]) / max(lh["league_bench_lost"], 1e-9)
        if fg < min_gain: why[k] = f"window gain {fg:+.1%} < {min_gain:.0%}"; continue
        if hg < min_gain: why[k] = f"holdout gain {hg:+.1%} < {min_gain:.0%}"; continue
        if f["my_bench_lost"] > lf["my_bench_lost"] or h["my_bench_lost"] > lh["my_bench_lost"]:
            why[k] = "this team loses more bench points"; continue
        ok.append((fg + hg, k))
    if not ok: return None, why
    return max(ok)[1], why


def archived_days():
    ds = set()
    for f in os.listdir(ARCH) if ARCH.exists() else []:
        if f.startswith("pull_") and f.endswith("_0900_raw.json.gz"): ds.add(date(int(f[5:9]), int(f[9:11]), int(f[11:13])))
    for f in (os.listdir(KIT) if KIT.exists() else []):
        if f.startswith("pull_") and f.endswith("_0900_raw.json"): ds.add(date(int(f[5:9]), int(f[9:11]), int(f[11:13])))
    ds = sorted(ds)
    return [d for d in ds if d + timedelta(days=1) in ds]   # need the next morning for actual points


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--no-espn", action="store_true"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--week-end", default=""); ap.add_argument("--max-days", type=int, default=42)
    a = ap.parse_args(argv)
    n = archive_pulls(); log(f"archived {n} new pull(s)")
    today = date.today()
    week_end = date.fromisoformat(a.week_end) if a.week_end else today - timedelta(days=today.weekday() + 1)   # last Sunday
    week_start = week_end - timedelta(days=6)
    rec = {"run": datetime.now().astimezone().isoformat(timespec="seconds"), "week": [week_start.isoformat(), week_end.isoformat()]}
    if not a.no_espn:
        try:
            rw = real_week(week_start, week_end)
            rec["real"] = {k: rw[k] for k in ("started", "best", "lost", "calls", "wrong")}
            rec["real_flips"] = {d["date"]: d["flips"] for d in rw["days"] if d["flips"]}
            log(f"week {week_start}..{week_end}: started {rw['started']} of best {rw['best']} -> lost {rw['lost']}; "
                f"calls right {rw['calls'] - rw['wrong']}/{rw['calls']}")
        except Exception as e:  # noqa: BLE001
            rec["real_error"] = f"{type(e).__name__}: {e}"[:200]; log(f"real audit failed: {rec['real_error']}")
    live = json.loads(MODEL_PATH.read_text()) if MODEL_PATH.exists() else dict(CFG.get("lineup_model") or {})
    days = archived_days()[-a.max_days:]
    if len(days) >= 10:
        cands = candidates(live); cands.update(context_candidates(live))
        full = evaluate(cands, live, days)
        hold = evaluate(cands, live, days[-7:])
        best, why = pick(full, hold)
        rec["replay_days"] = [days[0].isoformat(), days[-1].isoformat(), len(days)]
        rec["live_replay"] = {"full": full["live"], "holdout": hold["live"]}
        rec["candidates"] = {k: {"league_lost": full[k]["league_bench_lost"], "my_lost": full[k]["my_bench_lost"],
                                 "hold_league_lost": hold[k]["league_bench_lost"], "hold_my_lost": hold[k]["my_bench_lost"],
                                 "why_not": why.get(k)} for k in full if k != "live"}
        if best:
            rec["adopted"] = best
            new = cands[best]
            log(f"adopting {best}: league bench lost {full['live']['league_bench_lost']} -> {full[best]['league_bench_lost']} "
                f"(holdout {hold['live']['league_bench_lost']} -> {hold[best]['league_bench_lost']})")
            if not a.dry_run:
                if MODEL_PATH.exists():
                    shutil.copy2(MODEL_PATH, KIT / f"lineup_model.json.bak-{today:%Y%m%d}")
                LM.config(new)
                tmp = MODEL_PATH.with_suffix(".tmp"); tmp.write_text(json.dumps(new, indent=1)); tmp.replace(MODEL_PATH)
        else:
            rec["adopted"] = None
            log("no candidate beat the live model; keeping it. " + "; ".join(f"{k}: {v}" for k, v in why.items()))
    else:
        rec["adopted"] = None; rec["skip"] = f"only {len(days)} replay days"
        log(rec["skip"])
    if not a.dry_run:
        with open(HIST, "a", encoding="utf-8") as f: f.write(json.dumps(rec, default=str) + "\n")
    print(json.dumps({k: v for k, v in rec.items() if k != "candidates"}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
