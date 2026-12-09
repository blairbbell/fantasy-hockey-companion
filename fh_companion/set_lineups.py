"""set_lineups - rest-of-season daily lineup optimizer for your ESPN fantasy hockey team.
LINEUP MOVES ONLY (ROSTER / FUTURE_ROSTER LINEUP items). No adds/drops/claims/trades. IR untouched.
Modes:  plan [from] [to]   (DEFAULT - read-only, prints moves)
        run  [from] [to]   (WRITES lineup changes to ESPN)
        verify [spid,spid,...]     (default: latest..final)
        repair spid,spid,...       (WRITES: like run, only for the listed periods; keeps the log)
Value: lineup_model.py (blend, stale-projection cap, availability multiplier, goalie start probability);
       tune it with the config `lineup_model` object (see README). Optional per-day context multipliers
       (context_model.py: opponent, back-to-backs, line roles) apply when `opp_adjust` / `line_signal` are on.
Slots: max-weight assignment over each player's full eligibleSlots (lineup_opt.py), so a multi-position bench
       player starts whenever shifting starters between slots makes room; an exchange audit proves optimality.
       When config form_weight > 0, each player's value is nudged toward recent (last-7 or last-15) points per game.
Rules: players with injuryStatus OUT / INJURY_RESERVE / SUSPENSION (or injured=True) are never put in active slots;
       per-player overrides (force_bench / force_start) come ONLY from player_overrides.json (player_overrides.py); each
       needs an expiry (until date or until_healthy: true), otherwise it is ignored with a warning.
Usage: python3 -m fh_companion.set_lineups [plan|run|verify] ...
"""
from datetime import date, timedelta, datetime
import json, sys, time
from .config import CFG
from .espn_common import DATA, TEAM, STAT_SEASON, STAT_PROJ, STAT_LAST_YEAR, STAT_L7, session, league, pro_schedule, post_tx
from . import lineup_opt  # pure slot optimizer + dual-eligibility shift audit
from . import lineup_model as LM  # per-player value model
from . import goalie_sources as GS  # web goalie-start sources
MODEL = LM.config(CFG.get("lineup_model") or {})
try:
    from . import context_model as CM  # opponent / back-to-back / line-role multipliers (off unless enabled)
except Exception:  # noqa: BLE001 - context is optional
    CM = None

# ESPN last-15 split is 02YYYY (espn_common already exposes last-7 as STAT_L7).
STAT_L15 = f"02{CFG['season']}"
FORM_WEIGHT = float(CFG.get("form_weight") or 0)
FORM_DAYS = int(CFG.get("form_days") or 14)
FORM_STAT = STAT_L7 if FORM_DAYS <= 7 else STAT_L15

SLOTS = CFG["lineup_slots"]   # {slot id: count}; C=0 LW=1 RW=2 D=4 G=5 UTIL=6
BENCH, IR, BENCH_N = 7, 8, CFG["bench_slots"]
SLOTNAME = {0: "C", 1: "LW", 2: "RW", 3: "F", 4: "D", 5: "G", 6: "UTIL", 7: "BN", 8: "IR"}
NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION"}
from . import player_overrides as PO  # per-player overrides with expiry
OVERRIDES, OVERRIDE_WARNINGS = PO.load()
BIG = 10**9
LOG = DATA / "set_lineups.log"
DESIRED_PATH = DATA / "lineup_desired.json"
SEASON_START = date.fromisoformat(CFG["season_start"])

def log(m):
    print(m, flush=True)
    with LOG.open("a", encoding="utf-8") as f: f.write(m + "\n")

def spid_date(s): return (SEASON_START + timedelta(days=s - 1)).isoformat()

def roster(s, spid):
    j = league(s, ["mRoster", "mStatus"], scoringPeriodId=spid, _=int(time.time()*1000))
    t = next(x for x in j["teams"] if x["id"] == TEAM)
    pl = []
    for e in t["roster"]["entries"]:
        p = e["playerPoolEntry"]["player"]
        pl.append({"id": e["playerId"], "slot": e["lineupSlotId"], "name": p["fullName"], "elig": p.get("eligibleSlots") or [],
                   "pro": p.get("proTeamId"), "inj": p.get("injuryStatus"), "injured": bool(p.get("injured")),
                   "stats": [{"id": x["id"], "applied": x.get("appliedTotal"), "st": x.get("stats")} for x in (p.get("stats") or [])
                             if x["id"] in (STAT_SEASON, STAT_PROJ, STAT_LAST_YEAR, STAT_L7, STAT_L15)]})
    return {"latest": j["status"]["latestScoringPeriod"], "final": j["status"]["finalScoringPeriod"], "players": pl}

