# One-tap approval for pickup suggestions (design only, not built)

Pickup suggestions (`pickup_digest`, `pickup_planner`, `news_alerts`) are suggestions only. Nothing in this
project adds, drops or claims on a schedule. This note covers ways to approve a suggestion with one tap.
None of them is implemented.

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
