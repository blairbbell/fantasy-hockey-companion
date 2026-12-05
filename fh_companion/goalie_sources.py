"""goalie_sources.py - who is starting in goal today? Public web sources, blended with the stats model.

Sources (no logins, polite user-agent, short timeouts, file cache, every source fails soft):
  nhl        NHL api-web game-center boxscore: official starter flag once the lineup is posted (confirmed only)
  dailyfaceoff  Daily Faceoff starting goalies (__NEXT_DATA__): "Confirmed" / "Likely" news strength;
                a name with no strength is only a default pick and counts as unconfirmed
  rotowire   RotoWire NHL lineups page (server-rendered; today and tomorrow): Confirmed / Expected / Unknown

Each source gives, per team, the goalie it names and a status: confirmed, likely or unconfirmed.
`blend()` turns those into the chance that ONE goalie starts, with the stats-based chance (starts share and
back-to-backs, lineup_model.goalie_start_prob) as the prior:

    confirmed starter 0.97     confirmed someone else (backup / not starting) 0.05
    likely starter    0.80     likely someone else                            0.15
    unconfirmed       -> no information, the prior stands

Weights: confirmed reads 8 (and when any source confirms, projections are ignored), likely reads 1.5, scaled by a
per-source reliability; reads that agree on the same
goalie across two or more sources get x1.4, unconfirmed disagreement halves a likely read; the prior weighs 1
(0.25 when anything is confirmed).

Pure parsing/blending functions take page text and are unit tested with saved samples. Network helpers take an
injectable fetcher. Only parsed results (team, name, status) are cached, never pages.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

try:  # package layout
    from . import goalie_check as GC
except ImportError:  # flat kit layout
    import goalie_check as GC

UA = "fantasy-hockey-companion/0.1 (goalie-start-sources; polite, cached)"
SOURCES = ("nhl", "dailyfaceoff", "rotowire")
CONFIRMED, LIKELY, UNCONFIRMED = "confirmed", "likely", "unconfirmed"

DEFAULTS = {
    "p_confirmed_start": 0.97,
    "p_confirmed_other": 0.05,
    "p_likely_start": 0.80,
    "p_likely_other": 0.15,
    "w_confirmed": 8.0,
    "w_likely": 1.5,
    "w_prior": 1.0,
    "w_prior_confirmed": 0.25,
    "agree_bonus": 1.4,
    "disagree_factor": 0.5,
    "source_weight": {"nhl": 1.0, "dailyfaceoff": 1.0, "rotowire": 0.9},
    "ttl_seconds": 1200,        # reuse a cached read this long (pre-game checks pass 0)
    "max_stale_seconds": 21600,  # on fetch failure fall back to a cached read this old
    "timeout": 25,
}


@dataclass
class Read:
    source: str
    team: str
    name: str
    status: str   # confirmed | likely | unconfirmed

    def to_json(self):
        return asdict(self)


# ---------------------------------------------------------------------------
# Parsers (pure)
# ---------------------------------------------------------------------------

def parse_dailyfaceoff(html: str) -> list[Read]:
    """Reads from the Daily Faceoff starting-goalies page (one per team that lists a goalie name)."""
    out: list[Read] = []
    for row in GC.parse_dailyfaceoff_html(html):
        for side in ("home", "away"):
            team = GC.normalize_team(row.get(f"{side}TeamAbbreviation"))
            name = row.get(f"{side}GoalieName")
            if not team or not name:
                continue
            strength = str(row.get(f"{side}NewsStrengthName") or "").strip().lower()
            status = CONFIRMED if strength == "confirmed" else LIKELY if strength == "likely" else UNCONFIRMED
            out.append(Read("dailyfaceoff", team, str(name), status))
    return out


_RW_BOX = re.compile(r'<div class="lineup is-nhl[^"]*">')
_RW_ABBR = re.compile(r'<div class="lineup__abbr">\s*([A-Z]{2,4})\s*</div>')
_RW_LIST = re.compile(r'<ul class="lineup__list is-(visit|home)">(.*?)(?=<ul class="lineup__list is-|$)', re.S)
_RW_GOALIE = re.compile(r'<li class="lineup__player-highlight">(.*?)</li>', re.S)
_RW_NAME = re.compile(r'lineup__player-highlight-name">\s*<a[^>]*>([^<]+)</a>')
_RW_STATUS = re.compile(r'is-(confirmed|expected|unknown)\b')


def parse_rotowire(html: str) -> list[dict]:
    """[{teams: (away, home), reads: [Read, ...]}] for each NHL game on a RotoWire lineups page."""
    games = []
    parts = _RW_BOX.split(html or "")[1:]
    for chunk in parts:
        abbr = [GC.normalize_team(a) for a in _RW_ABBR.findall(chunk)[:2]]
        if len(abbr) < 2:
            continue
        reads = []
        for side, body in _RW_LIST.findall(chunk):
            team = abbr[0] if side == "visit" else abbr[1]
            m = _RW_GOALIE.search(body)
            if not m:
                continue
            nm = _RW_NAME.search(m.group(1))
            if not nm:
                continue
            st = _RW_STATUS.search(m.group(1))
            word = st.group(1) if st else "unknown"
            status = CONFIRMED if word == "confirmed" else LIKELY if word == "expected" else UNCONFIRMED
            reads.append(Read("rotowire", team, nm.group(1).strip(), status))
        games.append({"teams": (abbr[0], abbr[1]), "reads": reads})
    return games


def rotowire_reads_for_games(pages: list[list[dict]], game_pairs: set) -> list[Read]:
    """Pick the page (today / tomorrow) whose matchups overlap the target day's games the most."""
    best, best_n = [], 0
    for games in pages:
        keep = [g for g in games if tuple(g["teams"]) in game_pairs]
        if len(keep) > best_n:
            best, best_n = keep, len(keep)
    return [r for g in best for r in g["reads"]]