def schedule(s):
    j = pro_schedule(s); out = {}
    for t in j["settings"]["proTeams"]:
        gbs = t.get("proGamesByScoringPeriod") or {}
        out[str(t["id"])] = {"abbrev": t["abbrev"], "games": {sp: [g["date"] for g in gs] for sp, gs in gbs.items()},
                             "opps": {sp: [g.get("homeProTeamId") if g.get("awayProTeamId") == t["id"] else g.get("awayProTeamId") for g in gs]
                                      for sp, gs in gbs.items()}}
    return out

is_goalie = lineup_opt.is_goalie
def unavailable(p): return p["inj"] in NO_START or p["injured"]

STAT_KEYS = {STAT_SEASON: "season", STAT_LAST_YEAR: "last_year", STAT_PROJ: "proj", STAT_L7: "last7", STAT_L15: "last15"}

def model_stats(p):
    return {STAT_KEYS[s["id"]]: s for s in p["stats"] if s["id"] in STAT_KEYS}

def ovr_action(p, spid=None):
    # Active override for player p on the scoring period's day (default: today).
    on = date.fromisoformat(spid_date(spid)) if spid is not None else date.today()
    return PO.action_for(p["name"], OVERRIDES, on, p)

def value(p, pool_mean=None, cfg=None):
    """Per-game lineup value (lineup_model.player_value) with the configured form blend and force_start list."""
    return LM.player_value(model_stats(p), is_goalie(p), p.get("inj"), p.get("injured"), cfg or MODEL,
                           FORM_WEIGHT, "last7" if FORM_STAT == STAT_L7 else "last15", pool_mean=pool_mean,
                           force_start=ovr_action(p) == "force_start", effective_value=lineup_opt.effective_value)

def pool_means(players, cfg=None):
    """Mean pre-availability value of skaters / goalies for shrinkage (league rosters from the morning pull
    when available, else this roster). Only used when shrink_high > 0."""
    cfg = cfg or MODEL
    if not cfg.get("shrink_high"): return {True: None, False: None}
    pool = []
    try:
        j = json.loads((DATA / "pull_latest_raw.json").read_text())
        for t in j["league"]["j"]["teams"]:
            for e in t["roster"]["entries"]:
                q = e["playerPoolEntry"]["player"]
                pool.append({"name": q["fullName"], "elig": q.get("eligibleSlots") or [], "inj": None, "injured": False,
                             "stats": [{"id": x["id"], "applied": x.get("appliedTotal"), "st": x.get("stats")} for x in q.get("stats") or []]})
    except Exception:
        pool = players
    base = {True: [], False: []}
    for q in pool:
        _, i = LM.player_value(model_stats(q), is_goalie(q), None, False, dict(cfg, shrink_high=0), FORM_WEIGHT,
                               effective_value=lineup_opt.effective_value)
        base[is_goalie(q)].append(i["base"])
    return {g: LM.pool_mean(v) for g, v in base.items()}

def team_games_before(sched, pro, spid):
    return sum(1 for sp, gs in sched.get(str(pro), {}).get("games", {}).items() if int(sp) < spid and gs)

def goalie_prior_p(p, spid, sched, vinfo, cfg=None):
    """Stats-only chance a goalie starts his team's game on spid (1.0 for skaters / when disabled)."""
    if not is_goalie(p): return 1.0
    i = vinfo.get(p["id"]) or {}
    b2b = bool(sched.get(str(p["pro"]), {}).get("games", {}).get(str(spid - 1)))
    return LM.goalie_start_prob(i.get("starts") or 0, team_games_before(sched, p["pro"], spid), b2b, cfg or MODEL)

LATEST = None      # latest scoring period, set by main(); web start sources only cover LATEST and LATEST+1
_WEB = {}          # spid -> fetch_day() result (this process)
GS_CFG = GS.cfg()

def web_reads(spid, ttl=None):
    """Goalie-source reads for the scoring period's date (today / tomorrow only); {} when off or failing."""
    if not MODEL.get("web_start_sources", True) or LATEST is None or spid not in (LATEST, LATEST + 1):
        return {"reads": {}, "status": {}}
    if spid not in _WEB:
        try:
            from zoneinfo import ZoneInfo
            _WEB[spid] = GS.fetch_day(date.fromisoformat(spid_date(spid)), ZoneInfo("America/Detroit"),
                                      cache_path=DATA / "logs" / "goalie_sources_cache.json", ttl=ttl, c=GS_CFG)
        except Exception as e:  # never let a web source break the lineup run
            _WEB[spid] = {"reads": {}, "status": {"all": f"failed: {type(e).__name__}: {e}"[:120]}}
    return _WEB[spid]

