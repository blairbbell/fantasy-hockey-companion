# Fantasy Hockey Companion

A small, local, browserless companion for **ESPN Fantasy Hockey** managers. It runs on any machine
with Python 3 (a Raspberry Pi works well) and:

- **Pulls** your league, roster, matchup, free agents/waivers and the NHL schedule (read-only).
- **Analyzes** roster and free-agent value under your league's scoring and writes `roster.csv`, `fa.csv`, `analysis.json`.
- **Optimizes daily lineups** for the rest of the season (Hungarian assignment over your lineup slots),
  never starting players tagged OUT / INJURY_RESERVE / SUSPENSION, and respecting games already locked.
  It uses every player's full position eligibility, so a multi-position bench player gets in when shifting
  starters between slots makes room (e.g. a C/LW on the bench takes LW while the LW/RW starter slides to an RW slot
  whose player has no game). An independent exchange audit confirms no such shuffle was missed, and each shift is
  logged as `dual-eligibility shift: ...`.
- **Writes lineup moves only.** Every write goes through a guard that refuses anything other than a lineup-slot
  move between players already on your roster: no adds, drops, waiver claims, trades, or IR moves.
- Includes a **daily cron script** with locking, logs and a one-line status file, plus an offline **draft-day helper**.
- After a live daily run, **schedules a starting-goalie check** an hour before each of your goalies' games that day
  (one-shot timers, not a new cron line). The check uses the NHL public API and Daily Faceoff confirmed starters
  and, lineup-only, swaps a non-starting goalie out of a G slot for a confirmed starter. It stays quiet unless it
  made a swap or a rostered goalie's start is still unconfirmed.
- Writes a **read-only HTML report** (`python -m fh_companion.report`): daily-run status, pending waiver claims,
  adds left this week, IR health, and each player's recent form next to ESPN's projection.

> **Unofficial tool.** This project is not affiliated with, endorsed by, or supported by ESPN or The Walt Disney Company.
> It uses undocumented endpoints that can change or break at any time. You are responsible for complying with ESPN's
> Terms of Use and your league's rules. Use it only for a team you manage, and at your own risk.

## Quick start

Full per-OS instructions (Windows, macOS, Linux), scheduling and troubleshooting: **[docs/SETUP.md](docs/SETUP.md)**.

```bash
git clone https://github.com/blairbbell/fantasy-hockey-companion.git
cd fantasy-hockey-companion
python3 -m venv .venv && source .venv/bin/activate     # Windows: py -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp config.example.json config.json                     # Windows: Copy-Item config.example.json config.json
cp .env.example .env                                   # then fill in league/team ids and ESPN cookies
python -m fh_companion --help                          # list commands
python -m tests.run_all                                # all offline tests (no cookies, no network)
python -m fh_companion.pull_espn && python -m fh_companion.analyze
python -m fh_companion.set_lineups                     # preview moves (no writes)
```

This is a command-line tool: there is no web UI, URL or port. Results are written to `data/`, including a static
HTML report page (`data/report/index.html`) you can open in any browser.

## Requirements

- Python 3.9+
- `requests` (`pip install -r requirements.txt`)
- Optional: `flock` and `timeout` (standard on Linux) for `scripts/daily_lineups.sh`; `python -m fh_companion.daily` works on every OS

## Setup

```bash
git clone <this repo> fantasy-hockey-companion && cd fantasy-hockey-companion
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.json config.json      # then edit it
cp .env.example .env                    # optional; env vars override config.json
```

`config.json`, `.env`, cookie files and everything under `data/` are git-ignored.

### Configuration

