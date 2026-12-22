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