def goalie_start_p(p, spid, sched, vinfo, cfg=None, detail=None):
    """Chance a goalie starts on spid: the stats prior blended with fresh web reads (see goalie_sources)."""
    prior = goalie_prior_p(p, spid, sched, vinfo, cfg)
    if not is_goalie(p): return prior
    abbr = GS.GC.normalize_team((sched.get(str(p["pro"]), {}) or {}).get("abbrev"))
    reads = web_reads(spid)["reads"].get(abbr) or []
    q, lines, _ = GS.blend(p["name"], prior, reads, GS_CFG)
    if detail is not None: detail.extend(lines)
    return q if q is not None else prior

def log_goalie_sources(players, sched, vbyid, spids):
    """One line per goalie per day (per-source status + final probability) -> logs/goalie_sources_YYYYMMDD.log."""
    lines = []
    for spid in spids:
        w = web_reads(spid)
        if not w["status"] and not w["reads"] and (LATEST is None or spid not in (LATEST, LATEST + 1)): continue
        lines.append(f"[{spid} {spid_date(spid)}] sources: " + ", ".join(f"{k}={v}" for k, v in w["status"].items()))
        for p in players:
            if not is_goalie(p) or p["slot"] == IR: continue
            if not sched.get(str(p["pro"]), {}).get("games", {}).get(str(spid)): continue
            d = []; fin = goalie_start_p(p, spid, sched, vbyid, detail=d)
            lines.append("  " + GS.goalie_line(p["name"], sched.get(str(p["pro"]), {}).get("abbrev"), goalie_prior_p(p, spid, sched, vbyid), fin, d))
    if lines:
        for ln in lines: print(ln, flush=True)
        GS.write_log(DATA / "logs" / f"goalie_sources_{datetime.now():%Y%m%d}.log", lines)

CTX_FETCH = False  # the morning run/plan may fetch NHL stats + Daily Faceoff; pre-game checks use caches only
_CTX = {"built": False, "obj": None}

def context():
    """LiveContext when lineup_model opp_adjust / line_signal is on (built once per process; None when off or failing)."""
    if CM is None or not (MODEL.get("opp_adjust") or MODEL.get("line_signal")): return None
    if not _CTX["built"]:
        _CTX["built"] = True
        try:
            _CTX["obj"] = CM.LiveContext(MODEL, kit=DATA, fetch=CTX_FETCH, log=log, season_start=SEASON_START)
        except Exception as e:  # noqa: BLE001 - never let context break a lineup
            log(f"  context unavailable ({type(e).__name__}: {e}); multipliers off")
    return _CTX["obj"]

def rate_adjust(players, vals, vbyid, sched):
    """Scale skater values by rate_model.blend_ratio when lineup_model rate_blend > 0 (off by default)."""
    w = MODEL.get("rate_blend") or 0
    if not w: return
    try:
        from . import nhl_stats as N, rate_model as RM
        days = N.load_range(SEASON_START, date.today() - timedelta(days=1), fetch=CTX_FETCH)
        pri, mp = RM.load_priors(fetch=False)
        book = RM.RateBook(days, date.today(), pri, mp)
        n = 0
        for p in players:
            if is_goalie(p): continue
            npid = book.nhl_pid(sched.get(str(p["pro"]), {}).get("abbrev"), p["name"])
            r = book.value(npid)[0] if npid else None
            m = RM.blend_ratio(r, (vbyid.get(p["id"]) or {}).get("base"), w)
            if m != 1.0:
                vals[p["id"]] = round(vals[p["id"]] * m, 3); vbyid[p["id"]]["rate_mult"] = round(m, 3); n += 1
        log(f"  rate model on (w={w}, {n} skaters adjusted)")
    except Exception as e:  # noqa: BLE001 - never let the rate model break a lineup
        log(f"  rate model unavailable ({type(e).__name__}: {e}); values unchanged")

def ctx_mult(p, spid, sched):
    c = context()
    return c.mult(p, spid, sched, is_goalie(p)) if c is not None else 1.0

