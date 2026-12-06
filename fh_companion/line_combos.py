"""line_combos.py - today's line combinations from Daily Faceoff team pages (__NEXT_DATA__ JSON).

Per team: {norm name: {'pp1': 0/1, 'top': 0/1}} where top = forward lines 1-2 or defense pairs 1-2, plus
'_complete': True when the page had full forward, defense and PP1 groups. Public pages, polite user-agent,
short timeouts, cached (parsed results only) with a TTL; on failure the last cached read (up to 30 h old) is
used, else {} (callers then fall back to last-game NHL ice time). LeftWingLock is not used (bot check);
RotoWire's lineup page lists the same PP units for fewer teams, so Daily Faceoff alone is used.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

from . import nhl_stats as N

UA = "fantasy-hockey-companion/0.1 (line-combos; polite, cached)"
BASE = "https://www.dailyfaceoff.com/teams/{slug}/line-combinations"
TTL, MAX_STALE = 3 * 3600, 30 * 3600
DF_TO_NHL = {"TB": "TBL", "LA": "LAK", "SJ": "SJS", "NJ": "NJD", "UTAH": "UTA", "WAS": "WSH", "MON": "MTL",
             "VEG": "VGK", "CLB": "CBJ", "CLS": "CBJ", "NAS": "NSH", "WIN": "WPG", "CAL": "CGY"}
SLUGS = ["anaheim-ducks", "boston-bruins", "buffalo-sabres", "calgary-flames", "carolina-hurricanes",
         "chicago-blackhawks", "colorado-avalanche", "columbus-blue-jackets", "dallas-stars", "detroit-red-wings",
         "edmonton-oilers", "florida-panthers", "los-angeles-kings", "minnesota-wild", "montreal-canadiens",
         "nashville-predators", "new-jersey-devils", "new-york-islanders", "new-york-rangers", "ottawa-senators",
         "philadelphia-flyers", "pittsburgh-penguins", "san-jose-sharks", "seattle-kraken", "st-louis-blues",
         "tampa-bay-lightning", "toronto-maple-leafs", "utah-mammoth", "vancouver-canucks", "vegas-golden-knights",
         "washington-capitals", "winnipeg-jets"]


def parse_page(html: str) -> tuple[str | None, dict, list[str]]:
    """Pure: (NHL team abbrev, roles, team slugs listed on the page)."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None, {}, []
    pp = json.loads(m.group(1)).get("props", {}).get("pageProps", {})
    c = pp.get("combinations") or {}
    slugs = [t.get("slug") for t in pp.get("sortedTeams") or [] if t.get("slug")]
    abbr = c.get("teamAbbreviation")
    abbr = DF_TO_NHL.get((abbr or "").upper(), (abbr or "").upper()) or None
    roles, groups = {}, set()
    for p in c.get("players") or []:
        g, nm = p.get("groupIdentifier"), N.norm_name(p.get("name"))
        if not nm or not g:
            continue
        groups.add(g)
        r = roles.setdefault(nm, {"pp1": 0, "top": 0})
        if g == "pp1": r["pp1"] = 1
        if g in ("f1", "f2", "d1", "d2"): r["top"] = 1
    if roles and {"f1", "f2", "d1", "d2", "pp1"} <= groups:
        roles["_complete"] = True
    return abbr, roles, slugs


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_all(cache_path: Path | None = None, fetch=_get, now=None, ttl=TTL, sleep=0.5) -> tuple[dict, str]:
    now = now or time.time()
    cache = {}
    if cache_path and Path(cache_path).exists():
        try: cache = json.loads(Path(cache_path).read_text())
        except Exception: cache = {}
    if cache.get("ts") and now - cache["ts"] < ttl and cache.get("teams"):
        return cache["teams"], f"cache {int((now - cache['ts']) / 60)}m"
    teams, fails = {}, 0
    slugs = list(SLUGS)
    for i, slug in enumerate(slugs):
        try:
            abbr, roles, listed = parse_page(fetch(BASE.format(slug=slug)))
            if i == 0 and len(listed) >= 30:   # the site's own team list wins if it looks complete
                slugs[1:] = [s for s in listed if s != slug]
            if abbr and roles:
                teams[abbr] = roles
            else:
                fails += 1
        except Exception:  # noqa: BLE001
            fails += 1
            if fails >= 6 and not teams:
                break
        if sleep: time.sleep(sleep)
    if len(teams) >= 16:
        if cache_path:
            Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(cache_path) + ".tmp"); tmp.write_text(json.dumps({"ts": now, "teams": teams})); tmp.replace(cache_path)
        return teams, f"ok {len(teams)} teams" + (f", {fails} failed" if fails else "")
    if cache.get("teams") and now - cache.get("ts", 0) < MAX_STALE:
        return cache["teams"], f"stale cache ({fails} failed)"
    return teams, f"partial {len(teams)} teams ({fails} failed)"
