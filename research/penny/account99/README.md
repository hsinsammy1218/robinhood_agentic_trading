# $99 penny swing simulation

Run `bash penny99.sh` from the repository root one hour after each US market close and before the next open. The local runner uses public data and never places orders. This local command is independent of Render. It stores one snapshot per session in logs/penny99/paper.sqlite3 and exports logs/penny99/latest.json. Repeated runs reuse the same snapshot. Missed sessions can process previously frozen instructions and exits, without new retroactive entries. Missing held prices or splits stop processing for review.

V3 cutoff 80, whole shares only, no margin. Up to three positions. Size to 5% of closing equity including entry friction, 0.1% of median dollar volume and 0.25% planned stop loss including both sides of estimated costs. Recheck at the open and skip if the planned quantity no longer fits. The stop is 1.5 ATR below entry and the target is 3 ATR above. Exit within five sessions. Gaps can exceed planned risk. Daily price bars do not guarantee execution.

The archived 2025–26 simulation uses the three V3 watchlists and 0.5% costs per side. Reproduce using python -m research.penny.replay99 with V3 caches. The forward account starts separately at $99. The historical loss does not affect the paper balance.

Render polls every 15 minutes and keeps the authoritative simulation under
`$LOG_DIR/penny99` on the worker disk. Below 90% coverage the scan retries.
Install supabase/penny99.sql before deployment. The worker uses the existing
insert-only dry audit login. Failed reports retry from SQLite on the next poll.
Query `select * from public.penny99_daily order by session_date desc limit 90;`
in the private SQL editor. Scanned counts attempts including skipped symbols.
A zero count means no scan for that session. Win rate excludes open positions.

### Local manual review