def league_slots(s):
    """Active lineup slot counts from your league's settings (fallback: config `lineup_slots` / `bench_slots`)."""
    try:
        j = league(s, ["mSettings"])
        c = {int(k): v for k, v in j["settings"]["rosterSettings"]["lineupSlotCounts"].items()}
        act = {k: v for k, v in c.items() if k not in (BENCH, IR) and v > 0}
        return (act or dict(SLOTS)), c.get(BENCH, BENCH_N)
    except Exception as e:
        log(f"  slot counts from league settings failed ({e}); using config {SLOTS}")
        return dict(SLOTS), BENCH_N


def optimize(players, spid, sched, vals, now_ms, latest, slots=None, bench_n=BENCH_N, vinfo=None,
             extra_forced=(), freeze=(), keep_active=(), ignore_overrides=False):
    """Desired slot per non-IR player for one scoring period (see lineup_opt.assign).
    extra_forced: ids that must sit (e.g. confirmed scratches); freeze: ids that must not move;
    keep_active: ids given a large bonus so they stay in an active slot (they may still shift slots)."""
    movable = [p for p in players if p["slot"] != IR]
    info = {}
    for p in movable:
        games = sched.get(str(p["pro"]), {}).get("games", {}).get(str(spid), [])
        has = bool(games)
        locked = (spid == latest and any(d <= now_ms + 60000 for d in games)) or p["id"] in freeze
        act = None if ignore_overrides else ovr_action(p, spid)
        forced = (((act == "force_bench") or unavailable(p)) and act != "force_start") or p["id"] in extra_forced
        w = vals.get(p["id"], 0.0) if has else 0.0
        if has and vinfo is not None: w = round(w * goalie_start_p(p, spid, sched, vinfo) * ctx_mult(p, spid, sched), 3)
        if has and p["id"] in keep_active and not forced: w += 1000.0
        info[p["id"]] = dict(has=has, locked=locked, forced=forced, w=w)
    try:
        desired = lineup_opt.assign(movable, info, slots or SLOTS, bench_n)
    except RuntimeError as e:
        raise RuntimeError(f"{e} spid {spid}")
    return desired, info


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode not in ("plan", "run", "verify", "repair"): sys.exit(__doc__)
    writes = mode in ("run", "repair")
    s = session()
    boot = roster(s, 0); latest, final = boot["latest"], boot["final"]
    global LATEST, CTX_FETCH
    LATEST = latest
    CTX_FETCH = mode in ("plan", "run", "repair")
    sched = schedule(s)
    slots, bench_n = league_slots(s)
    players0 = roster(s, latest)["players"]
    vals, vinfo, vbyid = {}, {}, {}
    pm = pool_means(players0)
    for p in players0:
        vals[p["id"]], vinfo[p["name"]] = value(p, pm[is_goalie(p)]); vbyid[p["id"]] = vinfo[p["name"]]
    rate_adjust(players0, vals, vbyid, sched)
    names = {p["id"]: p["name"] for p in players0}
    if mode in ("plan", "run", "repair"): log_goalie_sources(players0, sched, vbyid, [latest, latest + 1])
    if mode == "run": LOG.write_text("", encoding="utf-8")
    if mode in ("plan", "run", "repair"):
        log(f"{datetime.now().isoformat(timespec='seconds')} mode={mode} latest={latest} final={final}")
        for p in sorted(players0, key=lambda x: -vals[x["id"]]):
            act = ovr_action(p)
            flag = " NO-START" if ((unavailable(p) or act == "force_bench") and act != "force_start") and p["slot"] != IR else ""
            if act: flag += f" override={act}"
            formbit = ""
            vi = vinfo.get(p["name"]) or {}
            if FORM_WEIGHT > 0 and vi.get("form_pg") is not None:
                formbit = f" form={vi['form_pg']}"
            if vi.get("avail", 1) != 1: formbit += f" avail={vi['avail']}({vi.get('avail_why')})"
            if vi.get("stale_proj"): formbit += " stale-proj-capped"
            if vi.get("rate_mult"): formbit += f" rate={vi['rate_mult']}"
            cm = ctx_mult(p, latest, sched) if sched.get(str(p["pro"]), {}).get("games", {}).get(str(latest)) else 1.0
            if cm != 1.0: formbit += f" ctx={cm}"
            if is_goalie(p) and sched.get(str(p["pro"]), {}).get("games", {}).get(str(latest)):
                formbit += f" p_start={goalie_start_p(p, latest, sched, vbyid)}"
            log(f"  {SLOTNAME[p['slot']]:4s} {p['name']:22s} {sched.get(str(p['pro']),{}).get('abbrev')} inj={p['inj']} value={vals[p['id']]}{formbit}{flag}")
    if mode in ("verify", "repair"):
        spids = [int(x) for x in sys.argv[2].split(",") if x.strip()] if len(sys.argv) > 2 else list(range(latest, final+1))
        if mode == "repair": spids = [x for x in spids if x >= latest]
    else:
        lo = int(sys.argv[2]) if len(sys.argv) > 2 else latest
        hi = int(sys.argv[3]) if len(sys.argv) > 3 else final
        spids = list(range(lo, hi+1))
    desired_store = json.loads(DESIRED_PATH.read_text()) if DESIRED_PATH.exists() else {}
    report = {"ok": [], "already": [], "partial": [], "planned": [], "fail": []}
    for spid in spids:
        try:
            now_ms = time.time()*1000
            tx = "ROSTER" if spid == latest else "FUTURE_ROSTER"
            res = None; sit = []; diff = []
            for attempt in range(4):
                pl = roster(s, spid)["players"]
                desired, info = optimize(pl, spid, sched, vals, now_ms, latest, slots, bench_n, vinfo=vbyid)
                diff = [p for p in pl if p["slot"] != IR and desired[p["id"]] != p["slot"] and not info[p["id"]]["locked"]]
                if attempt == 0:
                    desired_store[str(spid)] = {str(k): v for k, v in desired.items()}
                    sit = [names.get(p["id"], p["name"]) for p in pl if p["slot"] != IR and info[p["id"]]["has"] and desired[p["id"]] == BENCH]
                if not diff:
                    res = "already" if attempt == 0 else "ok"; break
                if mode in ("plan", "verify"):
                    if mode == "plan":
                        log(f"  [{spid}] moves: " + "; ".join(f"{p['name']} {SLOTNAME[p['slot']]}->{SLOTNAME[desired[p['id']]]}" for p in diff))
                        for c in lineup_opt.shift_chains([p for p in pl if p["slot"] != IR], desired, slotname=SLOTNAME): log(f"  [{spid}] {c}")
                    res = "planned" if mode == "plan" else "mismatch"; break
                if attempt == 0:
                    for c in lineup_opt.shift_chains([p for p in pl if p["slot"] != IR], desired, slotname=SLOTNAME): log(f"  [{spid}] {c}")
                items = sorted([{"playerId": p["id"], "type": "LINEUP", "fromLineupSlotId": p["slot"], "toLineupSlotId": desired[p["id"]]} for p in diff],
                               key=lambda it: 0 if it["toLineupSlotId"] == BENCH else 1)
                payload = {"isLeagueManager": False, "teamId": TEAM, "type": tx, "scoringPeriodId": spid, "executionType": "EXECUTE", "items": items}
                r = post_tx(s, payload, {p["id"]: p["slot"] for p in pl})
                if r["status"] not in (200, 201):
                    log(f"  [{spid}] attempt {attempt} POST {r['status']} n={len(items)} {r['body'][:200]}")
                    if attempt >= 1:
                        for it in items:
                            rr = post_tx(s, {**payload, "items": [it]}, {p["id"]: p["slot"] for p in pl})
                            if rr["status"] not in (200, 201):
                                log(f"    single {names.get(it['playerId'])} {rr['status']} {rr['body'][:160]}")
                time.sleep(0.25)
            else:
                res = "partial"
            entry = {"spid": spid, "date": spid_date(spid), "status": res, "tx": tx, "sit_with_game": sit, "n_moves": len(diff) if res in ("planned","mismatch") else 0}
            if mode == "verify":
                pl = roster(s, spid)["players"]
                entry["lineup"] = {SLOTNAME[sl]: [p["name"] + ("" if sched.get(str(p['pro']),{}).get('games',{}).get(str(spid)) else "*") for p in pl if p["slot"] == sl] for sl in (0,1,2,4,6,5,7,8)}
            key = {"already": "already", "ok": "ok", "partial": "partial", "planned": "planned"}.get(res, "fail")
            report[key].append(entry)
            if mode != "plan" or res != "already":
                log(f"[{spid} {spid_date(spid)}] {res} sit={sit}")
        except SystemExit:
            raise
        except Exception as e:
            log(f"[{spid}] EXCEPTION {e}")
            report["fail"].append({"spid": spid, "date": spid_date(spid), "status": "exception", "err": str(e)})
    if writes: DESIRED_PATH.write_text(json.dumps(desired_store))
    (DATA / f"lineup_{mode}_report.json").write_text(json.dumps(report, indent=1))
    log(f"DONE mode={mode} spids={spids[0] if spids else '-'}..{spids[-1] if spids else '-'} " + " ".join(f"{k}={len(v)}" for k, v in report.items()))

if __name__ == "__main__":
    main()
