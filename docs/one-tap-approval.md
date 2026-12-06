# One-tap approval for pickup suggestions (option A is built; B and C are not)

Pickup suggestions (`pickup_digest`, `pickup_planner`, `news_alerts`) are suggestions only. Nothing in this
project adds, drops or claims on a schedule. This note covers ways to approve a suggestion with one tap.
Option A below is implemented (`approvals` + `approval_server`). B and C are not.

## What the alert channels can do

- **ntfy** supports up to three action buttons per message (`Actions:` header). A `view` button opens a URL. An
  `http` button makes a request from the phone, with a method, headers and a body you choose.
- **Home Assistant mobile app** notifications can carry `actions`. A tap fires a `mobile_app_notification_action`
  event in Home Assistant, and an automation can react to it. HA authenticates the phone, and the event never
  leaves your HA instance.
- A plain push or chat message has no buttons. A reply only works if something reads the replies.

## Options

### A. The button records approval, and a person-in-the-loop step does the transaction (recommended)

The button (an HA action, or an ntfy `http` action to a LAN-only endpoint) writes `approve <suggestion-id>` to a
local file or queue. It never calls ESPN. Something you already trust (you at a terminal, or an assistant you
supervise) then reads the approval and runs a one-off script hardcoded for exactly that add/drop. First the
script re-checks the roster, ownership, injury status and adds left, then it applies the same drop protection as
the digest. On any mismatch it stops.

- Security: a stolen or replayed tap can only mark approval. It cannot transact. The scheduled code stays free of
  any add/drop code, and the lineup-only guard is unchanged.
- Cost: approval is not instant, because a second step still runs the transaction.

### B. The button triggers a pre-generated single-use transaction

When the alert is sent, a one-off script for that exact add/drop is generated together with a random single-use
token (HMAC-signed, expiring within hours, bound to the suggestion id and the player ids). The `http` button posts
the token to a small LAN-only listener. The listener checks the token, then runs that one script and only that
one.

- Security: an internet-reachable button would let anyone holding the URL make roster moves. So the listener has
  to be LAN-only or behind HA/VPN authentication, tokens must be single-use, the script must re-check everything,
  and the listener holds the ESPN cookies. It is a new long-running process that can write to your team, which
  breaks the "no add/drop code in any scheduled or always-on process" rule.
- Benefit: approval takes one tap.

### C. Reply-to-approve in a chat channel

A bot reads replies such as "1" to the digest and runs the matching one-off. This has the same trust model as B,
plus whatever access the chat platform has. Replies can be spoofed if the channel is shared.

## Recommendation

Use A with Home Assistant actionable notifications: the tap is authenticated by HA and stays on the LAN. A tap
only records approval. The transaction stays a separate, hardcoded, re-checked one-off that a person starts.
Consider B only if one-tap execution is worth running an always-on process that can write to your team.

## Option A as built

Flow: a suggestion alert goes out (`pickup_digest`, `pickup_planner --midweek`, `news_alerts`). For each numbered
suggestion `approvals.offer()` writes a pending record to `data/logs/approvals.json` (mode 600) with the exact add and
drop players, an expiry (digest 48 h, midweek 36 h, news 24 h) and a random single-use token, and publishes one ntfy
item per suggestion with an **Approve #N** button. The button POSTs the token to `approval_server` on your LAN.
The server marks that one suggestion `approved`, appends to `data/logs/approvals_log.jsonl`, and sends a
confirmation through `FH_NOTIFY_CMD` (and to a webhook if configured). GET requests never approve anything, a new plan
supersedes older pending items from the same source, bad tokens are rate limited per address, and request paths
(which contain tokens) are never logged. The dashboard lists pending, approved and recent items without tokens.

What an approval does: nothing else. There is no add/drop code, ESPN call or cookie in the tap path. A person (or an
assistant you supervise) reads `python -m fh_companion.approvals list`, re-checks the roster, ownership, injuries and
adds left, runs a separate hardcoded one-off for exactly that add/drop, then closes it with
`python -m fh_companion.approvals done <id> "note"`. `tests/test_approvals.py` statically checks that the tap path, and
everything it imports, contains no add/drop, ESPN, cookie or process-execution code, and that the check itself
catches a planted violation.

Opt-in setup: set `FH_APPROVAL_NTFY_URL` (your ntfy server; optionally `FH_APPROVAL_NTFY_TOPIC` and
`FH_APPROVAL_NTFY_TOKEN_FILE`), `FH_APPROVAL_URL` (the address your phone can reach `approval_server` at), and run
`python -m fh_companion.approval_server --bind <LAN-IP> --port 8138` as a service. Without `FH_APPROVAL_NTFY_URL`
nothing is offered. Optional: `FH_APPROVAL_WEBHOOK_FILE` points at a file holding a webhook URL that receives this JSON
when a suggestion is approved: `{"event": "fantasy_hockey_pickup_approved", "id", "number", "source", "add": {"id",
"name", "team"}, "drop": {"id", "name"}, "weekly_gain", "rest_of_season_gain", "approved_at", "expires",
"instruction"}`. Security notes: the phone must reach the listener, so keep it on the LAN or behind a VPN and never
expose the port to the internet; a leaked token can only record approval of one specific, expiring suggestion.