Keep Render in dry run. In Robinhood open the MCP account, tap the connected
agent and enable Trade approvals under Agent Settings → Safety Controls.
Verify the toggle before each session. See [Robinhood's guide](https://robinhood.com/us/en/support/articles/trading-with-your-agent/).

Run `bash penny99.sh` after the close plus one hour, before next open.
During the next regular session run `.venv/bin/python -m research.penny.manual99`.
Match the local date and pending candidate to the hosted report. Skip discrepancies,
halts, stale or changed quotes and existing orders. Count reserved funds and working
entries against the $99 budget and three slots. Never include margin. Inputs are
self-reported. Confirm available funds, eligibility, quantity and price in Robinhood.
Only you can enter and submit a ticket there. Review each actual fill and manage
exits separately. The paper stop, target and five-session exit have no broker effect.
The local STOP file blocks new previews only. It cannot cancel working orders.
The generic ETF runner is separate. Leave its live settings disabled.

### MCP-assisted proposals

Use `bash mcp99.sh` for one local check, or `bash mcp99.sh --watch` for a
foreground check every minute plus API time. Run from the repository root.
The dedicated agent account must be unambiguous. Keep the same local ledger
and use only this strategy in that account. Never enable the ETF live flags.
Run the local evening scan as above for new entries. Compare it with Render.
The MCP script reads the local SQLite snapshot, independently of Supabase.

The tool reads positions, available unleveraged cash, open and advanced orders
and pending approvals. Any unresolved orders block proposals. Check Robinhood
directly when blocked. A simulated MCP review must return matching terms,
clear checks and customer_approval_required=true. A typed approval is local
only. It expires during review after 60 seconds and the program rechecks terms.
Only one acknowledgment per account, day, symbol and side can be recorded.
No order is sent to Robinhood's approval inbox or execution service. Enter
and confirm the exact day limit yourself immediately, or skip it.
Never submit twice. Check actual fills and working orders in Robinhood.

Keep logs/penny99/manual.sqlite3 private and backed up. A matching broker
limit buy after the acknowledgment, its filled quantity, average price and
subsequent sales determine the managed position. Matching is by terms and
time, so unrelated identical manual trades cannot be distinguished. Unmatched
positions, changed basis or incomplete history require manual investigation.
The bid triggers an exit review at fill minus one risk unit, fill plus two,
or within 15 minutes of the fifth session close and thereafter during market hours.
No standing protection exists. Polls can miss brief moves. A prompt pauses
monitoring and errors stop the process. Ctrl-C or logs/penny99/STOP stops
local reviews. Manage outstanding orders directly in Robinhood. Render and
Supabase remain paper-only.

### Optional automatic execution on the existing Render worker

The default mode is paper. The separate process in auto99.py can send real
regular-session day limit orders without a prompt. The generic ETF runner,
paper scanner and Supabase performance series always remain simulations.
Do not treat Supabase paper fills as live execution records.

1. Use a dedicated, otherwise unused Robinhood MCP account. Check that there
   are no holdings, orders or approvals and positive available cash. Set PENNY99_CASH_CAP to the authorized dollar budget (default 99).
   The bot checks cash and unleveraged buying power. It cannot isolate other
   strategies sharing the same account. In the MCP account, open the connected
   agent → Agent Settings → Safety Controls → Trade approvals. Automatic mode
   requires this off. This setting can affect other agents. See
   [Robinhood's guide](https://robinhood.com/us/en/support/articles/trading-with-your-agent/).
2. In the existing Render worker's Environment settings, privately configure
   PENNY99_ACCOUNT with the eligible account number and PENNY99_AUTHORIZATION
   with a valid full Bearer authorization header for the official MCP endpoint.
   These credentials grant real trading access. Never paste them into a chat,
   commit them, or put them in logs. Only use a trusted worker and build.
   Set PENNY99_MODE to preflight, leave PENNY99_ARM_COMMIT unset and save
   and deploy. Require the log line “read-only preflight passed”. Preflight
   checks the account once at startup. It does not exercise order placement.
3. Only when ready to risk real money, set PENNY99_ARM_COMMIT to the entire
   reviewed 40-character Git SHA on the deployed service and PENNY99_MODE
   to automatic-live. Save and deploy. This can start trading immediately
   during regular hours. Do not change the other trading flags. Same-release
   restarts resume. A new release disables the process including exits.
4. To disarm, set PENNY99_MODE to paper, remove the arm value and redeploy.
   For an emergency pause place STOP in /var/data/dry_run/logs or suspend
   the worker. Verify open orders and positions in Robinhood yourself.
   A pause cannot recall an order already sent. Remove unused credentials.

The process polls every 60 seconds plus API time while running. Entries use
the prior paper scan during the first 15 minutes of the next session with
at most 1% spread. It checks exits first and sends at most one request per
cycle and one per symbol, side and session. Stops and targets use actual
average fills and current bids. The time exit starts 15 minutes before the
fifth close. Day limits may remain unfilled. No broker-native protective
stop is installed. Any working order, including a partial fill, blocks
further actions until resolved. Manual intervention may be necessary.
Bearer credentials expire and require replacement. API failures, halts,
position drift, an expired credential or worker downtime can prevent exits.
Monitor logs and broker activity. Paper results cannot establish live returns.

The independent /var/data/penny99-live/orders.sqlite3 journal must survive
restarts. The worker records a unique reference before submitting. It requires
a matching closed broker order before proceeding. For unresolved submissions,
check Robinhood directly. Never delete or reset the journal to force a retry.

The automatic worker recomputes shares at the current ask from eligible settled
cash and marked positions, limited by PENNY99_CASH_CAP. Additional deposits
do not increase the cap. The original $99 paper ledger remains independent.
New entries require token coverage through the fifth session close plus an hour.
A failed lifetime check does not prevent an exit with a still-valid token.

### Hosted OAuth renewal

Render is the sole refresh writer for this grant. Do not run the local
refresh helper on the same grant or restore an old token from a backup.
A separate fresh login may be needed on the laptop. Render holds the
encryption key in PENNY99_GRANT_KEY. The initial encrypted public-client
grant in PENNY99_GRANT_SEED is needed only once. Clear the seed after
successful persistence. Never replace the key without a new grant.
Rotated tokens are encrypted under /var/data/penny99-live/grant.enc.
Access to both the worker settings and disk permits decryption.

The renewal process checks hourly in preflight mode and before automatic
cycles in armed mode. It renews when under 24 hours remain. An interrupted
exchange marks the grant uncertain and requires operator investigation
and potentially a fresh login. It never silently retries a consumed grant.
Check broker orders and positions directly if renewal fails. Preflight
still requires the current access token to outlast the next five sessions
plus one hour. A refresh token alone cannot guarantee future access.

### Live trading records

Use the private SQL editor to run
`select * from penny_live.daily order by day desc;` or
`select * from penny_live.trades order by recorded_at desc;`.
The $99.16 strategy ledger starts December 23, 2026. It excludes transfers,
interest, manual orders and paper results. Performance uses cumulative
broker quantities, average fill prices and fees on matched day orders.
Realized P&L includes partial exits. A win counts only after the entire
lot closes. Public unadjusted closing prices mark open shares.
Drawdowns use daily closes. Stop investigating data gaps only after
checking unresolved orders, missing fees, splits and broker position drift.

The read-only reporter checks every five minutes plus processing time, with
an hourly status record and a close from one hour after each market session.
Daily rows wait for terminal order data. The live order journal is opened
read-only. Keep reports.sqlite3 alongside it for retries and cached fills.
The database login needs the additional transaction-local live write key.
The paper pipeline never receives it. Database access is insert-only and
delivery retries use deterministic event IDs. The reporter cannot place
orders through its read-only MCP interface.
