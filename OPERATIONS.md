# Riftwatcher Poro Operations Runbook

## Riot API Key Rejected (401/403)

Symptom:
- `Riot API returned 401 Unauthorized` or `403 Forbidden` alert in `EVENTS_CHANNEL_ID`.
- Bot can no longer fetch Riot data.

Detection:
- `401` from any Riot endpoint, or `403` from account-v1/status-v4 (available to every key), counts as a rejected key.
- A `403` from other endpoints can be an endpoint restriction, so the bot confirms it with a `lol/status/v4` probe (at most once per 5 minutes; log: `Key probe after 403: key rejected|ok`).

Actions:
1. Update `RIOT_API_KEY` in your host's environment variables (e.g. Railway project variables).
2. Redeploy/restart the service.
3. Run `!riottest` in `EVENTS_CHANNEL_ID`.
4. Confirm the `✅ Riot API key is working again` message and that `!health` shows DB/workers healthy.

Notes:
- The alert is posted once and deduped in `bot_state` (`riot_401_alert_sent`, also used for 403); the flag is only set after the alert was actually sent.
- The first successful Riot request afterwards posts the recovery message and resets the flag to `0`, so the next expiry alerts again. The flag survives restarts, so recovery is also posted after a redeploy with a new key.
- If the recovery message can't be posted, it is retried at most once a minute.

## Streak TTS Behavior

Command:
- `!tts on|off|status`

Allowed channels:
- `EVENTS_CHANNEL_ID`
- `MATCH_RECAP_CHANNEL_ID`

Scope:
- Controls TTS only for streak callout messages.
- Applies to:
  - automatic streak callouts from recap worker
  - manual `!streak Name#Tag` callouts
- Does not affect recap messages themselves.
- `!tts on|off` requires Manage Server/Administrator or `ADMIN_ROLE_ID`; `!tts status` is open to everyone.
- Stored in `bot_state` as `streak_tts_enabled` (default ON when unset).

## Command Permission Denied

Symptom:
- `!Add`, `!remove`, `!backfill`, or `!tts on|off` replies with "requires the **Manage Server** permission".

Actions:
1. Give the member Manage Server (or Administrator), or set `ADMIN_ROLE_ID` to a role they hold and redeploy.
2. `!sync` is stricter: it requires Administrator.
3. Logs show `[auth] Denied <command> for author <id>`.

## Historical Stats Backfill

Command:
- `!backfill YYYY-MM-DD YYYY-MM-DD`

Allowed channel:
- `EVENTS_CHANNEL_ID`

Behavior:
- Rebuilds `player_daily_stats` rows from cached match payloads (`match_info_cache`) only.
- Does not call Riot APIs.
- Recomputes expanded stat fields (assists/gold/wards/objective takedowns/multi-kills/KP numerators+denominators).
- Maximum range is 366 days per command run.

Troubleshooting:
1. If output shows high `Tracked players missing PUUID`, verify `tracked_players.puuid` is populated.
2. If output shows low matches scanned, check cache retention settings and recent cache cleanup activity.
3. If no rows updated, confirm requested date range overlaps cached match end times in the report timezone/day-start window.

## Recap vs Streak Message Separation

Expected behavior:
- Match recap messages and streak callouts are posted as separate Discord messages.
- Recap messages are always non-TTS.
- Streak callouts use TTS based on `!tts` state.

If behavior looks merged:
1. Verify bot version is current deployment.
2. Check for custom/manual posting logic outside Riftwatcher Poro.
3. Run tests: `python -m pytest -q tests/test_discord_recap_worker.py`.

## Discord Refusing Messages (429 / Cloudflare)

When Discord rate-limits the bot or its Cloudflare edge blocks the container's address, sends fail with `429 Too Many Requests` and an HTML "Access denied … banned you temporarily" page in the logs.

