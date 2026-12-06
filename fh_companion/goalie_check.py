"""Starting-goalie check: an hour before each rostered goalie's game, confirm who is
actually starting and (lineup-only) swap the two G slots if needed.

The morning daily run schedules one-shot timers for those check times; it does not add a
fixed cron line. Writes go through espn_common.post_tx() and its lineup-only guard: no
adds, drops, claims, or IR moves.

Sources: NHL public API (api-web.nhle.com boxscore starter flags and TOI) when present,
with Daily Faceoff starting-goalies (Confirmed news only) as a fallback. A projected
name without a Confirmed flag is treated as unconfirmed.

Usage:
  python -m fh_companion.goalie_check schedule [--date YYYY-MM-DD] [--lead-minutes 60] [--dry-run | --arm]
  python -m fh_companion.goalie_check check    [--date YYYY-MM-DD] [--game-start ISO] [--dry-run | --apply]
  python -m fh_companion.goalie_check --help
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

G_SLOT, BENCH, IR = 5, 7, 8
SLOTNAME = {0: "C", 1: "LW", 2: "RW", 3: "F", 4: "D", 5: "G", 6: "UTIL", 7: "BN", 8: "IR"}
NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION"}
DEFAULT_TZ = "America/Detroit"
DEFAULT_LEAD = 60
LOCK_GRACE_SEC = 60  # same 1-minute lock buffer as set_lineups
NHL_BASE = "https://api-web.nhle.com/v1"
DFO_URL = "https://www.dailyfaceoff.com/starting-goalies/{date}"
HTTP_UA = "fantasy-hockey-companion/0.1 (starting-goalie-check)"
CONFIRMED_LABELS = {"confirmed"}
# ESPN abbrev -> NHL / Daily Faceoff tricodes (identity for everyone else).
ESPN_TO_NHL = {
    "TB": "TBL", "TBL": "TBL",
    "LA": "LAK", "LAK": "LAK",
    "SJ": "SJS", "SJS": "SJS",
    "NJ": "NJD", "NJD": "NJD",
    "UTAH": "UTA",
    "WAS": "WSH",
    "MON": "MTL",
    "CAL": "CGY",
    "NAS": "NSH",
    "CLS": "CBJ",
    "WIN": "WPG",
    "VEG": "VGK", "VGS": "VGK",
}

LIKELY_MARGIN = 1.25  # a projected (unconfirmed) starter must beat the goalie he replaces by 25%
STATUS_STARTING = "starting"
STATUS_NOT_STARTING = "not_starting"
STATUS_UNCONFIRMED = "unconfirmed"
STATUS_NO_GAME = "no_game"


def local_tz(name: str = DEFAULT_TZ) -> ZoneInfo:
    return ZoneInfo(name)


def normalize_team(abbrev: str | None) -> str:
    if not abbrev:
        return ""
    key = str(abbrev).strip().upper()
    return ESPN_TO_NHL.get(key, key)


def names_match(a: str | None, b: str | None) -> bool:
    """Match full names to abbreviated forms like 'A. Vasilevskiy' or 'Andrei Vasilevskiy'."""
    pa, pb = _name_parts(a), _name_parts(b)
    if not pa or not pb:
        return False
    if pa == pb:
        return True
    if pa[-1] != pb[-1]:
        return False
    fa, fb = pa[0], pb[0]
    return fa[0] == fb[0] and (fa.startswith(fb) or fb.startswith(fa) or len(fa) == 1 or len(fb) == 1)


def _name_parts(s: str | None) -> list[str]:
    if not s:
        return []
    text = unicodedata.normalize("NFKD", str(s))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace(".", " ").lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return [p for p in text.split() if p]


def parse_iso(ts: str) -> datetime:
    s = (ts or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Daily Faceoff dateGmt sometimes has milliseconds
    if "." in s and "+" in s[s.find("T"):]:
        head, tail = s.split(".", 1)
        off = tail[tail.find("+"):] if "+" in tail else tail[tail.find("-"):] if "-" in tail[1:] else "+00:00"
        if ":" in tail and ("+" in tail or tail.count("-") > 0):
            s = head + (tail[tail.find("+"):] if "+" in tail else tail[tail.rfind("-"):])
        else:
            s = head + off
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def to_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_day(dt: datetime, tz: ZoneInfo) -> date:
    return dt.astimezone(tz).date()


# ---------------------------------------------------------------------------
# Schedule / starter parsing (pure; fixtures in tests)
# ---------------------------------------------------------------------------

@dataclass
class NhlGame:
    game_id: int
    start: datetime
    away: str
    home: str
    state: str  # FUT/PRE/LIVE/OFF/FINAL/...

    @property
    def teams(self) -> set[str]:
        return {self.away, self.home}

    def label(self) -> str:
        return f"{self.away}@{self.home}"


def games_on_local_date(schedule_json: dict, day: date, tz: ZoneInfo) -> list[NhlGame]:
    """Pull games from an api-web.nhle.com /v1/schedule/{date} payload whose start falls on `day` in tz."""
    out: list[NhlGame] = []
    weeks = schedule_json.get("gameWeek") or []
    raw_games: list[dict] = []
    if weeks:
        for d in weeks:
            raw_games.extend(d.get("games") or [])
    raw_games.extend(schedule_json.get("games") or [])
    seen: set[int] = set()
    for g in raw_games:
        gid = g.get("id")
        start_s = g.get("startTimeUTC") or ""
        if not gid or not start_s:
            continue
        try:
            start = parse_iso(start_s)
        except ValueError:
            continue
        if local_day(start, tz) != day:
            continue
        if gid in seen:
            continue
        seen.add(gid)
        away = normalize_team((g.get("awayTeam") or {}).get("abbrev"))
        home = normalize_team((g.get("homeTeam") or {}).get("abbrev"))
        out.append(NhlGame(
            game_id=int(gid),
            start=start,
            away=away,
            home=home,
            state=str(g.get("gameState") or ""),
        ))
    out.sort(key=lambda x: (x.start, x.game_id))
    return out


@dataclass
class TeamStarter:
    """Confirmed or official starter for one team in one game, or empty if unknown."""
    team: str
    name: str | None = None
    nhl_id: int | None = None
    confirmed: bool = False
    source: str = ""
    others: list[str] = field(default_factory=list)  # other goalies listed (backups)


def starters_from_boxscore(box: dict) -> dict[str, TeamStarter]:
    """Read official starter flags / TOI from a gamecenter boxscore. Empty if not yet posted."""
    away = normalize_team((box.get("awayTeam") or {}).get("abbrev"))
    home = normalize_team((box.get("homeTeam") or {}).get("abbrev"))
    pbg = box.get("playerByGameStats") or {}
    out: dict[str, TeamStarter] = {}
    for team, side in ((away, "awayTeam"), (home, "homeTeam")):
        if not team:
            continue
        goalies = ((pbg.get(side) or {}).get("goalies")) or []
        if not goalies:
            continue
        confirmed_name = None
        confirmed_id = None
        backups: list[str] = []
        has_flag = any("starter" in (g or {}) for g in goalies)
        for g in goalies:
            name = _nhl_name(g)
            pid = g.get("playerId")
            toi = _toi_seconds(g.get("toi"))
            if has_flag:
                if g.get("starter") is True:
                    confirmed_name, confirmed_id = name, pid
                elif name:
                    backups.append(name)
            else:
                # Live/finished games sometimes omit the flag; TOI > 0 means they played.
                if toi and toi > 0 and confirmed_name is None:
                    confirmed_name, confirmed_id = name, pid
                elif name:
                    backups.append(name)
        if confirmed_name:
            out[team] = TeamStarter(
                team=team, name=confirmed_name, nhl_id=int(confirmed_id) if confirmed_id else None,
                confirmed=True, source="nhl-boxscore", others=backups,
            )
    return out


def _nhl_name(g: dict) -> str | None:
    name = g.get("name")
    if isinstance(name, dict):
        return name.get("default") or next((v for v in name.values() if v), None)
    first = g.get("firstName")
    last = g.get("lastName")
    def _part(v):
        return v.get("default") if isinstance(v, dict) else v
    if first or last:
        return " ".join(p for p in (_part(first), _part(last)) if p)
    return str(name) if name else None


def _toi_seconds(toi: str | None) -> int:
    if not toi or not isinstance(toi, str) or ":" not in toi:
        return 0
    try:
        parts = toi.split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return 0
    return 0


def starters_from_dailyfaceoff(rows: list[dict], confirmed_only: bool = True) -> dict[str, TeamStarter]:
    """Parse Daily Faceoff __NEXT_DATA__ pageProps.data rows. Only 'Confirmed' news counts."""
    out: dict[str, TeamStarter] = {}
    for row in rows or []:
        for side in ("home", "away"):
            team = normalize_team(row.get(f"{side}TeamAbbreviation"))
            name = row.get(f"{side}GoalieName")
            strength = row.get(f"{side}NewsStrengthName") or ""
            confirmed = str(strength).strip().lower() in CONFIRMED_LABELS
            if not team:
                continue
            if confirmed_only and not confirmed:
                continue
            if not name:
                continue
            out[team] = TeamStarter(
                team=team, name=str(name), confirmed=confirmed,
                source="dailyfaceoff", others=[],
            )
    return out


def parse_dailyfaceoff_html(html: str) -> list[dict]:
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []
    rows = (((data.get("props") or {}).get("pageProps") or {}).get("data")) or []
    return rows if isinstance(rows, list) else []


def filter_starters_for_games(starters: dict[str, TeamStarter], games: list[NhlGame]) -> dict[str, TeamStarter]:
    """Keep starter info only for teams that actually play in `games` (avoids prior-day bleed)."""
    teams = {t for g in games for t in g.teams}
    return {k: v for k, v in (starters or {}).items() if k in teams}


def merge_starters(*maps: dict[str, TeamStarter]) -> dict[str, TeamStarter]:
    """Earlier maps win when they have a confirmed starter."""
    out: dict[str, TeamStarter] = {}
    for m in maps:
        for team, st in (m or {}).items():
            cur = out.get(team)
            if cur and cur.confirmed:
                continue
            if st.confirmed or cur is None:
                out[team] = st
    return out


# ---------------------------------------------------------------------------
# Classification and swap plan (pure)
# ---------------------------------------------------------------------------

@dataclass
class GoalieState:
    id: int
    name: str
    slot: int
    team: str
    status: str
    source: str = ""
    official_starter: str | None = None
    game: NhlGame | None = None
    locked: bool = False
    unavailable: bool = False
    value: float | None = None      # per-start lineup value (set_lineups.value), when known
    start_prob: float | None = None  # chance of starting when unconfirmed (stats prior blended with web sources)
    web_likely: bool = False         # a web source projects him (not confirmed) as the starter

    @property
    def ev(self) -> float | None:
        """Expected points today: 0 if not playing, value if confirmed, value x start_prob if unconfirmed."""
        if self.value is None:
            return None
        if self.unavailable or self.status in (STATUS_NOT_STARTING, STATUS_NO_GAME):
            return 0.0
        if self.status == STATUS_STARTING:
            return self.value
        return self.value * (self.start_prob if self.start_prob is not None else 1.0)

    @property
    def game_start(self) -> datetime | None:
        return self.game.start if self.game else None


@dataclass
class Move:
    player_id: int
    name: str
    from_slot: int
    to_slot: int

    def describe(self) -> str:
        return f"{self.name} {SLOTNAME.get(self.from_slot, self.from_slot)}->{SLOTNAME.get(self.to_slot, self.to_slot)}"


@dataclass
class Plan:
    moves: list[Move]
    notes: list[str]
    notify_reasons: list[str]


def classify_goalie(
    player: dict,
    game: NhlGame | None,
    team_starter: TeamStarter | None,
    now: datetime,
    lock_grace_sec: int = LOCK_GRACE_SEC,
) -> GoalieState:
    """player keys: id, name, slot, team (any abbrev), inj, injured."""
    team = normalize_team(player.get("team") or player.get("abbrev") or "")
    inj = player.get("inj") or player.get("injuryStatus") or "ACTIVE"
    unavailable = inj in NO_START or bool(player.get("injured"))
    locked = False
    official = team_starter.name if team_starter and team_starter.confirmed else None
    source = team_starter.source if team_starter and team_starter.confirmed else ""
    if game is None:
        status = STATUS_NO_GAME
    else:
        locked = game.start.timestamp() <= now.timestamp() + lock_grace_sec
        if official:
            status = STATUS_STARTING if names_match(player.get("name"), official) else STATUS_NOT_STARTING
        else:
            status = STATUS_UNCONFIRMED
    return GoalieState(
        id=int(player["id"]),
        name=player.get("name") or "",
        slot=int(player.get("slot") or BENCH),
        team=team,
        status=status,
        source=source,
        official_starter=official,
        game=game,
        locked=locked,
        unavailable=unavailable,
    )


def plan_swaps(
    goalies: list[GoalieState],
    g_slots: int = 2,
    window_starts: Iterable[datetime] | None = None,
) -> Plan:
    """1-for-1 G <-> bench swaps: start confirmed starters when a G slot can be freed.

    Never moves a locked player (game already started) or anyone in IR. Never benches a
    confirmed starter to make room. If no confirmed starter is available to come in, leave
    the current G slots alone. When values are known (GoalieState.value), an unconfirmed
    goalie in a G slot is only benched if the confirmed starter's points beat his expected
    points (value x start probability), and the lowest expected value is benched first.
    """
    notes: list[str] = []
    notify: list[str] = []
    window = _start_set(window_starts)

    def in_window(g: GoalieState) -> bool:
        if not window:
            return g.game is not None
        return g.game_start is not None and _close_to_any(g.game_start, window)

    for g in goalies:
        notes.append(_describe_state(g))
        if in_window(g) and g.status == STATUS_UNCONFIRMED:
            when = g.game_start.astimezone(local_tz()).strftime("%Y-%m-%d %H:%M %Z") if g.game_start else "?"
            notify.append(f"{g.name} ({g.team}) start is unconfirmed at check time ({when})")

    in_g = [g for g in goalies if g.slot == G_SLOT]
    non_g = [g for g in goalies if g.slot != G_SLOT and g.slot != IR]
    evictable = [g for g in in_g if not g.locked and not (g.status == STATUS_STARTING and not g.unavailable)]
    candidates = [g for g in non_g if g.status == STATUS_STARTING and not g.unavailable and not g.locked]
    # A bench goalie the web projects as the starter (e.g. the backup on a back-to-back) may also come in,
    # but only when his expected points clearly beat the goalie he replaces (LIKELY_MARGIN).
    likely = [g for g in non_g if g.web_likely and g.status == STATUS_UNCONFIRMED and not g.unavailable and not g.locked
              and g.ev is not None]
    candidates += likely
    use_ev = all(g.ev is not None for g in evictable + candidates) and bool(evictable + candidates)
    if use_ev:
        evictable.sort(key=lambda g: (g.ev, _evict_key(g)))
        candidates.sort(key=lambda g: (-g.ev, g.name, g.id))
    else:
        evictable.sort(key=_evict_key)
        candidates.sort(key=lambda g: (g.name, g.id))

    # Only evict when a confirmed starter can take the slot (1-for-1).
    n = min(len(evictable), len(candidates), max(0, g_slots))
    moves: list[Move] = []
    if not candidates and evictable:
        notes.append("no confirmed starter on the bench to swap in; leaving G slots unchanged")
    for i in range(n):
        out_p, in_p = evictable[i], candidates[i]
        margin = LIKELY_MARGIN if in_p.status != STATUS_STARTING else 1.0
        if use_ev and in_p.ev <= out_p.ev * margin:
            notes.append(f"keep {out_p.name} (expected {out_p.ev:.2f}) over {in_p.name} "
                         f"({'confirmed' if in_p.status == STATUS_STARTING else 'projected'}, {in_p.ev:.2f})")
            continue
        moves.append(Move(out_p.id, out_p.name, out_p.slot, BENCH))
        moves.append(Move(in_p.id, in_p.name, in_p.slot, G_SLOT))
        notify.append(
            f"Start {in_p.name} ({in_p.team}, "
            f"{('confirmed' + (f' via {in_p.source}' if in_p.source else '')) if in_p.status == STATUS_STARTING else 'projected by web sources'}); "
            f"bench {out_p.name} ({out_p.team}, {out_p.status})"
        )
        notes.append(f"swap: {out_p.name} G->BN, {in_p.name} {SLOTNAME.get(in_p.slot, in_p.slot)}->G")

    if not moves:
        notes.append("no lineup moves")
    return Plan(moves=moves, notes=notes, notify_reasons=notify)


def _evict_key(g: GoalieState) -> tuple:
    if g.unavailable:
        rank = 0
    else:
        rank = {STATUS_NOT_STARTING: 1, STATUS_NO_GAME: 2, STATUS_UNCONFIRMED: 3}.get(g.status, 5)
    return (rank, g.name, g.id)


def _describe_state(g: GoalieState) -> str:
    bits = [g.name, g.team or "?", SLOTNAME.get(g.slot, str(g.slot)), g.status]
    if g.official_starter and g.status == STATUS_NOT_STARTING:
        bits.append(f"starter={g.official_starter}")
    if g.source:
        bits.append(g.source)
    if g.game:
        bits.append(g.game.label())
        bits.append(to_utc_iso(g.game.start))
    if g.locked:
        bits.append("locked")
    if g.unavailable:
        bits.append("unavailable")
    return " ".join(str(b) for b in bits)


def _start_set(window_starts: Iterable[datetime] | None) -> list[datetime]:
    if not window_starts:
        return []
    return [s if s.tzinfo else s.replace(tzinfo=timezone.utc) for s in window_starts]


def _close_to_any(ts: datetime, windows: list[datetime], tol_sec: int = 60) -> bool:
    t = ts.timestamp()
    return any(abs(t - w.timestamp()) <= tol_sec for w in windows)


def group_check_times(
    goalies: list[GoalieState],
    lead: timedelta,
    now: datetime,
) -> list[dict]:
    """Group rostered goalies by game start; one check at start-lead for each distinct start.

    Groups whose check time is still before puck drop are included, even if the check
    time itself is already past (the caller can run those immediately).
    """
    groups: dict[int, dict] = {}
    for g in goalies:
        if not g.game or g.slot == IR:
            continue
        key = int(g.game.start.timestamp())
        rec = groups.get(key)
        if rec is None:
            rec = {
                "game_start": g.game.start,
                "check_at": g.game.start - lead,
                "goalies": [],
                "games": [],
            }
            groups[key] = rec
        rec["goalies"].append(g)
        if g.game not in rec["games"]:
            rec["games"].append(g.game)
    out = []
    for rec in sorted(groups.values(), key=lambda r: r["game_start"]):
        # Skip games that have already started / locked; a late check cannot start them.
        if rec["game_start"].timestamp() <= now.timestamp() + LOCK_GRACE_SEC:
            rec["skipped"] = "game already started"
        else:
            rec["skipped"] = ""
        out.append(rec)
    return out


GOALIE_PREFIX = "fh-goalie-check-"


def timer_unit_name(check_at: datetime, tz: ZoneInfo, prefix: str = GOALIE_PREFIX) -> str:
    local = check_at.astimezone(tz)
    return f"{prefix}{local.strftime('%Y%m%d-%H%M')}"


def calendar_spec(check_at: datetime, tz: ZoneInfo) -> str:
    local = check_at.astimezone(tz)
    return f"{local.strftime('%Y-%m-%d %H:%M:%S')} {tz.key}"


def lineup_payload(team_id: int, scoring_period: int, moves: list[Move], tx_type: str = "ROSTER") -> dict:
    items = [
        {
            "playerId": m.player_id,
            "type": "LINEUP",
            "fromLineupSlotId": m.from_slot,
            "toLineupSlotId": m.to_slot,
        }
        for m in moves
    ]
    # Bench first so a G slot is free before someone moves in.
    items.sort(key=lambda it: 0 if it["toLineupSlotId"] == BENCH else 1)
    return {
        "isLeagueManager": False,
        "teamId": team_id,
        "type": tx_type,
        "scoringPeriodId": scoring_period,
        "executionType": "EXECUTE",
        "items": items,
    }


# ---------------------------------------------------------------------------
# HTTP helpers (network; tests inject fetchers)
# ---------------------------------------------------------------------------

def http_get(url: str, timeout: int = 30, accept: str = "*/*") -> tuple[int, str, str]:
    req = Request(url, headers={"User-Agent": HTTP_UA, "Accept": accept})
    try:
        with urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            return r.status, body, r.headers.get("Content-Type") or ""
    except HTTPError as e:
        return e.code, (e.read() or b"").decode("utf-8", "replace"), ""
    except (URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"GET {url} failed: {e}") from e


def fetch_nhl_schedule(day: date, fetcher=http_get) -> dict:
    status, body, _ = fetcher(f"{NHL_BASE}/schedule/{day.isoformat()}", 30, "application/json")
    if status != 200:
        raise RuntimeError(f"NHL schedule HTTP {status}")
    return json.loads(body)


def fetch_nhl_boxscore(game_id: int, fetcher=http_get) -> dict:
    status, body, _ = fetcher(f"{NHL_BASE}/gamecenter/{game_id}/boxscore", 30, "application/json")
    if status != 200:
        raise RuntimeError(f"NHL boxscore {game_id} HTTP {status}")
    return json.loads(body)


def fetch_dailyfaceoff_rows(day: date, fetcher=http_get) -> list[dict]:
    status, body, _ = fetcher(DFO_URL.format(date=day.isoformat()), 30, "text/html")
    if status != 200:
        raise RuntimeError(f"Daily Faceoff HTTP {status}")
    return parse_dailyfaceoff_html(body)


def collect_starters(
    games: list[NhlGame],
    day: date,
    fetcher=http_get,
    log: Callable[[str], None] | None = None,
) -> dict[str, TeamStarter]:
    def _log(msg: str) -> None:
        if log:
            log(msg)

    nhl: dict[str, TeamStarter] = {}
    for g in games:
        try:
            box = fetch_nhl_boxscore(g.game_id, fetcher=fetcher)
            part = starters_from_boxscore(box)
            nhl.update(part)
            if part:
                _log(f"NHL boxscore {g.game_id} {g.label()}: " +
                     ", ".join(f"{t}={s.name}" for t, s in part.items()))
        except Exception as e:  # noqa: BLE001
            _log(f"NHL boxscore {g.game_id} {g.label()} failed: {e}")

    dfo: dict[str, TeamStarter] = {}
    # The ET date and, if needed, the adjacent UTC date (late games).
    days = [day, day - timedelta(days=1), day + timedelta(days=1)]
    seen_days: set[date] = set()
    for d in days:
        if d in seen_days:
            continue
        seen_days.add(d)
        try:
            rows = fetch_dailyfaceoff_rows(d, fetcher=fetcher)
            part = starters_from_dailyfaceoff(rows, confirmed_only=True)
            part = filter_starters_for_games(part, games)
            for team, st in part.items():
                dfo.setdefault(team, st)
            _log(f"Daily Faceoff {d}: {len(part)} confirmed starters for today's games")
        except Exception as e:  # noqa: BLE001
            _log(f"Daily Faceoff {d} failed: {e}")

    return merge_starters(nhl, dfo)


# ---------------------------------------------------------------------------
# ESPN read side and timer arming
# ---------------------------------------------------------------------------

def _ensure_user_systemd_env() -> None:
    """Cron has no XDG_RUNTIME_DIR; linger-enabled user systemd still needs it to arm timers."""
    uid = os.getuid()
    runtime = f"/run/user/{uid}"
    os.environ.setdefault("XDG_RUNTIME_DIR", runtime)
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")


def arm_systemd_timers(
    entries: list[dict],
    argv: list[str],
    tz: ZoneInfo,
    dry_run: bool = True,
    log: Callable[[str], None] | None = None,
    workdir: str | None = None,
    prefix: str = GOALIE_PREFIX,
    what: str = "starting goalie check",
) -> list[str]:
    """Arm one-shot `systemd-run --user` timers. Returns unit names (or would-be names)."""
    def _log(msg: str) -> None:
        if log:
            log(msg)

    _ensure_user_systemd_env()
    units = []
    for rec in entries:
        if rec.get("skipped"):
            _log(f"skip {to_utc_iso(rec['game_start'])}: {rec['skipped']}")
            continue
        check_at = rec["check_at"]
        unit = timer_unit_name(check_at, tz, prefix)
        cal = calendar_spec(check_at, tz)
        start_iso = to_utc_iso(rec["game_start"])
        units.append(unit)
        cmd = [
            "systemd-run", "--user",
            f"--unit={unit}",
            f"--description=Fantasy hockey {what} {check_at.astimezone(tz).strftime('%Y-%m-%d %H:%M %Z')}",
            f"--on-calendar={cal}",
            "--timer-property=Persistent=true",
            "--timer-property=AccuracySec=30s",
            "--collect",
            "--property=Environment=PYTHONUNBUFFERED=1",
        ]
        if workdir:
            cmd.append(f"--working-directory={workdir}")
        cmd.extend([*argv, "--game-start", start_iso])
        _log(("DRY " if dry_run else "") + "arm " + " ".join(shlex.quote(c) for c in cmd))
        if dry_run:
            continue
        # Replace a leftover unit with the same name (re-run of the morning job).
        subprocess.run(["systemctl", "--user", "stop", f"{unit}.timer", f"{unit}.service", unit],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"systemd-run failed for {unit}: {(p.stderr or p.stdout).strip()}")
        _log((p.stdout or "").strip() or f"armed {unit} at {cal}")
    return units


def stop_goalie_timers(
    log: Callable[[str], None] | None = None,
    day: date | None = None,
    tz: ZoneInfo | None = None,
    base: str = GOALIE_PREFIX,
) -> None:
    """Stop leftover fh-goalie-check-* (or `base`*) user timers for `day` only (do not clear later days)."""
    _ensure_user_systemd_env()
    prefix = base
    if day is not None:
        prefix = f"{base}{day.strftime('%Y%m%d')}-"
    p = subprocess.run(["systemctl", "--user", "list-units", "--all", "--no-legend", f"{base}*"],
                       capture_output=True, text=True)
    if p.returncode != 0:
        return
    names = []
    for line in (p.stdout or "").splitlines():
        parts = line.split()
        if parts and parts[0].startswith(prefix):
            names.append(parts[0])
    if not names:
        return
    if log:
        log("stop leftover " + ", ".join(names))
    subprocess.run(["systemctl", "--user", "stop", *names],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def list_goalie_timers(base: str = GOALIE_PREFIX) -> str:
    _ensure_user_systemd_env()
    p = subprocess.run(
        ["systemctl", "--user", "list-timers", "--all", "--no-pager", f"{base}*"],
        capture_output=True, text=True,
    )
    return (p.stdout or p.stderr or "").strip()


def notify(title: str, message: str, cmd: str | None, dry_run: bool, log: Callable[[str], None]) -> None:
    if not title and not message:
        return
    log(f"notify: {title}: {message}")
    if dry_run:
        log(f"notify dry-run command: {cmd or '(none)'}")
        return
    if not cmd:
        return
    try:
        subprocess.run(shlex.split(cmd) + [title, message], timeout=40, check=False)
    except Exception as e:  # noqa: BLE001
        log(f"notify failed: {e}")


# ---------------------------------------------------------------------------
# CLI / live wiring
# ---------------------------------------------------------------------------

def _log_to(path: Path | None):
    def write(msg: str) -> None:
        ts = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        line = f"{ts} {msg}"
        print(line, flush=True)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    return write


def _data_paths():
    from .config import CFG
    log_dir = Path(CFG["log_dir"]) if CFG.get("log_dir") else (CFG["data_dir"] / "logs")
    return CFG, log_dir


def _roster_goalies(sess, spid: int | None = None) -> tuple[list[dict], dict, int, int]:
    """Return (goalies, schedule-by-proId, latest, team_id) from ESPN (read-only)."""
    from .config import CFG
    from .espn_common import TEAM, league, pro_schedule
    from . import lineup_opt

    boot = league(sess, ["mStatus"])
    latest = int(boot["status"]["latestScoringPeriod"])
    if not spid:
        spid = latest
    j = league(sess, ["mRoster", "mStatus"], scoringPeriodId=spid, _=int(time.time() * 1000))
    team_id = TEAM
    t = next(x for x in j["teams"] if x["id"] == team_id)
    sched_raw = pro_schedule(sess)
    by_pro = {}
    for pt in sched_raw["settings"]["proTeams"]:
        by_pro[int(pt["id"])] = {
            "abbrev": pt.get("abbrev") or "",
            "games": {str(sp): [g["date"] for g in gs]
                      for sp, gs in (pt.get("proGamesByScoringPeriod") or {}).items()},
        }
    goalies = []
    for e in t["roster"]["entries"]:
        p = e["playerPoolEntry"]["player"]
        rec = {
            "id": e["playerId"],
            "slot": e["lineupSlotId"],
            "name": p["fullName"],
            "elig": p.get("eligibleSlots") or [],
            "pro": p.get("proTeamId"),
            "inj": p.get("injuryStatus"),
            "injured": bool(p.get("injured")),
            "team": by_pro.get(int(p.get("proTeamId") or 0), {}).get("abbrev") or "",
        }
        if lineup_opt.is_goalie(rec):
            goalies.append(rec)
    return goalies, by_pro, latest, team_id


def _g_slot_count(sess) -> int:
    from .config import CFG
    from .espn_common import league
    try:
        j = league(sess, ["mSettings"])
        c = {int(k): v for k, v in j["settings"]["rosterSettings"]["lineupSlotCounts"].items()}
        if c.get(G_SLOT):
            return int(c[G_SLOT])
    except Exception:
        pass
    slots = CFG.get("lineup_slots") or {}
    return int(slots.get(G_SLOT, slots.get("5", 2)))


def build_states(
    goalies: list[dict],
    games: list[NhlGame],
    starters: dict[str, TeamStarter],
    now: datetime,
) -> list[GoalieState]:
    by_team: dict[str, list[NhlGame]] = {}
    for g in games:
        by_team.setdefault(g.away, []).append(g)
        by_team.setdefault(g.home, []).append(g)
    states = []
    for p in goalies:
        team = normalize_team(p.get("team"))
        pgames = by_team.get(team) or []
        game = pgames[0] if pgames else None
        if len(pgames) > 1:
            # Prefer a not-yet-locked game if a team somehow has two (rare).
            upcoming = [x for x in pgames if x.start.timestamp() > now.timestamp()]
            game = upcoming[0] if upcoming else pgames[0]
        st = starters.get(team) if game else None
        states.append(classify_goalie(p, game, st, now))
    return states


def _format_groups(groups: list[dict], tz: ZoneInfo, dry: bool) -> list[str]:
    lines = []
    for rec in groups:
        check = rec["check_at"].astimezone(tz)
        start = rec["game_start"].astimezone(tz)
        names = ", ".join(f"{g.name} ({g.team})" for g in rec["goalies"])
        games = ", ".join(g.label() for g in rec["games"])
        skip = f"  SKIP {rec['skipped']}" if rec.get("skipped") else ""
        unit = timer_unit_name(rec["check_at"], tz)
        prefix = "WOULD ARM" if dry else "ARM"
        if rec.get("skipped"):
            prefix = "SKIP"
        lines.append(
            f"{prefix} {unit}  check {check.strftime('%Y-%m-%d %H:%M %Z')}  "
            f"puck {start.strftime('%Y-%m-%d %H:%M %Z')}  {games}  {names}{skip}"
        )
    if not groups:
        lines.append("no rostered goalie games to check on this date")
    return lines


def _reinvoke_argv() -> list[str]:
    """Command used by a systemd timer to run a check. Override in a standalone kit copy."""
    return [sys.executable, "-m", "fh_companion.goalie_check"]


def _workdir() -> str:
    try:
        from .config import ROOT
        return str(ROOT)
    except Exception:
        return os.getcwd()


def run_schedule(args, log) -> int:
    from .espn_common import session

    tz = local_tz(args.tz)
    day = date.fromisoformat(args.date) if args.date else datetime.now(tz).date()
    lead = timedelta(minutes=int(args.lead_minutes))
    now = datetime.now(tz)
    dry = not args.arm
    log(f"schedule date={day} tz={tz.key} lead={int(lead.total_seconds()//60)}m dry={dry}")

    sess = session()
    # Use the scoring period that matches `day` for IR/slot context; latest is fine for "who is rostered".
    goalies, _by_pro, latest, _team = _roster_goalies(sess, None)
    log(f"rostered goalies ({len(goalies)}, team {_team}): " + ", ".join(
        f"{g['name']} {g['team']} {SLOTNAME.get(g['slot'], g['slot'])}" for g in goalies
    ))
    try:
        raw = fetch_nhl_schedule(day)
        games = games_on_local_date(raw, day, tz)
    except Exception as e:  # noqa: BLE001
        log(f"NHL schedule failed: {e}")
        return 1
    log(f"NHL games on {day}: " + ", ".join(f"{g.label()} {to_utc_iso(g.start)}" for g in games) or "none")
    states = build_states(goalies, games, {}, now)
    groups = group_check_times(states, lead, now)
    for line in _format_groups(groups, tz, dry):
        log(line)
    if dry:
        return 0
    # Arm remaining (not already started) checks. Immediate checks (check_at <= now < start) run now.
    immediate = [g for g in groups if not g.get("skipped") and g["check_at"] <= now]
    later = [g for g in groups if not g.get("skipped") and g["check_at"] > now]
    stop_goalie_timers(log=log, day=day, tz=tz)
    root_args = _reinvoke_argv() + ["--tz", tz.key, "check", "--apply"]
    if getattr(args, "notify_cmd", None):
        root_args += ["--notify-cmd", args.notify_cmd]
    if immediate:
        for rec in immediate:
            log(f"check time already passed but game has not started; running now for {to_utc_iso(rec['game_start'])}")
            rc = run_check(_check_args_from(args, game_start=to_utc_iso(rec["game_start"]), apply=True), log)
            if rc != 0:
                log(f"immediate check exited {rc}")
    if later:
        arm_systemd_timers(later, root_args, tz, dry_run=False, log=log, workdir=_workdir())
    log("timers now:\n" + (list_goalie_timers() or "(none)"))
    return 0


def _check_args_from(args, game_start: str, apply: bool):
    return argparse.Namespace(
        date=args.date, game_start=game_start, apply=apply, dry_run=not apply,
        tz=args.tz, notify_cmd=getattr(args, "notify_cmd", None),
        lead_minutes=getattr(args, "lead_minutes", DEFAULT_LEAD),
    )


def run_check(args, log) -> int:
    from .config import CFG
    from .espn_common import session, post_tx, GuardRefused, CookiesExpired

    tz = local_tz(args.tz)
    day = date.fromisoformat(args.date) if args.date else datetime.now(tz).date()
    now = datetime.now(tz)
    apply = bool(args.apply)
    dry = not apply
    window: list[datetime] = []
    if args.game_start:
        window = [parse_iso(args.game_start)]
        # The local date of the game start is the scoring-period date, even after midnight UTC.
        day = local_day(window[0], tz)
    if apply and day != datetime.now(tz).date():
        log(f"refusing to apply: {day} is not today in {tz.key}; dry-run only")
        apply = False
        dry = True
    log(f"check date={day} tz={tz.key} window={args.game_start or 'all today'} dry={dry}")

    try:
        sess = session()
        goalies, _by, latest, team_id = _roster_goalies(sess, None)
        g_count = _g_slot_count(sess)
    except CookiesExpired:
        log("ESPN cookies expired")
        return 2
    log(f"latest scoring period {latest}; G slots={g_count}")
    log("rostered goalies: " + ", ".join(
        f"{g['name']} {g['team']} {SLOTNAME.get(g['slot'], g['slot'])} inj={g.get('inj')}" for g in goalies
    ))

    try:
        raw = fetch_nhl_schedule(day)
        games = games_on_local_date(raw, day, tz)
    except Exception as e:  # noqa: BLE001
        log(f"NHL schedule failed: {e}")
        notify("Fantasy hockey: starting goalie check failed",
               f"Could not load the NHL schedule for {day}: {e}",
               args.notify_cmd, dry, log)
        return 1
    if window:
        games = [g for g in games if _close_to_any(g.start, window, tol_sec=120)] or games
        # Still classify all of today's games so we know who already started / is confirmed later.
        all_games = games_on_local_date(raw, day, tz)
    else:
        all_games = games

    try:
        starters = collect_starters(all_games, day, log=log)
    except Exception as e:  # noqa: BLE001
        log(f"starter lookup failed: {e}")
        starters = {}
    states = build_states(goalies, all_games, starters, now)
    _attach_values(sess, states, latest, log)
    _attach_web(states, day, tz, log)
    plan = plan_swaps(states, g_slots=g_count, window_starts=window or None)
    for n in plan.notes:
        log("  " + n)
    if plan.moves:
        log("moves: " + "; ".join(m.describe() for m in plan.moves))
    else:
        log("moves: none")

    posted = False
    if plan.moves and apply:
        payload = lineup_payload(team_id, latest, plan.moves, tx_type="ROSTER")
        roster_slots = {g.id: g.slot for g in states}
        # Include non-goalies? Guard only needs the players being moved, but it checks pid in roster_slots.
        # Rebuild from a fresh roster dict that includes everyone we might touch (goalies only here).
        # post_tx requires pid in roster_slots; our moves are only goalies. Also pass current slots
        # for those players. Refresh slots in case they drifted:
        try:
            fresh, _, latest2, _ = _roster_goalies(sess, latest)
            roster_slots = {p["id"]: p["slot"] for p in fresh}
            # Update from_slot on payload items to the live slots.
            live = {p["id"]: p["slot"] for p in fresh}
            for it in payload["items"]:
                if it["playerId"] in live:
                    it["fromLineupSlotId"] = live[it["playerId"]]
            payload["scoringPeriodId"] = latest2
            r = post_tx(sess, payload, roster_slots)
            log(f"POST lineup {r['status']}")
            if r["status"] not in (200, 201):
                log(f"POST body {r.get('body') or ''}")
                notify("Fantasy hockey: starting goalie swap failed",
                       f"ESPN returned HTTP {r['status']} while setting G slots. " +
                       "; ".join(m.describe() for m in plan.moves),
                       args.notify_cmd, dry, log)
                return 1
            posted = True
        except GuardRefused as e:
            log(str(e))
            notify("Fantasy hockey: starting goalie swap refused",
                   str(e), args.notify_cmd, dry, log)
            return 3
        except CookiesExpired:
            log("ESPN cookies expired")
            return 2
    elif plan.moves and dry:
        log("dry-run: not posting " + "; ".join(m.describe() for m in plan.moves))

    # Notify only when a swap was made, or a windowed goalie's start is unconfirmed.
    # In dry-run, print what would be sent but do not invoke the notifier.
    reasons = []
    if posted:
        reasons = list(plan.notify_reasons)
    elif not apply:
        reasons = list(plan.notify_reasons)
    else:
        reasons = [r for r in plan.notify_reasons if "unconfirmed" in r.lower()]
        # If we posted, we already included swap reasons in `posted` branch.
    if posted or (reasons and any("unconfirmed" in r.lower() for r in reasons)) or (not apply and reasons):
        if apply and posted:
            title = "Fantasy hockey: starting goalie swap"
            msg = " ".join(r for r in plan.notify_reasons)
            notify(title, msg, args.notify_cmd, dry_run=False, log=log)
        elif apply and any("unconfirmed" in r.lower() for r in plan.notify_reasons):
            title = "Fantasy hockey: starting goalie unconfirmed"
            msg = " ".join(r for r in plan.notify_reasons if "unconfirmed" in r.lower())
            notify(title, msg, args.notify_cmd, dry_run=False, log=log)
        elif not apply and reasons:
            title = "Fantasy hockey: starting goalie check"
            notify(title, " ".join(reasons), args.notify_cmd, dry_run=True, log=log)
    return 0


def _attach_values(sess, states: list[GoalieState], spid: int, log) -> None:
    """Fill value / start_prob from the lineup model (read-only). On any error keep the old rules."""
    try:
        from . import set_lineups as SL
        players = {p["id"]: p for p in SL.roster(sess, spid)["players"]}
        sched = SL.schedule(sess)
        for g in states:
            p = players.get(g.id)
            if not p:
                continue
            v, info = SL.value(p)
            g.value = v
            g.start_prob = SL.goalie_prior_p(p, spid, sched, {g.id: info})
        log("goalie values: " + ", ".join(f"{g.name} v={g.value} p={g.start_prob} ev={g.ev if g.ev is None else round(g.ev, 2)}" for g in states))
    except Exception as e:  # noqa: BLE001
        for g in states:
            g.value = g.start_prob = None
        log(f"goalie values unavailable ({type(e).__name__}: {e}); using status-only swap rules")


def _attach_web(states: list[GoalieState], day: date, tz: ZoneInfo, log) -> None:
    """Refresh the public web goalie-start sources (no cache reuse) and fold them into each goalie's start
    probability and status. Fails soft: on any error the existing statuses and probabilities stand."""
    try:
        from . import goalie_sources as GS
        data = GS.fetch_day(day, tz, cache_path=_data_paths()[1] / "goalie_sources_cache.json", ttl=0, log=log)
        lines = ["pre-game refresh sources: " + ", ".join(f"{k}={v}" for k, v in data["status"].items())]
        for g in states:
            if not g.game:
                continue
            reads = data["reads"].get(g.team) or []
            prior = g.start_prob
            p, detail, confirmed = GS.blend(g.name, prior, reads)
            if p is not None and prior is not None:
                g.start_prob = p
            if confirmed and g.status == STATUS_UNCONFIRMED:
                same = names_match(g.name, confirmed)
                g.status = STATUS_STARTING if same else STATUS_NOT_STARTING
                g.official_starter = confirmed
                g.source = "web"
            elif g.status == STATUS_UNCONFIRMED and p is not None and p >= 0.7 and any(
                    r.status == GS.LIKELY and names_match(g.name, r.name) for r in reads):
                g.web_likely = True
            lines.append(GS.goalie_line(g.name, g.team, prior, p, detail) + f" -> status={g.status}{' web_likely' if g.web_likely else ''}")
        for ln in lines:
            log("goalie sources: " + ln)
        GS.write_log(_data_paths()[1] / f"goalie_sources_{datetime.now().astimezone():%Y%m%d}.log", lines)
    except Exception as e:  # noqa: BLE001
        log(f"web goalie sources unavailable ({type(e).__name__}: {e}); using existing rules")


def latest_spid_bootstrap(sess) -> int:
    from .espn_common import league
    j = league(sess, ["mStatus"])
    return int(j["status"]["latestScoringPeriod"])


def build_parser() -> argparse.ArgumentParser:
    notify_default = os.environ.get("FH_GOALIE_NOTIFY_CMD") or ""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--tz", default=DEFAULT_TZ, help="Timezone for 'today' and timer calendar (default America/Detroit)")
    common.add_argument("--lead-minutes", type=int, default=DEFAULT_LEAD, help="Minutes before puck drop to run the check")
    common.add_argument("--notify-cmd", default=notify_default,
                        help="Command that takes title and message args (or set FH_GOALIE_NOTIFY_CMD)")
    p = argparse.ArgumentParser(
        prog="python -m fh_companion.goalie_check",
        description="Schedule or run a starting-goalie lineup check (lineup moves only).",
        parents=[common],
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("schedule", parents=[common],
                        help="Compute (and optionally arm) one-shot checks for the day's goalie games")
    ps.add_argument("--date", default="", help="Local date YYYY-MM-DD (default: today in --tz)")
    g = ps.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True, help="Print timers; do not arm (default)")
    g.add_argument("--arm", action="store_true", help="Arm systemd-run --user timers (and run any that are already due)")
    ps.set_defaults(func=run_schedule)

    pc = sub.add_parser("check", parents=[common],
                        help="Look up confirmed starters and optionally swap G slots")
    pc.add_argument("--date", default="", help="Local date YYYY-MM-DD (default: today in --tz)")
    pc.add_argument("--game-start", default="", help="Only decide the group whose game starts at this UTC/ISO time")
    cg = pc.add_mutually_exclusive_group()
    cg.add_argument("--dry-run", action="store_true", default=True, help="Decision only; no ESPN writes (default)")
    cg.add_argument("--apply", action="store_true", help="Post lineup-only G-slot swaps if needed")
    pc.set_defaults(func=run_check)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    # argparse mutually exclusive with default dry-run=True would stay True even with --arm
    # unless we fix it: --arm / --apply should win.
    if getattr(args, "arm", False):
        args.dry_run = False
    if getattr(args, "apply", False):
        args.dry_run = False
    args.notify_cmd = args.notify_cmd or None
    try:
        _, log_dir = _data_paths()
    except Exception:
        log_dir = Path("data") / "logs"
    log_path = log_dir / f"goalie_check_{datetime.now().astimezone().strftime('%Y%m%d')}.log"
    log = _log_to(log_path)
    try:
        if getattr(args, "apply", False) and args.func is run_check:
            # Self-heal: retry a failed pre-game check before puck drop; only the last failure alerts.
            from . import heal
            return int(heal.retry_check(run_check, args, log, sys.modules[__name__], heal.GOALIE_DELAYS) or 0)
        return int(args.func(args, log) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        log(f"FAIL: {type(e).__name__}: {e}")
        cmd = getattr(args, "notify_cmd", None)
        notify("Fantasy hockey: starting goalie check failed", str(e), cmd, dry_run=not getattr(args, "apply", False) and not getattr(args, "arm", False), log=log)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