| Key | Meaning |
| --- | --- |
| `league_id` | Your ESPN `leagueId` (from the league URL) |
| `team_id` | Your team's id in that league (`teamId` in your team page URL) |
| `season` | ESPN `seasonId`, the year the season ends (2026-27 season = `2027`) |
| `season_start` | Date of scoring period 1, used only for date labels |
| `lineup_slots` | Active slot counts by ESPN slot id: `0`=C `1`=LW `2`=RW `4`=D `5`=G `6`=UTIL. Fallback only: lineups read the counts from your league's settings when ESPN returns them. |
| `bench_slots` | Bench size |
| `never_start` / `force_start` | Legacy plain-name lists. They carry no expiry, so lineup logic ignores them with a warning; use `player_overrides.json` instead (see below). `force_start` names are still drop-protected and never moved into IR |
| `goalie_scoring` | Your league's goalie points (used to recalculate goalie points in `analyze`) |
| `data_dir` / `cookies_file` | Where pulls/logs and the cookie file live (relative to the repo root) |
| `status_file` / `log_dir` | Report only: the daily run's `LAST_STATUS` and `daily_*.log` folder (default `data/logs/`) |
| `analysis_file` | Report only: `analysis.json` used for NHL team abbreviations (default `data/analysis.json`) |
| `report_out` | Report only: output page (default `data/report/index.html`) |
| `adds_limit` | Report only: adds per matchup week; `null` derives it from league settings (fallback 4) |
| `stale_hours` | Report only: daily status older than this shows as stale (default 26) |
| `form_weight` | Lineup only: blend of recent-form PPG into player value (`0` disables; `0.15` is a conservative nudge; capped at `0.5`) |
| `form_days` | Lineup only: `7` uses ESPN's last-7 split; any larger value uses last-15 (default `14`) |
| `lineup_model` | Lineup only: overrides for the value model (see "How the lineup optimizer values players"); `{}` keeps the defaults |
| `never_drop` | Pickup digest only: names never suggested as drops (`force_start` names are always protected too) |
| `ir_first` | IR moves / IR watch: names that take the next open IR slot first |
| `auto_ir` | `true`: the daily run moves players bench <-> IR (never adds or drops). Default `false` (alerts only) |

Environment overrides: `FH_LEAGUE_ID`, `FH_TEAM_ID`, `FH_SEASON`, `FH_SEASON_START`, `FH_DATA_DIR`,
`FH_CONFIG`, `ESPN_COOKIES_FILE`, `ESPN_S2`, `ESPN_SWID`, `FH_STATUS_FILE`, `FH_LOG_DIR`, `FH_REPORT_OUT`,
`FH_REPORT_NOTIFY_CMD`, `FH_GOALIE_NOTIFY_CMD`, `FH_FORM_WEIGHT`, `FH_FORM_DAYS`, and `FH_NOTIFY_CMD` (a command that
receives one alert message as its argument; used by `heal`, `ir_watch` and `pickup_digest`).
Invalid JSON and mistyped values in `config.json` (or a bad env override) fail with a clear error;
unknown keys are ignored with a warning.

### Authentication

ESPN private leagues need the two cookies from a logged-in browser session, `espn_s2` and `SWID`.

1. Log in at fantasy.espn.com in your browser.
2. Open DevTools → Application/Storage → Cookies → `espn.com`, and copy `espn_s2` and `SWID` (keep the braces on SWID).
3. Either put them in `.env` as `ESPN_S2` / `ESPN_SWID`, or copy `espn_cookies.example.json` to `espn_cookies.json`
   and fill it in (`chmod 600 espn_cookies.json`). `espn_s2_expires` (epoch seconds) is optional and enables an
   expiry warning.

These cookies give full access to your ESPN account. Never commit, paste or share them. They stop working when
you log out or change your password; the tools report "cookies expired" on HTTP 401/403.

## Usage

```bash
python3 -m fh_companion --help             # list commands (--version for the package version)
python3 -m fh_companion pull_espn          # same as python3 -m fh_companion.pull_espn
python3 -m fh_companion.pull_espn          # read-only pull -> data/pull_latest_raw.json
python3 -m fh_companion.analyze            # -> data/analysis.json, data/roster.csv, data/fa.csv
python3 -m fh_companion.analyze --out-dir DIR   # write those three files to DIR instead
python3 -m fh_companion.set_lineups        # plan (read-only, prints the moves it would make)
python3 -m fh_companion.set_lineups run    # WRITES lineup changes to ESPN
python3 -m fh_companion.set_lineups verify # re-reads lineups and reports mismatches
python3 -m fh_companion.report             # read-only HTML report -> data/report/index.html
python3 -m tests.run_all                   # every offline test (no network, no cookies)
python3 -m tests.test_guard                # proves the write guard blocks non-lineup payloads (no network)
python3 -m tests.test_report               # report tests on fake fixtures (no network)
```

`analyze` exits with a clear message if the pull file is missing, is not valid JSON, or does not look
like a pull (no traceback). GitHub Actions runs `python -m tests.run_all` on Python 3.12 and 3.13
for pushes and pull requests to `main`.

Daily automation (any OS: `python -m fh_companion.daily [run]`; Linux shell version below):