def reads_from_boxscore(box: dict) -> list[Read]:
    return [Read("nhl", team, st.name or "", CONFIRMED)
            for team, st in GC.starters_from_boxscore(box).items() if st.name]


# ---------------------------------------------------------------------------
# Blend (pure)
# ---------------------------------------------------------------------------

def cfg(overrides: dict | None = None) -> dict:
    c = json.loads(json.dumps(DEFAULTS))
    for k, v in (overrides or {}).items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown goalie source setting {k!r}")
        if k == "source_weight":
            c[k].update({kk: float(vv) for kk, vv in v.items()})
        else:
            c[k] = v
    return c


def blend(goalie: str, prior: float | None, reads: list[Read], c: dict | None = None) -> tuple[float | None, list[str], str | None]:
    """(probability this goalie starts, per-source detail lines, confirmed starter name or None).

    `prior` None means no model chance is known: the result is then only returned when a source
    is informative (otherwise None)."""
    c = c or DEFAULTS
    info = [r for r in reads if r.status != UNCONFIRMED]
    if any(r.status == CONFIRMED for r in info):
        info = [r for r in info if r.status == CONFIRMED]   # a confirmation outranks any projection
    detail = []
    for r in reads:
        same = GC.names_match(goalie, r.name)
        detail.append(f"{r.source}: {r.name} {r.status}{' (this goalie)' if same else ''}")
    conf_names = [r.name for r in reads if r.status == CONFIRMED]
    confirmed_name = conf_names[0] if conf_names else None
    if not info:
        return prior, detail, confirmed_name
    # agreement between distinct sources on who starts
    groups: list[list[Read]] = []
    for r in info:
        for g in groups:
            if GC.names_match(g[0].name, r.name):
                g.append(r); break
        else:
            groups.append([r])
    split = len(groups) > 1
    num = den = 0.0
    for g in groups:
        agree = len({r.source for r in g}) >= 2
        for r in g:
            same = GC.names_match(goalie, r.name)
            if r.status == CONFIRMED:
                p, w = (c["p_confirmed_start"] if same else c["p_confirmed_other"]), c["w_confirmed"]
            else:
                p, w = (c["p_likely_start"] if same else c["p_likely_other"]), c["w_likely"]
                if split and not agree:
                    w *= c["disagree_factor"]
            w *= c["source_weight"].get(r.source, 1.0)
            if agree:
                w *= c["agree_bonus"]
            num += p * w; den += w
    if prior is not None:
        wp = c["w_prior_confirmed"] if conf_names else c["w_prior"]
        num += prior * wp; den += wp
    return round(min(max(num / den, 0.01), 0.99), 3), detail, confirmed_name


# ---------------------------------------------------------------------------
# Fetch + cache (network; fetcher injectable)
# ---------------------------------------------------------------------------

def _default_get(url: str, timeout: int, accept: str):
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen
    req = Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace"), r.headers.get("Content-Type") or ""
    except HTTPError as e:
        return e.code, "", ""
    except (URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"GET {url} failed: {e}") from e