- Recaps aren't lost: `[recap] Discord refused the recap (HTTP 429); holding back N match(es) for the next cycle: …`, then `[recap] Re-posted N held-back recap(s): …` once Discord accepts them. The Match scan summary shows `held_back_retries=N`. After 3 hours of refusals a recap is dropped with `[recap] Gave up re-posting …`.
- Scoreboard edits and esports posts aren't held back; they catch up on their next cycle.
- 2026-10-31: a new container was blocked from 18:28 to 18:49 UTC (13 login attempts, then 429s on every send) while the previous container, 15 minutes earlier, was fine, so the block was on the container's address. A `railway redeploy` (new container) cleared it at once. If a block lasts more than a few minutes, redeploy once; if the new container is blocked too, wait it out (these blocks usually clear within an hour) instead of redeploying again.
- 2026-11-22: same pattern at login. The deploy at 00:55 UTC (the second of the evening; the container before it had logged in fine 20 minutes earlier) got `429 Too Many Requests` with Cloudflare error 1015 on every login, 17 attempts about 13 s apart because each failed login stops the process and Railway restarts it. One `railway redeploy` at 01:02 logged in on the first try. Down about 8 minutes; no game finished in that time, so no recap was missed.

## Arena Recap Troubleshooting

Expected behavior:
- Queue `1750` posts as `Arena 3x6`; queues `1700`/`1710` post as `Arena`.
- Arena player lines use placement/team instead of lane role.
- Augments and items are shown by name when static data can be loaded; raw IDs are used as fallback.
- Skillshots hit/dodged are shown when Riot includes those challenge stats.

If a recent Arena match does not appear:
1. Check recap worker logs for `No new matches to post`.
   - `initialized_players > 0` means the worker established a baseline and will only post future matches.
   - `players_with_new_ids=0` means Riot's recent match list did not contain a newer match than the stored recap key.
2. Check `Match scan summary`.
   - `candidate_matches > 0` and `prepared_matches=0` means matches were fetched but skipped.
   - `skipped_remakes` indicates remake/short-duration filtering.
   - `skipped_no_tracked` indicates the fetched match did not include tracked participants.
3. If the daily refresh sees `matches=1 total=0W-0L solo=0W-0L flex=0W-0L`, that can be normal for Arena because daily scoreboard totals only include solo/flex ranked queues.
4. If augment/item names are missing, verify outbound access to CommunityDragon/Data Dragon from the host. The recap still works with raw IDs when static data is unavailable. Successful loads are cached for the process lifetime; a failed source is retried on the next Arena recap at least 10 minutes later.

## Esports News Troubleshooting

Expected behavior (only when `NEWS_CHANNEL_ID` is set):
- First cycle per league (`ESPORTS_LEAGUES`, default `worlds`) baselines silently: log `Baselined N events for worlds`.
- Daily schedule posts once per report day (first poll after `REPORT_DAY_START_HOUR`, or at startup if not yet posted that day). Days without matches post nothing.
- Weekly schedule posts once on Monday's report day, just before the daily one, then is edited in place during the week as TBD matchups are decided (log: `Updated weekly schedule`). If the bot is down all Monday, that week's post is skipped. Weeks without matches post nothing. Deleting the weekly message stops updates until next Monday.
- Live/game/match updates post within `ESPORTS_POLL_SECONDS` (default `60`) of lolesports.com updating.
- The deciding game has no separate "Game N" post; the series post covers it. A series post can lag up to 15 minutes if lolesports marks the match completed before the final score updates.
- Duplicate posts with identical text usually mean two bot instances share the database (e.g. an overlapping deploy or a local run against production). Stale API responses are already ignored.

If updates stop:
1. Check `!health` for the `esports` worker error count; the stall watchdog alerts in `EVENTS_CHANNEL_ID` after 5 missed polls.
2. Check `NEWS_CHANNEL_ID` for an `ESPORTS_API_KEY` alert, and logs for `[esports] Auth failure` / `[esports] Schedule fetch failed`.
   - `401`/`403` or key not set: Riot rotated the lolesports.com web key (or it was never configured). Get the current `x-api-key` header from any `esports-api.lolesports.com` request on lolesports.com (DevTools -> Network) and set `ESPORTS_API_KEY`. The alert is posted once (persisted as `esports_auth_alert_sent` in `bot_state`); a recovery message follows on the first successful poll.
   - Timeouts/5xx: transient API outage; the worker retries every cycle and keeps its snapshot, so no duplicate announcements are posted after recovery.
3. `Unknown league slug` means a typo in `ESPORTS_LEAGUES` (valid examples: `worlds`, `msi`, `first_stand`, `lec`, `lck`).
4. To force today's schedule to repost, delete the `esports_schedule_posted_cycle` row from `bot_state`. For the weekly schedule (reposts on the next Monday-report-day poll), delete `esports_weekly_schedule_posted_week`.