```bash
scripts/daily_lineups.sh          # dry run (plan), no writes
scripts/daily_lineups.sh run      # live
# cron, 9:00 AM local:
# 0 9 * * * /path/to/fantasy-hockey-companion/scripts/daily_lineups.sh run
```

Logs go to `data/logs/daily_YYYYMMDD.log` (30 days kept). `data/logs/LAST_STATUS` holds a one-line status:
`OK`, `FAIL AUTH`, `FAIL GUARD` or `FAIL`.

If `verify` still finds days that do not match (ESPN can apply far-future lineup writes a little late, and a
network blip can drop a read), the run waits 90 seconds (`FH_REPAIR_WAIT`), re-sets only those days with
`set_lineups repair SPID,SPID,...`, and verifies them again. Read-only ESPN requests retry on connection errors,
timeouts and 5xx responses.

Every `run` (even one that fails part-way) also arms one-shot checks (`python -m fh_companion.goalie_check schedule --arm`) for each
distinct start time of a rostered goalie's game today, 60 minutes before puck drop. On Linux with systemd
user lingering, those are `systemd-run --user` timers (`fh-goalie-check-YYYYMMDD-HHMM`). Elsewhere the schedule
command still prints the times so you can hook them yourself. When a check fires it looks up confirmed starters
from the NHL gamecenter boxscore (when posted) and from [Daily Faceoff starting goalies](https://www.dailyfaceoff.com/starting-goalies)
(only a **Confirmed** listing counts; a projected name is treated as unconfirmed), then makes lineup-only G-slot
swaps if a confirmed starter is on the bench and a non-starter (or unconfirmed goalie) is in a G slot that is
not yet locked. When lineup values are available, an unconfirmed goalie in a G slot is benched only if the
confirmed starter's points beat his expected points (value x start probability), lowest expected value first. It
never benches a goalie whose game has already started, and it never posts adds, drops, or IR moves. `FH_GOALIE_NOTIFY_CMD` (same shape as `FH_REPORT_NOTIFY_CMD`) is run only when a swap was made or a
rostered goalie's start is still unconfirmed at check time. Preview with:

```bash
python -m fh_companion.goalie_check schedule --dry-run --date YYYY-MM-DD
python -m fh_companion.goalie_check check --dry-run --date YYYY-MM-DD
scripts/schedule_goalie_checks.sh --dry-run
```

Logs go to `data/logs/goalie_check_YYYYMMDD.log`.

**Web goalie-start sources** (`fh_companion/goalie_sources.py`): the daily run and each goalie check also read
public pages that name tomorrow's and today's starters (no logins, polite user-agent, 25 s timeout, a parsed-reads
cache under `data/logs/`, and every source fails soft): the NHL game-center boxscore starter flag (confirmed only),
Daily Faceoff starting goalies, and RotoWire's NHL lineups page. Each source gives a status per team:

| Source says | Chance this goalie starts |
|---|---|
| he is confirmed | 0.97 |
| he is likely / expected | 0.80 |
| someone else is confirmed (backup, not starting) | 0.05 |
| someone else is likely / expected | 0.15 |
| unconfirmed / unknown | the stats prior (his share of team starts, back-to-back odds) stands |

The reads are blended with the stats prior: confirmed reads weigh 8 (and outrank any projection), likely reads 1.5
(scaled by a per-source reliability), two sources naming the same goalie get x1.4, and the prior weighs 1 (0.25 when
something is confirmed). The lineup run multiplies a goalie's value by that chance. A pre-game check refreshes the
sources with no cache reuse, treats a web confirmation like any other, and may also bring in a bench goalie the web
projects as the starter (for example the backup on a back-to-back) if his expected points beat the goalie he
replaces by 25%. Per-source reads and the final chance for each of your goalies are appended to
`data/logs/goalie_sources_YYYYMMDD.log`. Set `lineup_model.web_start_sources` to `false` to turn the web sources off.

The same step arms **skater scratch checks** (`python -m fh_companion.skater_check schedule --arm`): for each
distinct start time of a game with one of your started skaters, 15 and 5 minutes before puck drop
(`--lead-minutes`), as `fh-skater-check-YYYYMMDD-HHMM` timers. A check reads the NHL game roster
(gamecenter play-by-play `rosterSpots`, which is cut to the 20 dressed players roughly 5-20 minutes before
puck drop) and
re-reads ESPN injury status. If a started skater is not on a posted dressed list, or ESPN now lists him out, it
benches him and starts the best eligible bench player who still has a game, shifting multi-position starters
between slots when that makes room. Other starters stay in, goalies are left to the goalie check, locked
players never move, and every write goes through the same lineup-only guard. `FH_GOALIE_NOTIFY_CMD` runs only when a
swap was made or failed. Preview with `python -m fh_companion.skater_check check --dry-run --game-start ISO`.
Logs go to `data/logs/skater_check_YYYYMMDD.log`.

### Report page (read-only)

`python -m fh_companion.report` writes one self-contained HTML page (no JavaScript, no external assets) with:

1. **Daily lineup run**: time, OK/FAIL, scoring period, days set and failures, parsed from `LAST_STATUS`, plus the
   tail of the latest `daily_*.log`. Shown red when the run failed, the status is missing, or it is older than
   `stale_hours` (26 h).
2. **Pending moves & IR**: pending waiver claims and add/drops (with when they process), adds used/left this matchup
   week, and IR players with their injury status. A red banner appears when a healthy (not OUT / INJURY_RESERVE /
   SUSPENSION) player sits in an IR slot, because ESPN blocks every add until that is fixed and the daily job never
   makes IR moves.
3. **Games left this week**: remaining games this matchup week for each rostered player, and days with unused start
   slots (fewer players with a game than starting lineup slots). Useful when planning the week's adds.
4. **Recent form**: last-7 and last-15 day points per game (league scoring, same conventions as `analyze`) next to
   ESPN's projected points per game, with a trend column.

The page is written to `report_out` (default `data/report/index.html`) and also saved as a dated sibling
`report-YYYYMMDD.html`. Links to recent dated copies appear at the top of the page. A separate daily purge
(`scripts/purge_old_data.sh`) deletes dated report HTML older than 10 days (never `index.html`) and dated
`pull_*.json` dumps older than 14 days (always keeps `pull_latest_raw.json`).

It makes a few GET requests to ESPN's read API (`mStatus`/`mSettings`/`mRoster`/`mTeam`, `mTransactions2`,
a player lookup for claim targets, and `proTeamSchedules_wl` for the weekly games section). The module does not
import the write helpers, and its HTTP wrapper has no method that can POST. Options: `--out PATH`, `--json PATH`
(model as JSON), `--fixture snapshot.json` (render offline), `--save-snapshot PATH`, `--wait-for-today MIN`
(wait for today's `LAST_STATUS` first), `--notify-cmd CMD` (run `CMD title message` when a human is needed),
`--notify-dry-run` (print that title and message without running it).

If `FH_REPORT_NOTIFY_CMD` or `--notify-cmd` is set, the report sends one alert when the last daily run is not OK
(failed, missing, unparsed, or stale) or when a healthy player is sitting in an IR slot, and stays quiet otherwise.
On Sundays it also sends one short weekly summary (matchup-week points, lineup writes recorded in that week's
logs, starting-goalie swaps, and any current alerts). Leave the command unset if you do not want alerts.
`scripts/report_after_daily.sh` forwards the environment variable and also alerts if the report process crashes
or times out.

To refresh it after the daily run, add a separate cron line (it waits up to 40 minutes for that day's status, runs
at low priority with a timeout, and never touches the lineup job):

```bash
# 20 9 * * * /path/to/fantasy-hockey-companion/scripts/report_after_daily.sh
# optional: FH_REPORT_NOTIFY_CMD="your-notifier push"
# 45 9 * * * /path/to/fantasy-hockey-companion/scripts/purge_old_data.sh
```

Draft day (offline, no login): copy `examples/rankings.example.csv` to `rankings.csv`, fill in your rankings, then
run `python3 -m fh_companion.draft_helper` and use `take <name>`, `undo <name>`, `next [C|LW|RW|D|G]`, `board`, `quit`.
The same actions work non-interactively: `--take NAME`, `--undo NAME`, `--next [POS]`, `--board`
(and `--count N`, `--taken-file PATH`).

## Automation helpers (lineup-slot moves only)

None of these add, drop, claim or trade. They only read ESPN/NHL data, re-run the existing lineup-only daily
run, or (opt-in `auto_ir`) move players between the bench and an IR slot.

- `python3 -m fh_companion.heal daily` runs the daily lineup script with up to 4 attempts (backoff 2, 6 and 12 minutes),
  never retries an auth or guard failure, writes `LAST_STATUS` once with the final result, and calls
  `FH_NOTIFY_CMD` only if the last attempt still fails. Afterwards it re-arms the pre-game checks if they failed to
  schedule and, unless `auto_ir` is on, runs `ir_watch`. `goalie_check`/`skater_check --apply` retry transient failures the same way.
  Schedule it instead of `scripts/daily_lineups.sh`, e.g. `0 9 * * * python3 -m fh_companion.heal daily`.
- `python3 -m fh_companion.ir_moves [plan|run]` (set `"auto_ir": true` and the daily run calls it before
  `set_lineups`): moves an injured (OUT / injured reserve) bench player into an open IR slot (`ir_first` names go
  first, `force_start` names never go to IR), and moves a cleared player out of IR to the bench, or swaps him for an
  injured bench player. It never makes a move that would need a drop; it alerts instead. The guard accepts IR moves
  only from this module (`allow_ir=True`) and only as bench to IR or IR to bench for a player already on your roster;
  adds, drops, trades, claims and active-slot to IR moves are still refused.
- `python3 -m fh_companion.ir_watch [--dry-run]` is the alert-only alternative used while `auto_ir` is false: it
  alerts (once per change) when an IR slot is open and an injured player sits on your bench, or a healthy player is
  still in an IR slot.
- `python3 -m fh_companion.pickup_digest [--dry-run]` simulates the rest of the matchup week and sends a numbered
  "add X / drop Y" list with the weekly gain, the rest-of-season gain and adds left. Suggestions only. A swap is
  listed only if the add's rest-of-season projected points beat the drop's. A player is never a drop candidate if he
  is on `never_drop` / `force_start`, is above 50% owned (or ownership is unknown), is in the top half of your roster
  by rest-of-season projected points, or is injured but would be in that top half when healthy; injured players are
  never dropped. `--explain` prints every rostered player with ownership, rank and the reason he is protected.
- `python3 -m fh_companion.weekly_audit [--dry-run] [--no-espn]` archives the daily pulls, scores last week's real lineups
  against the best possible (running score in `data/audit_history.jsonl`), and replays candidate model weights. A
  candidate is written to `data/lineup_model.json` only if it cuts league-wide bench points lost by at least 2% on the
  whole archive and on the last 7 days without hurting your team; copy it into `config.json` to use it.
- `python3 -m fh_companion.context_backtest` tests the optional context multipliers below against your live model.
- `python3 -m fh_companion.pickup_planner [--dry-run] [--midweek]` plans a sequence of add/drop moves across the rest
  of the matchup week (light and heavy NHL nights, open slots, adds left, waiver timing) and reports the expected gain
  versus making no moves. It uses the same drop protection and rest-of-season gate as the digest. The Monday digest
  includes this plan. `--midweek` (e.g. Thursday) alerts only if the plan changed materially. Suggestions only.
- `python3 -m fh_companion.news_alerts [--dry-run]` (a few times a day) compares Daily Faceoff lines with each free
  agent's season role. It alerts only when a newly promoted player (PP1, top-6 F / top-4 D) beats your weakest
  droppable player by max(15 points, 10%) rest of season. It names an injured teammate as the likely reason. At most
  2 alerts a day, one per player and role per week. Suggestions only.
- `python3 -m fh_companion.dashboard` writes `data/dashboard/index.html`: points lost by week, accuracy tests,
  today's lineup decisions and why, the pending pickup plan, IR state and recent alerts. Serve it on your LAN only
  (`python3 -m http.server 8137 --bind <LAN-IP> --directory data/dashboard`).
- `python3 -m fh_companion.valuation_backtest` and `python3 -m fh_companion.matchup_backtest` test the rate-stat value
  model and the head-to-head variance strategy below. They print a recommended setting and never edit your config.
- One-tap approval (opt-in): the alerts above can carry an ntfy **Approve** button per suggestion. A tap only records
  `approved` for that exact add/drop with an expiry and a single-use token (`python -m fh_companion.approval_server`,
  `python -m fh_companion.approvals list|done|test`); nothing in that path can add or drop, and a test enforces it.
  See [docs/one-tap-approval.md](docs/one-tap-approval.md).

## How the lineup optimizer values players

Each player's value per game blends ESPN's rest-of-season projection and last season's points per game, shrunk
toward the current season's actual points per game as games accumulate. If `form_weight` is set above 0, that
value is then nudged toward recent form (last-7 or last-15 day points per game under league scoring). A
conservative weight such as `0.15` only tips close calls; the default `0` leaves values unchanged. A player
only gets value on days their NHL team plays. Players whose game has already started are left where they are.

`fh_companion/lineup_model.py` then adjusts that value (all keys can be overridden in `lineup_model`):

- **Stale projections**: when ESPN's projection is more than `stale_proj_gap` (1.5) points per game away from
  the player's last-15-day rate, its share of the blend is capped at `stale_proj_share` (10%).
- **Availability**: day-to-day players count at `dtd_mult` (0.35) of their value; skaters with
  `low_gp_max` (3) or fewer games in the last 15 days count at `low_gp_mult` (0.5); out / IR / suspended
  players are worth 0 and are never started (names in `force_start` skip this).
- **Goalie start probability**: a goalie's value on a given day is multiplied by his chance of starting,
  from his share of his team's starts and whether that day is the second half of a back-to-back
  (`b2b_same_goalie`, `b2b_fraction`). Set `goalie_start_prob` to `false` to start any goalie whose team plays.
- **Blend weights**: `blend` is `legacy` (above) by default. `weighted` uses `weights` (season, last_year,
  last7, last15, proj) instead, and `shrink_high` pulls values above the pool mean toward it. In backtests on
  two weeks of league-wide data the weighted blend did not beat `legacy`, so it is opt-in.
- **Context multipliers (off by default)**: `opp_adjust` scales skater value by the opponent's goals and shots
  allowed (`opp_k_ga`, `opp_k_sa`) and goalie value by the opponent's goals and shots for (`opp_k_gf_goalie`,
  `opp_k_sf_goalie`), with back-to-back penalties (`b2b_self`, `b2b_opp`), from the public NHL stats API.
  `line_signal` boosts first power-play unit and top-6 forward / top-4 defense players (`line_k_pp1`, `line_k_top`)
  from Daily Faceoff line combinations for today and tomorrow. Both are clamped to `ctx_mult_min`..`ctx_mult_max`
  (0.8–1.2), cached, and fall back to no adjustment if a source is down. In our backtest neither beat the live
  model on both the season-long signal test and the lineup replay, so they stay off; run `context_backtest` on
  your league before turning them on.