class Cache:
    """Parsed reads per (source, key), stored as small JSON. Never stores pages."""
    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self.data: dict = {}
        if self.path and self.path.exists():
            try:
                self.data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self.data = {}

    def get(self, key: str, max_age: float, now: float):
        e = self.data.get(key)
        if e and now - e["t"] <= max_age:
            return [Read(**r) for r in e["reads"]]
        return None

    def put(self, key: str, reads: list[Read], now: float):
        self.data[key] = {"t": now, "reads": [r.to_json() for r in reads]}

    def save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data))
            tmp.replace(self.path)
        except OSError:
            pass


def fetch_day(day: date, tz, cache_path: Path | None = None, ttl: float | None = None, c: dict | None = None,
              fetch: Callable = None, log: Callable[[str], None] | None = None, now: float | None = None) -> dict:
    """{"reads": {team: [Read]}, "status": {source: "ok N" | "cached N" | "stale N" | "failed: why"}, "games": n}.
    Never raises: a failing source just contributes nothing."""
    c = c or DEFAULTS
    fetch = fetch or _default_get
    now = time.time() if now is None else now
    ttl = c["ttl_seconds"] if ttl is None else ttl
    _log = log or (lambda m: None)
    cache = Cache(cache_path)
    out: dict[str, list[Read]] = {}
    status: dict[str, str] = {}
    games = []

    try:
        st, body, _ = fetch(f"{GC.NHL_BASE}/schedule/{day.isoformat()}", c["timeout"], "application/json")
        if st == 200:
            games = GC.games_on_local_date(json.loads(body), day, tz)
        else:
            _log(f"NHL schedule HTTP {st}")
    except Exception as e:  # noqa: BLE001
        _log(f"NHL schedule failed: {e}")
    teams = {t for g in games for t in g.teams}
    pairs = {(g.away, g.home) for g in games}
    dkey = day.isoformat()

    def run(source: str, key: str, fn):
        got = cache.get(f"{source}:{key}", ttl, now)
        if got is not None:
            status[source] = f"cached {len(got)}"; return got
        try:
            reads = fn()
            cache.put(f"{source}:{key}", reads, now)
            status[source] = f"ok {len(reads)}"; return reads
        except Exception as e:  # noqa: BLE001
            stale = cache.get(f"{source}:{key}", c["max_stale_seconds"], now)
            if stale is not None:
                status[source] = f"stale {len(stale)} ({type(e).__name__})"; return stale
            status[source] = f"failed: {type(e).__name__}: {e}"[:160]; return []

    def nhl():
        reads = []
        for g in games:
            if g.start.timestamp() - now > 3 * 3600:  # lineups are not posted yet
                continue
            st, body, _ = fetch(f"{GC.NHL_BASE}/gamecenter/{g.game_id}/boxscore", c["timeout"], "application/json")
            if st == 200:
                reads += reads_from_boxscore(json.loads(body))
        return reads

    def dfo():
        reads = []
        for d in (day,):
            st, body, _ = fetch(GC.DFO_URL.format(date=d.isoformat()), c["timeout"], "text/html")
            if st != 200:
                raise RuntimeError(f"HTTP {st}")
            reads += parse_dailyfaceoff(body)
        return reads

    def rw():
        pages = []
        for q in ("", "?date=tomorrow"):
            st, body, _ = fetch("https://www.rotowire.com/hockey/nhl-lineups.php" + q, c["timeout"], "text/html")
            if st != 200:
                raise RuntimeError(f"HTTP {st}")
            pages.append(parse_rotowire(body))
        return rotowire_reads_for_games(pages, pairs)

    for source, fn in (("nhl", nhl), ("dailyfaceoff", dfo), ("rotowire", rw)):
        for r in run(source, dkey, fn):
            if not teams or r.team in teams:
                out.setdefault(r.team, []).append(r)
    cache.save()
    return {"reads": out, "status": status, "games": len(games)}


def goalie_line(name: str, team: str, prior: float | None, p: float | None, detail: list[str], status: dict | None = None) -> str:
    pr = "n/a" if prior is None else f"{prior:.3f}"
    pf = "n/a" if p is None else f"{p:.3f}"
    return f"{name} ({team}) prior={pr} final={pf} | " + ("; ".join(detail) if detail else "no source names a goalie for this team")


def write_log(path: Path, lines: list[str]):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        with path.open("a", encoding="utf-8") as f:
            for ln in lines:
                f.write(f"{stamp} {ln}\n")
    except OSError:
        pass