## Patch Notes Troubleshooting

Expected behavior (enabled unless `PATCH_NOTES_ENABLED=false`):
- Source: the leagueoflegends.com patch-notes page (`PATCH_NOTES_LOCALE`, default `en-us`). Riot has no official patch-notes API, so this reads the site's embedded page data.
- First check baselines silently: log `[patch] Baselined N patch articles without posting`. The current patch is never posted on first deploy.
- Checks every `PATCH_NOTES_POLL_SECONDS` (default `21600` = 6h, minimum `3600`); failed checks retry after `min(poll, 3600)` seconds. Riot publishes notes about every 2 weeks (Tuesdays ~18:00 UTC), so a post normally lands the same day.
- The last check time is persisted (`patch_notes_last_checked_at`), so restarts and redeploys resume the schedule instead of fetching again.
- Each new article is posted once in `EVENTS_CHANNEL_ID` (title, date, blurb, link and Riot's Patch Highlights image; log `[patch] Posted <title> (highlights image: yes|no)`). Posted articles are tracked in `patch_notes_seen`. Articles older than 7 days are never posted (e.g. after long downtime).
- Mid-patch updates to an already-posted article are not re-posted.

If posts stop or look wrong:
1. Check `!health` for the `patch` worker error count; the stall watchdog alerts in `EVENTS_CHANNEL_ID` after 4 missed polls (24h by default).
2. Logs with `PatchNotesParseError` (`no __NEXT_DATA__ payload` / `contained no patch articles`) mean leagueoflegends.com changed its page structure; `src/patch_notes_logic.py` needs updating.
3. A post without the image went out as text with the link preview. `[patch] Could not read article` means the article page couldn't be read; `[patch] Discord rejected the highlights image (HTTP n)` means Discord refused the image. With neither line, the article had no image under Patch Highlights (check whether Riot changed the article layout). A rate limit or Discord server error on the image post is raised instead, and the next check posts the article.
4. To re-post the latest patch, remove its id/URL from the `patch_notes_seen` JSON in `bot_state` and delete `patch_notes_last_checked_at` (the next check then runs right after restart). Deleting `patch_notes_seen` entirely re-baselines silently instead.

## Daily Scoreboard Duplicate Message Guard

Symptom:
- A new daily leaderboard message appears instead of updating the tracked one.

Current behavior:
- Transient Discord API fetch failures (`discord.HTTPException`) no longer clear tracked message IDs.
- Tracked message state is cleared only when Discord returns `NotFound` or `Forbidden`.

Troubleshooting:
1. Check logs for `NotFound`/`Forbidden` while fetching tracked daily/weekly messages.
2. Verify bot permissions in `DAILY_REPORT_CHANNEL_ID` still allow reading message history and editing messages.
3. If IDs were previously reset due to old behavior, run `!Daily` once to re-anchor tracked message IDs.

## Stalled Worker Alerts

Symptom:
- `Worker <name> appears stalled` in `EVENTS_CHANNEL_ID`.

Thresholds (no successful cycle for):
- `refresh`, `rank`: `max(90, max(30, DAILY_REFRESH_SECONDS) * 3)` seconds
- `recap`: `max(90, max(30, MATCH_RECAP_POLL_SECONDS) * 3)` seconds
- `backfill`: `BACKFILL_STALE_THRESHOLD_SECONDS`, or `max(300, max(120, DAILY_REFRESH_SECONDS * 2) * 6)` when unset/0
- `esports`: `max(300, max(30, ESPORTS_POLL_SECONDS) * 5)` seconds
- `patch`: `PATCH_NOTES_POLL_SECONDS * 4` seconds (24h by default)

A worker that never finished a cycle is measured from process start, so one stuck in its first cycle also alerts.

Actions:
1. Search the logs for `[diag]` lines right after `[health] Worker stall alert sent for <worker>`: every alert logs a stack dump of all threads and asyncio tasks, showing the line each one is waiting on (e.g. a DB call or a `wait_for`).
2. Check `!health` for that worker's error count and latency.
3. Search logs for `[<worker>] Unexpected` errors.
4. A recovery message posts automatically after the next successful cycle. Alert state is persisted as `worker_stall_alert_sent::<worker>`, so restarts don't repeat alerts.

Known incident (2026-10-26): the role-baseline rebuild's server-side cursor stalled mid-FETCH and, behind a rebuild lock, froze every scoreboard build and the recap worker's post-recap sync. Fixed in #17: paged reads, baselines never block callers (120 s rebuild limit), DB connect/pool timeouts.

## LP History Analysis

`lp_history` stores every rank/LP change the rank worker sees (one row per change; history starts with the deploy that added it). Single games have `won` set; rows with `won IS NULL` are dodges/decay (`wins_delta = losses_delta = 0`), several games between polls, or season resets. Example: average LP per win and loss by month for one player (run read-only):

```sql
SELECT date_trunc('month', observed_at) AS month, queue_type,
       count(*) FILTER (WHERE won) AS wins, round(avg(lp_delta) FILTER (WHERE won), 1) AS avg_lp_win,
       count(*) FILTER (WHERE won = false) AS losses, round(avg(lp_delta) FILTER (WHERE won = false), 1) AS avg_lp_loss
FROM lp_history
WHERE lower(riot_id) = lower('NoxVain#EUW')
GROUP BY 1, 2 ORDER BY 1, 2;
```

## PUUIDs After a Riot API Key Change

Riot encrypts PUUIDs per API key project. A new key project (as in Feb 2026) gives every player a new PUUID, while cached match payloads keep the old ones, so lookups by PUUID miss older games. `src/puuid_remap.py` fixes this in the background 5 minutes after startup:

- It scans the cache (paged), maps each tracked player's old PUUID to the current one by Riot ID, and rewrites the payload text in Postgres.
- It logs `[puuid] Remapped old PUUIDs: players=… rewritten=… scanned=…`, or `[puuid] Skipping <riot id>: …` for ambiguous players (more than one old PUUID, or an old PUUID shared by two tracked players). Those players are left as they are.
- Afterwards it stores `puuid_remap_fingerprint` in `bot_state` and doesn't run again until the tracked players or their PUUIDs change.
- On failure (`[puuid] PUUID remap failed; will retry on next startup`), it retries on the next restart. Re-running the rewrite is safe.
- To force a re-run, delete the `puuid_remap_fingerprint` row and restart.

The first run on 2026-10-26 data: 12,415 cached matches, one old PUUID for each of the 18 tracked players, no ambiguities. Rewriting about 12k payloads creates dead tuples in Postgres that autovacuum reclaims.

## Player Match Stats

`player_match_stats` holds one row per tracked player per cached match. It's built from `match_info_cache` by a background loop (`src/match_stats.py`), with no Riot requests. It's meant for analysis (`!analyze`, `!records`, weekly belts, and later `!vs`).

`!analyze Name#Tag [months] [solo|flex] [role]` (commands channel, anyone can run it) reads one player's last 3 months from this table (1-12 with `months`) and logs `[analyze] Sent <queue> analysis for <riot id>: months=… role=… games=… strengths=… tips=…` (`role=all` unless the player asked for one role). The player's games and the group baseline are read up to the same moment, and the analysis runs in a worker thread; a failure logs `[analyze] Analysis failed for …` and replies with a safe error. If the card shows "Not enough … games", the player has fewer than 20 ranked games in that queue in the window; the card suggests `!analyze Name 12` to look a year back. Check their rows with the query below before suspecting the rules. Thresholds and wording live in `src/player_analysis.py`. The send log also reports `profile=True` when the new main-role playstyle section is present. The Last 20 games line in the header stays within the selected queue/window. Profile facts can appear with fewer than 20 games; advice retains the 20-game minimum and new comparisons require 10 measured games on each side. Partial measurements show coverage; N/A needs no API retry. The default stays three months.

`!matchup Name Champion [months] [role] [solo|flex]` reads the same table (about 30-40 ms in production) and logs `[matchup] Sent <champion> for <riot id>: games=… queue=both|solo|flex months=… role=… matchups=<with 3+ games>/<opponents> lp_games=<games with an LP change> lp=<net LP>.`; `[matchup] Could not read LP history; sending without LP: …` means the card went out without its LP line, or `[matchup] Too few games for …` when there are fewer than 5 games on the champion. `[matchup] Lookup failed for …` is a database error; the player gets a generic error with a request ID. The default is 12 months because over 3 months even a main champion rarely meets one opponent 3 times; a card can still say "Not enough games against one opponent yet" when the games are spread over many opponents.

`!championpool Name [role] [solo|flex] [months]` reads the same rows and logs `[championpool] Sent pool for <riot id>: games=… queue=solo|flex months=… role=… champions=<played> listed=<with 3+ games> shown=<rows on the card> portraits=<with a portrait>/<shown> lp_games=<games with an LP change>.`. `shown` is at most 20 and lower only if the card would pass Discord's 4,000-character limit. `[championpool] Portrait lookup failed; using names: …` and `[championpool] Could not read LP history; sending without LP: …` mean the card still went out, with names only or "no LP yet". `[championpool] No champion with enough games for …` is the one-line reply when no champion has 3 games in the window, and `[championpool] Lookup failed for …` is a database error (the player gets a generic error with a request ID).

- The loop starts once the PUUID remap is done (about 5 minutes after startup), then runs every 10 minutes.
- Logs: `[stats] Player match stats full sync: rows=… matches=… new=… elapsed=…` for a full rebuild, and an `incremental sync` line only when new matches were cached. Failures log `[stats] Player match stats sync failed; retrying next pass: …`.
- A full rebuild happens on the first run, when a player is added or removed, when PUUIDs change, or when `STATS_VERSION` is bumped. It rewrites tracked players' rows and deletes nothing: rows of removed players (and of PUUIDs from an old Riot key) stay, and every reader joins `tracked_players` or filters by a tracked PUUID, so they're hidden until the player is added again. Rows of a player removed before a `STATS_VERSION` bump keep their old columns (NULL in new ones) until a rebuild after they're re-added.
- In production on 2026-10-27, a full rebuild of 12,426 cached matches took 140 s and gave 16,411 rows (about 12 MB; bot memory peaked at 197 MB). A local copy of the same data took 24 s, so expect production to be several times slower than a local test. A per-player year query takes about 1 ms.
- To force a rebuild, delete the `player_match_stats_fingerprint` row in `bot_state`. The table can always be rebuilt from the cache, so it's safe to truncate.
- Example (read-only): champion records for one player over the last year of ranked games:

```sql
SELECT s.champion_name, count(*) AS games, sum(s.win::int) AS wins
FROM player_match_stats s JOIN tracked_players t ON t.puuid = s.puuid
WHERE lower(t.riot_id) = lower('NoxVain#EUW') AND s.queue_id IN (420, 440) AND NOT s.remake
  AND s.game_end_at > now() - interval '365 days'
GROUP BY 1 ORDER BY 2 DESC;
```

## Records

`!records` and `!records Name` (alias `!record`; commands channel, anyone can run them) read all ranked rows (Solo/Duo, Flex, ranked 5v5; no remakes) from `player_match_stats` in pages of 1,000 and log `[records] Sent group records: games=… matches=…` or `[records] Sent personal records for <riot id>: games=… matches=…` (`games` counts player-games, `matches` unique matches).

Recaps of ranked games check for new group records and personal bests before posting:

- Each check logs `[records] Checked <n> ranked match(es) against <games> stored games: new_records=<k> (<category> <riot id> <value> (was <old>), …) personal_bests=<k> (…).`
- A failure or a check slower than 10 seconds logs `[records] Record check skipped; recap posts without it: …` and the recap goes out without record or personal-best lines. While the stats table rebuilds after a `STATS_VERSION` bump (about 140 s after the deploy), the reason is `player_match_stats is rebuilding (built v<old>, need v<new>)`.
- The worker then stores the recap's ranked games in `player_match_stats`; if that fails it logs `[records] Could not store recap games …` and the stats sync adds them on its next pass.
- No record lines are posted while fewer than 200 ranked games are stored (fresh install), and no personal-best lines for a player with fewer than 50 stored ranked games.
- Personal records cover every category on the `!records Name` card, the bad ones too: most deaths, most damage taken and longest game get their own wording (`💀 Most deaths yet: 22 (was 21 on …)`), the rest read `📈 Personal best`. A player who sets a group record gets no personal line for that same category (the group line already shows it); their personal records in other categories, and other players' personal records in the same game, still post. The `personal_bests=` count in the log includes the bad ones.
- A replay of the 12 months to 2026-10-27 gave 8 recaps with record lines (13 lines) out of 3,412 ranked matches. A replay of the year to 2026-10-28 gave 75 personal-best lines in 70 recaps (at most 4 in one recap), about 6 a month. Since 2026-11-27 every category counts: a replay of the 90 days to then gave 22 personal lines instead of 14 out of 861 ranked player-games, never more than 2 in one recap.

Pentakills come from the `penta_kills` column, added with `STATS_VERSION` 2. The first stats pass after that deploy rebuilds every row (140 s in production on 2026-10-27); until it finishes, the pentakill line is missing from `!records`. Kills in a row come from `killing_spree` (`STATS_VERSION` 4, 2026-10-29) and are missing from `!records` until that rebuild finishes. The enemy jungle minions and buffs stolen records (in "Farm and objectives") come from `enemy_jungle_camps` and `buffs_stolen` (`STATS_VERSION` 5) the same way, and pink wards from `control_wards_placed` (`STATS_VERSION` 7, 2026-10-31): until that rebuild finishes, the pink wards record and Wrapped's pink-ward awards are missing. Objective damage comes from `objective_damage` (`STATS_VERSION` 8, 2026-11-01) and is missing from `!records` until that rebuild finishes.

## Inter Alerts

A ranked recap card gets one `⚠️ Inter alert` line per team at the bottom when an untracked teammate had 7+ deaths (at least 3 per 10 minutes), KDA 0.6 or lower, and at least 4,000 gold and 30% behind their lane opponent (supports: 2,500 gold behind, no share), in a Solo/Duo or Flex game of 15+ minutes.

- Each alert logs `[recap] Inter alert for <match id>: <ROLE> <champion> -<gold>g.`
- If any tracked player's PUUID didn't resolve that cycle, alerts are skipped for the cycle: `[recap] Skipping inter alerts this cycle: <n> tracked player(s) unresolved.` The recap still posts.
- A replay of the 90 days to 2026-12-10 gave 35 alerts in 654 tracked ranked games (5.4%, about 2.7 a week; 33 on losses, 3 in games under 20 minutes), against 9 under the previous rules (20+ minutes, 10+ deaths, KDA 0.5, 35%). Supports need only 2,500 gold behind, without the 30% share (2026-12-07): the share almost always asked more than 2,500 of a support, and in the 2026-12-07 replay it blocked only one game, a 1/10/4 Zyra 3,638 gold (32%) behind. The rules are constants at the top of `src/teammate_alert.py`.

## Weekly Title Belts

The belts card for a report week posts in `EVENTS_CHANNEL_ID` about 20-30 minutes after the week closes (Monday 06:00 Oslo in production), from that week's ranked rows in `player_match_stats`. LP Climber and LP Donor come from `lp_history` instead.

- Logs: `[belts] Posted weekly belts for <start>..<end> in channel <id>: belts=… defended=… games=… player_games=… players=… lp_players=….` `games` counts each game once; `player_games` counts it once per tracked player in it; `lp_players` is how many players had an LP total that could be used. A week where nobody played 3 ranked games logs `[belts] No belts for week …` and posts nothing.
- LP belts: a player's LP is left out for a week with fewer than 3 observed games, a reset (a win/loss counter going down) or a change with no LP delta. LP is timed by when the rank worker saw it (within about 5 minutes of the game), so a game ending just before Monday 06:00 can land in the next week. `[belts] Could not read LP history; posting without the LP belts: …` means the card went out without them, and their defended streaks start over.
- The very first run stores the last closed week's holders and logs `[belts] First run: …`; the first card posts the following Monday, so defended marks work from the first card.
- `[belts] Channel … not available; retrying next check.` or `[belts] Weekly belts check failed; retrying next check: …` retry every 10 minutes. The week is stored before sending, so a send that fails after that is not retried.
- To repost a week (e.g. after fixing a bug), set `weekly_belts_state` back to the previous week's value, or delete it to start over from a silent baseline (defended streaks reset).
- The belt columns came with `STATS_VERSION` 3, whose deploy rebuilds every row (about 140 s). Ping counts only exist in newer payloads; older rows have NULL and never win a belt.

## Poro Wrapped

The group Wrapped posts once in `EVENTS_CHANNEL_ID` on 11 December between 17:00 and about 17:10 Oslo (the task checks every 10 minutes), covering 1 January until 17:00 that day. Games from then to the end of December count in no Wrapped. `!wrapped Name` is open from then until 31 January.

- Logs: `[wrapped] Posted Wrapped <year> in channel <id>: cards=… games=… players=… arena_games=… aram_games=….` (`arena_games` counts Arena games with a placement, which the Arena duo lines are built from) and `[wrapped] Sent Wrapped <year> for <riot id>: …`.
- Wrapped is a surprise: until the group post has gone out (`poro_wrapped_posted_year` is this year) and before February, `!wrapped` gets no reply for anyone, admins included, and logs `[wrapped] Ignored !wrapped: Wrapped isn't open …`. There is no preview in Discord; check the cards with a local read-only render instead.
- `[wrapped] Channel … not available; retrying next check.` and `[wrapped] Wrapped check failed; retrying next check: …` retry every 10 minutes. If the bot is down at 17:00, the post goes out at the first check after startup (until the end of January).
- The year is stored in `poro_wrapped_posted_year` before sending, so a send that fails after that is not retried. To repost, delete that key; the next check posts again.
- Arena 3x6 placements came with `STATS_VERSION` 6 (the deploy rebuilds every row, about 2 minutes); before that, only queue 1700 Arena games had a placement. Queue 1740 (also six teams of three, not in Riot's queue list) counts as Arena since `STATS_VERSION` 9, whose rebuild fills its placements.
- ARAM Mayhem (queue 2400) never reaches the bot: Riot keeps Mayhem matches private (403 from match-v5, left out of match ID lists; RiotGames/developer-relations#1109), so they're missing from recaps, scoreboards, records and Wrapped. Queue 2450 (`KIWI_JADE`, a Howling Abyss event) does come through and shows as `ARAM event`.

## Match Cache Retention

Production runs with `MATCH_CACHE_RETENTION_DAYS=0` (set 2026-10-27), so cached matches are never deleted. The cache is the bot's only complete match history:

- Riot's match list for a player covers only recent games (for Freshwhite#EUW, about 950 games back to Feb 2026). Older games can still be fetched by match ID, but nothing lists them any more.
- Riot deletes match data after about two years (a June 2024 game returns 404). The cache still has games back to March 2024.
- Retention counts from when a match was cached (`updated_at`), not when it was played. With the 730-day default, the first deletions would have started on 2028-02-17, removing the 2024 games for good.

Cost: the `match_info_cache` table is ~705 MB on disk and grows with every cached game. Disk is cheap on Railway, and memory barely changes: baselines read only the newest `BASELINE_MATCH_LIMIT` (5000) payloads, and Postgres keeps mostly recent data in memory. The refresh worker still logs `Match cache cleanup complete: deleted=0, retention_days=0` every hour. To turn deletion back on, set a positive number of days; the code default is still 730 for self-hosters.

## Memory & Hosting Cost

On Railway, memory is almost the whole bill (Sep-Oct 2026: memory ~97% of project cost; CPU and egress are cents). Since the fixes below (2026-10-26) the bot runs at ~75-140 MB (previously 1.2-4.8 GB); Postgres (~600-735 MB) is now the larger share.

- Role baselines (every 12h) and `!backfill` read cached match payloads in pages: the newest match IDs first, then `MATCH_PAYLOAD_BATCH_SIZE` (50) payloads per short primary-key query (`src/db/cache.py`), keeping only the per-minute numbers they need. (A server-side cursor did this until #17; it stalled mid-FETCH in production on 2026-10-26.) Loading all 5000 payloads at once used to peak at ~1.2 GB of Python objects (synthetic benchmark: 1247 MB -> 41 MB for 5000 matches, identical baselines).
- Both run in a worker thread, so the event loop (recaps, scoreboards, commands) isn't blocked.
- After each baseline rebuild or backfill, `src/runtime/memory.release_freed_memory()` runs `gc.collect()` and glibc `malloc_trim(0)` so freed memory goes back to the OS instead of staying resident (and billed).
- Railway variable `MALLOC_ARENA_MAX=2` limits glibc per-thread arenas (less fragmentation from `asyncio.to_thread` workers).
- Check usage with `railway usage projects --project "Riftwatcher Poro"` and `railway metrics --since 7d --memory`. A per-service memory limit (e.g. 512 MB, well above the ~140 MB steady state) is an option to cap surprises.

## CI & Deploy

Current behavior:
- GitHub Actions workflow `Python CI` (`.github/workflows/test.yml`) runs `python -m pytest -q` on the Python version in `.python-version` (same as Railway) for pushes and pull requests to `main`.
- Dependencies are pinned exactly in `requirements.txt` (runtime, installed on Railway) and `requirements-dev.txt` (adds pytest). Dependabot opens weekly grouped PRs for pip and GitHub Actions updates; merge them once CI is green. Python upgrades are manual: change `.python-version`.
- CI has no deploy job. Railway builds and deploys the service from the connected repository based on the Railway service settings.
- Railway service settings (start command `python -m src.app`, restart policy `ALWAYS`) are managed as Infrastructure as Code in `.railway/railway.ts`. Railway stops reading `railway.json` (Config as Code) on 2026-12-01; this service was migrated off it on 2026-10-25. Service variables are `unmanaged`: they live only in Railway, never in the repo. `Procfile` (`worker: python -m src.app`) covers Procfile-based hosts.
- Changing Railway settings: edit `.railway/railway.ts`, then run `railway config plan` and `railway config apply` from the repo root (Railway CLI 5.42.1+, linked with `railway link`). The TypeScript SDK must be installed locally first: `npm install railway --no-save` (`node_modules/` is git-ignored; don't commit a root `package.json`, which could make Railway's builder treat the repo as Node). Merging to `main` does not apply IaC changes by itself.
- Git Bash quirk: the SDK finds the CLI through the `_` environment variable, which Git Bash points at npm's wrapper script. Run `plan`/`apply` from PowerShell, or prefix with `env _="<path to railway.exe>"`.

Implication:
- Check that the CI run is green before merging to the branch Railway deploys from.
- Only one instance should run against a database at a time (see duplicate-post notes in the esports section).

## Health Triage Checklist (`!health`)

Check in this order:
1. `DB: ok`
2. `Workers` line shows `<worker>: <ok>ok/<err>err (<last>ms last/<avg>ms avg/<max>ms max)` for `refresh`, `rank`, `recap`, `backfill` (plus `esports` and `patch` when enabled), with ok counts increasing and low errors. `patch` only runs every few hours, so `0ok/0err` shortly after a restart is normal.
3. `Backfill cursors active` and `Backfill max offset` are not growing unexpectedly for long periods. Most of the time every player should be resting: the backfill `Cycle summary` ends with `resting=N/N`, and a finished pass logs `[backfill] History fully cached for <riot id> (<n> matches); next pass in 7 days.` To force a new pass for a player, delete their `backfill_done_at::<riot id>` key in `bot_state`.
4. `Match cache entries` is sensible for current activity.
5. `Gamer Score baselines` shows roles/samples once built (`not yet built` right after startup is normal). Each weekly scoreboard build logs `[poro] Weekly report built: players=N with_role=M baselines=yes|no week=YYYY-MM-DD` (the week's Monday; last week's board is built once per rollover and logs `[weekly] Previous-week board shows week YYYY-MM-DD (message N).`, while `[weekly] Could not update the previous-week board; retrying on the next update: …` means only the top message is behind); `with_role` below `players`, or `baselines=no`, means some weekly scores fall back to win rate only.

`/health` returns the same report but only answers in `EVENTS_CHANNEL_ID` (elsewhere it replies privately with a pointer). If `/health` is missing, an Administrator should run `!sync` once.

Fast diagnosis patterns:
- `DB: down`: investigate DB connectivity/credentials first.
- Worker errors rising with no cycle growth: inspect logs for failing external API/channel access.
- Recap issues with healthy DB: verify `MATCH_RECAP_CHANNEL_ID` permissions and Riot API health.
- Command errors show a short reason plus `ref <id>`; search the logs for that ref to get the full exception.

## Local Testing & Smoke Checks

For developers running a local instance for testing:

1. **Environment**: Ensure all required variables from `README.md` are in your `.env` (copy `.env.example`).
2. **Verify Tests**: `python -m pytest -q` (requires no active bot, DB, or real credentials; `tests/conftest.py` sets dummy values).
3. **Smoke Test Command List**:
   - `!health` (Check DB and worker cycles)
   - `!Daily` (Trigger scoreboard update)
   - `!Weekly` (Trigger weekly update)
   - `!tts status` (Verify TTS configuration)
   - `!streak Name#Tag` (Test streak routing)
   - `!profile Name#Tag` (Test player data fetch)
   - `!riottest` (Verify Riot API key and outbound connectivity)