- **Rate-stat model (off by default)**: `rate_blend` blends in `rate_model`, which uses shots, assists, hits and
  blocks per 60, PPP per power-play hour, TOI and PP TOI (half the last 5 games, half the season), and shooting %
  shrunk toward the player's previous-season xG per shot (MoneyPuck) and his three prior NHL seasons. It predicted
  single games better than a shrunk points-per-game baseline (MSE 4.02 -> 3.95), but the lineup replay did not pass
  on the last 7 days, so it stays at 0. Run `valuation_backtest` before turning it on.
- **Head-to-head matchup strategy (not wired in)**: `matchup_strategy` values a skater at mean + lambda x SD. Lambda
  is positive when you are projected to lose and negative when you are well ahead. SD comes from his stat mix
  (goals are lumpy; hits and blocks are steady). In a two-week replay of all 12 teams it changed 2 of 168 team-days
  and flipped no matchups, so `matchup_lambda` stays 0 and `set_lineups` does not read it.

## License

MIT, see [LICENSE](LICENSE).

## Player lineup overrides and the post-lineup sanity check

Per-player lineup overrides (force a player to the bench, or let him start even while ESPN tags him injured) live in one
file, `player_overrides.json` in the repo root:

```json
{"overrides": [
  {"player": "Example Player", "action": "force_start", "until": "2027-04-10"},
  {"player": "Another Player", "action": "force_bench", "until_healthy": true}
]}
```

Every override must carry an expiry: an `until` date (inclusive) or `until_healthy: true` (applies only while the
player is not healthy). An override without either is ignored and a warning is logged. An expired override is ignored.
The daily report and the dashboard list the overrides with their expiry and status.

After the daily lineup run sets and verifies the lineups, `python -m fh_companion.lineup_sanity --apply` checks every
day from today on. It flags any healthy rostered player with a game who sits on the bench while an eligible active slot
is empty, or while a lower-valued eligible player starts (dual eligibility and goalie start probability included). For
those days it re-sets the lineup once with valid overrides only. If a problem remains, or an override caused it, it sends
one alert per day through `FH_NOTIFY_CMD` (or `FH_SANITY_NOTIFY_CMD`). It makes lineup moves only, never adds or drops.
Set `FH_SANITY=0` to skip it.
