# Improvement Backlog

This backlog tracks work not yet implemented as of 2026-11-22.

## Source docs reviewed

- `README.md`
- `ARCHITECTURE.md`
- `OPERATIONS.md`
- `SELF_HOSTING.md`
- git history through PR #86 (2026-11-22)

## Feature Backlog

### Next up (in this order, one at a time)

Each starts with a mockup on real data for the maintainer to approve, and needs no new Riot requests.

Nothing queued; pick from Later.

### Later

No new Riot requests:
- Poro Wrapped peak rank: needs a full year of `lp_history` (recorded since 2026-10-26), so from Wrapped 2027.
- Daily awards on the daily scoreboard: Clutch of the day (best KDA in a win) and Grey screen of the day (most time dead in one game). Mocked up 2026-10-27; left out for now. The daily MVP is already the scoreboard's ⭐.
- Head-to-head command (`!vs Name1 Name2`) for day/week.
- Party synergy stats for duo/trio combinations (self-join on `match_id`; `!analyze` already finds the best duo partner).
- Nemesis: the enemy champion each player loses to most across all their champions (`!matchup` already shows the worst lane matchups for one champion).
- Recap highlight lines from challenges (Baron/Dragon steal, outnumbered kill, ally saved, flawless ace, perfect game).
- Group ban stats ("the group's most hated champion").
- Win rate by keystone and summoner spells, possibly as an `!analyze` finding.
- Riot server maintenance and incident notices for the platform, from the status endpoint the API-key check already calls.
- Login backoff: when Discord refuses the login (429 / Cloudflare 1015), wait before retrying instead of letting the process exit and Railway restart it every ~13 s (2026-11-22 incident, `OPERATIONS.md`). Put off by the maintainer on 2026-11-22 ("not now"), not declined.

Few Riot requests (check the shared 100 per 120 s budget first):
- Champion mastery milestone callouts and `!mastery` (champion-mastery-v4, about one request per player per day).
- Weekly free champion rotation post (champion rotations endpoint, one request per week).
- Clash reminders before Clash weekends (clash-v1 tournaments, one request per day).
- Live game callouts ("NoxVain and Freshwhite just started Flex, Lux + Jinx") from spectator-v5. Costs about one request per player per poll, roughly a fifth of the budget at a 2-minute poll; only worth it at a slow poll for recently active players.

Bigger or less certain:
- Prediction game for day record guesses.
- Seasonal month-long points race.
- Clip/quote of the day in recap flow.
- Weekly boss challenge mode with success/fail announcement.

Considered and skipped:
- Match timelines (gold diff at 15, first death time): one extra request per match and large payloads, against the memory budget.

### Unused match data

Checked 2026-10-27 against the 12,426 cached matches. These fields are in the cached payloads but not yet extracted into `player_match_stats`:

| Field | Cached matches with it |
|---|---|
| Ping counts (`enemyMissingPings`, `allInPings`, `dangerPings`, `onMyWayPings`, ...) | 12,422 |
| `challenges` (~100 stats: `skillshotsDodged`, `epicMonsterSteals`, `outnumberedKills`, `saveAllyFromDeath`, `flawlessAces`, `perfectGame`, ...) | 12,120 |
| `totalTimeSpentDead` | 12,422 |
| Team `bans` | 12,422 |
| `perks` (runes) and summoner spells | 12,422 |
| Atakhan and other team objectives | 9,137 |

## Recently Completed (Removed From Backlog)

### 2026-10-25 to 2026-11-16

- Match recaps:
  - Inter alert thresholds (2026-12-10): games of 15+ minutes, 7+ deaths, KDA at most 0.6 and 4,000+ gold and 30% behind (supports keep 2,500+ gold with no share); the death-rate rule stays. No extra Riot requests. A 90-day replay flagged 35 of 654 tracked ranked games (5.4%), up from 9 under the previous rules. Thresholds from Arnold's #97.
  - LP gain/loss on Solo/Duo and Flex lines from the rank worker's existing polls (no extra Riot requests); edited into posted recaps; before-and-after LP and both ranks on promotions/demotions.
  - Backfill rests a player for 7 days once a pass finds their whole history cached, instead of starting over at once (it re-read ~1,000 cached matches per player all day, cached nothing, and caused every Riot 429 on 2026-10-30/31).
  - Recaps Discord refuses with a 429 or 5xx (2026-10-31: a Cloudflare block lost one) are held back and re-posted on later cycles for up to 3 hours, instead of being lost.
  - Components V2 cards: one card per match with a result-coloured edge, compact header (queue, result, game length) and bold stat lines; plain-text fallback if Discord rejects a card; LP edits target the player's card component under an edit lock.
  - Champion portraits as application emojis named after the champion (`!champdisplay name|icon|both`, default portraits, name fallback); per-player result only in mixed-result games.
- Memory and reliability:
  - Baseline/backfill payloads read in pages (bot memory ~75-140 MB, down from 1.2-4.8 GB); freed memory returned to the OS; `MALLOC_ARENA_MAX=2`.
  - Baselines never block scoreboards or recaps (background rebuild, 120 s limit); one build at startup.
  - DB connect timeout, keepalives and pool wait limit; stall alerts log stack dumps and also catch workers stuck in their first cycle.
- Platform:
  - Python 3.14 (Railway and CI via `.python-version`), exact dependency pins with `requirements-dev.txt`, Dependabot for pip and GitHub Actions, actions v7.
  - Railway settings moved from `railway.json` to Infrastructure as Code (`.railway/railway.ts`).
  - `main` protected by a ruleset (PR + passing `test` check; admin bypass).
- Data:
  - `lp_history` table records every observed LP change for later analysis.
  - Old PUUIDs (from before the Feb 2026 Riot key change) in cached matches are rewritten to current ones by Riot ID, so all cached games are found by PUUID again.
  - Expanded `!analyze` (Arnold's #46): a Last 20 games line in the header, a "How you play" section with main-role playstyle facts, and conservative recent-vs-earlier trends per champion and role. Missing measurements stay N/A; repeated metric topics are filtered; zero new Riot requests.
  - Cached matches are kept forever in production (`MATCH_CACHE_RETENTION_DAYS=0`): the cache holds history Riot no longer serves.
  - `player_match_stats`: per-player match numbers extracted from the cache in the background (no Riot requests), the data layer for player analysis.
  - Poro Wrapped: group year-in-review post in the events channel on 31 December at 18:00 (headline, Poro Awards with banter, ranked records of the year, ARAM and Arena, everyone's rank) and `!wrapped Name` from that post until the end of January (secret before then: no reply, not in `!help`). Arena 3x6 placements are now stored (`STATS_VERSION` 6).
  - Wrapped Arena: most damage taken in a game (2026-11-02), next to most damage in a game.
  - Wrapped ARAM and Arena (2026-11-02): ARAM adds most damage and most deaths in a game and win rate together vs alone; Arena adds the Arena God chase (different champions with a 1st place), deepest champion pool, highest damage/min and the duo of the year / best duo (teammates by shared placement). Personal cards add ARAM KDA and damage/min and Arena teammates. No new columns or Riot requests.
  - Arena queue 1740 (2026-11-02): six teams of three like 1750, missing from Riot's queue list, so its games had no placement, said "Queue 1740" in recaps and were left out of Wrapped's Arena section. Now Arena 3x6 everywhere (`STATS_VERSION` 9 refills placements). Queue 2450 (`KIWI_JADE`, Howling Abyss) is labelled `ARAM event` and counts as ARAM in Wrapped. ARAM Mayhem (2400) can't be tracked: Riot keeps it private.
  - Wrapped's "Where everyone ended up" shows each player's Solo/Duo rank (2026-12-11), or Flex only for a player without one. It took the higher of the two, so a Flex rank stood in for Solo/Duo in the first post (11 December).
  - `!championpool Name [role] [solo|flex] [months]` (2026-12-10): one player's ranked champions with 3+ games, most played first, up to 20 rows on one card (layout and row count picked by the maintainer from two mockups): role, games, win rate, net LP, KDA, CS/min, gold vs lane opponent at game end, damage per minute and kill participation. GD@15 was asked for but needs a Riot timeline request per game, so the card uses the game-end gold gap. Last 12 months of Solo/Duo by default. No new Riot requests or columns.
  - Inter alert (2026-12-07; first shipped as "Teammate alert" in #92 and renamed by the maintainer the same day): one `⚠️ Inter alert · Bot Jhin · 2/14/2 · −10,017g vs lane` line per team at the bottom of a ranked recap card for an untracked teammate with 10+ deaths, KDA 0.5 or lower and 4,000+ gold (35%) behind their lane (supports: 2,500+ gold, no share, since the same day: the share blocked a 1/10/4 Zyra at 32%). Reworked from Arnold's #90 (closed): one line per team instead of one under each duo partner, stricter rules (1.1% of games in a 90-day replay instead of 7.4%) and wording picked by the maintainer from three mockups.
  - Patch notes show Riot's Patch Highlights image (2026-12-07) instead of the changed champion and item lists, chosen by the maintainer from two mockups on 26.23. The image comes from the article page the bot already read; Discord loads it from Riot's CDN. Image parsing reuses Arnold's work from #89 (closed).
  - Poro Wrapped moved to 11 December at 17:00 (2026-12-11, the maintainer's call): it covers 1 January until the post, so games in the rest of December count in no Wrapped. `!wrapped Name` still opens with the post and closes at the end of January.
  - Recap personal-record lines for every record category (2026-11-27), the bad ones too: `💀 Most deaths yet`, `🛡️ Most damage taken yet`, `⏳ Longest game yet`, plus Personal best lines for damage share, gold and the jungle records. Prompted by Tamarin's 57-minute game getting no line. A 90-day replay: 22 lines instead of 14, at most 2 per recap.
  - `!matchup` shows net LP on the champion (2026-11-22), from `lp_history` paired with games when the command runs (same rule as the recap LP edits; no new column). LP history starts on 2026-10-26, so the card says how many of the games have LP.
  - `!matchup Name Champion [months] [role] [solo|flex]` (2026-11-22): one player's stats on one champion and up to 3 best and 3 worst lane matchups (3+ games each; best won at least half, worst lost more than half), from `player_match_stats`. Last 12 months of Solo/Duo and Flex by default; a real-data check showed 3 months left almost every card without matchups. No new Riot requests or columns.
  - Weekly scoreboard keeps last week's final board (2026-11-16) in a message above the current week, like the daily board's previous day. It is built from stored daily stats when the week rolls over, so it also shows straight after the first deploy.
  - Docs (2026-11-16): `SELF_HOSTING.md` now names every setting, as `CONTRIBUTING.md` asks (11 were missing), and a test fails when a setting the code reads is missing from `README.md`, `SELF_HOSTING.md`, `.env.example` or `AGENTS.md`. This file's header was still dated 2026-10-27 and PR #25.
  - Removed the in-memory report text cache (2026-11-16) with `REPORT_CACHE_SECONDS`, the `bypass_cache` flag and the "Report cache active" line in `!health`. Every worker bypassed it and it was never hit in 13 days of logs; only a second `!Daily` within two minutes could use it, which now rebuilds from Postgres in about 250 ms.
  - Cleanup (2026-11-16): the six worker loops in `runtime/workers.py` share one loop (`_run_worker_loop`) and one startup-jitter helper; each worker now only supplies its cycle, its interval and its error wording. No behaviour change: the pinned tests pass unchanged.
  - Tests (2026-11-15): the six worker loops in `runtime/workers.py` are pinned by tests (startup jitter, request ID, counting a cycle, a failed cycle, intervals, shutdown, and each worker's missing-channel case), ahead of sharing one loop between them. Test coverage of that file went from 50% to 97%.
  - Cleanup (2026-11-15): `PoroService` lost four methods that only forwarded to functions in `services/` and were called only by the service itself (or one test): `rows_to_ranked_results`, `get_players_ordered_by_oldest_stats`, `get_leader_badges_by_player`, `format_report_from_results`. The three that workers and commands call through the service stay. No behaviour change.
  - Cleanup (2026-11-15): `commands/routing.py` lists each command once (`BARE_COMMANDS`, `ARGUMENT_COMMANDS`) and matches with one helper; each command constant used to appear 4-8 times across two functions. A test now fails if a command constant isn't routed. No behaviour change.
  - Cleanup (2026-11-15): counting a match toward a player's day now happens in one place. `scored_bucket_today` and `count_participant_game` in `report_logic.py` replace the same 25-line loop body in the full refresh (`riot_api.py`) and the `!Daily` quick refresh (`services/refresh.py`). No behaviour change.
  - Cleanup (2026-11-15): `player_daily_stats.arcade_wins` / `arcade_losses` are no longer written or selected. They were always 0 (one non-zero row, from 17 February) and nothing read them. The columns stay, so no migration. No behaviour change.
  - Cleanup (2026-11-15): removed the `db_enabled` flag. `DATABASE_URL` has been required since February, so the flag was always true and the "no database" side of about 40 branches could never run. `tests/test_discord_bot_wiring.py` now checks the keyword arguments in `src/discord_bot.py`, which the tests don't import. No behaviour change.
  - Cleanup (2026-11-15): one `DISCORD_MESSAGE_LIMIT` (was defined four times and written as `2000` six more), one `player_name` helper (was three identical `_name` copies) and one `new_worker_stats` (was six dictionary literals). No behaviour change.
  - Cleanup (2026-11-15): removed code nothing ran: `with_derived_performance`, `GAMER_SCORE_WIN_WEIGHT`, `PoroService.LEADERBOARD_BADGES`, and the test-only wrappers `diff_events` and `match_accent`. No behaviour change.
  - Cleanup (2026-11-15): one `performance_totals_from_row` and `mode_records_from_row` in `report_logic.py` replace five hand-written copies of the 22-field stats dictionary (scoreboards, `!score`, `!profile`, the `!Daily` quick refresh). No behaviour change.
  - Weekly title belts: LP Climber, LP Donor and Gold Magnet (2026-11-15, from ArnoldGonczlik's #69). The LP belts go to the biggest net LP gain and loss over Solo/Duo and Flex together, from `lp_history`; Gold Magnet is gold per minute. No new Riot requests, columns or settings.
  - Gamer Score Wilson z lowered from 1.40 to 1.00 (2026-11-02) after a balance check on every stored player-day and week: the order was sound but no day ever reached 80. Short winning streaks gain the most (2-0 about +15, 4-0 about +11), long sessions 2-4 points; 97% of daily #1s unchanged.
  - Weekly scoreboard Gamer Score (2026-11-02): now includes role-relative performance like the daily, using each player's most-played role that week. It was win rate only, so the same games scored differently on the two boards.
  - Weekly title belts: the card's game count counts a game played together once (2026-11-02; was one per tracked player in it, e.g. 165 instead of 115).
  - Weekly title belts: "Vision Dad" is now "Vision Daddy" (2026-11-02; same `vision_dad` key, so defended streaks carry over).
  - Weekly title belts in the events channel when a report week closes: 6 Glory and 2 Shame belts by best rate among players with 3+ ranked games, ties shared, `🔁 defended` when held the week before. New `player_match_stats` columns for pings, time dead, ally saves, outnumbered kills, skillshots dodged, objective steals and herald takedowns.
  - `!remove` keeps history (2026-11-01): daily stats, per-game stats and LP history stay and are hidden (the stats sync no longer deletes removed players' rows on a full rebuild, which used to wipe them within 10 minutes of `!remove`); only the rank snapshot and recap/backfill cursors are cleared. `!analyze` group baselines and duo partners now count tracked players only.
  - Wrapped: Night Owl and Champion Ocean count ranked games only (2026-11-01), like the other awards except The Grinder; the Night Owl personal title compares night games with ranked games.
  - Recap headings leave the role out when Riot has none (ARAM, ARAM Mayhem, URF and other modes without lanes) instead of "Unknown Role" (2026-11-01).
  - `!records Name` laid out like the Hall of Fame (2026-11-01): same sections, categories and order (team damage share, gold, jungle records and damage taken were group-only), career lines, and a place on every line ("#4 of 12", or "tied group record" when someone else got there first, so both cards agree). Renamed from "personal bests" to "personal records".
  - Hall of Fame sections split (2026-11-01): Carry (now with assists), Farm and objectives (CS, gold, the new objective damage record from Riot's `damageDealtToObjectives` (`STATS_VERSION` 8), jungle records), Vision (vision score, wards placed, wards cleared, pink wards), Pain.
  - Wards placed and wards cleared in one game (Riot's `wardsPlaced`/`wardsKilled`, already stored): records between vision score and pink wards on both `!records` cards, with recap record and personal-best lines.
  - Pink wards placed (`STATS_VERSION` 7): a one-game record after vision score on both `!records` cards (with recap record and personal-best lines), and two Wrapped awards: Pink Ward Patron (most pink wards per ranked game) and Fog of War Enthusiast (most ranked games without a pink ward, among players under 0.5 a game).
  - `!records [Name#Tag]`: Hall of Fame from ranked games (Solo/Duo, Flex, ranked 5v5) with group records, streaks, pentakills and career totals, or one player's personal bests with their place in the group; recaps get one "New group record" line per record broken. Recaps also get small `📈 Personal best` lines (players with 50+ ranked games; about 6 a month). The personal card also shows CS/min and longest game; kills in a row (Riot's largest killing spree) and a deathless-games count (0 deaths) are on both cards. Jungle and objective records on the Hall of Fame (any role): enemy jungle minions and buffs stolen in one game at the end of "Farm and objectives", and career objective steals under "Streaks and career" (no separate Jungle section since 2026-10-31; the dragon and baron one-game records were dropped on 2026-11-01).
  - `!analyze Name#Tag [months] [solo|flex] [role]`: an optional role (`!analyze Name mid`) limits the whole card to that role's games.
  - `!analyze Name#Tag [months] [solo|flex]`: compact card with up to 3 strengths and 3 tips from the last 3 months (1-12 on request) of one ranked queue, each with its record; guarded by minimum samples and gaps; only the best duo partner is named.

### 2026-06 to 2026-10

- League patch-notes announcements in `EVENTS_CHANNEL_ID` (leagueoflegends.com page data; 6h default poll, restart-aware schedule, silent first baseline).
- Riot key alert: generic text (no hardcoded mention/host), `403` detection with status-v4 confirmation, automatic flag reset + recovery message.
- Arena static names: failed loads are no longer cached; retried after a cooldown.
- Recap labels for common non-ranked queues (normals, Swiftplay/Quickplay, ARAM, ARAM Mayhem, Clash, rotating modes, Co-op vs AI).
- Leaderboard badges reworked: per-minute rates with shrinkage toward the group rate, minimum games (2 daily / 3 weekly), and a Grinder badge.
- Extra streak callout tiers: 10+ wins (FINAL BOSS UNLOCKED), 10-12 losses (UNINSTALL PROTOCOL), 13+ losses (BIOHAZARD IN THE LOBBY).
- Esports news (optional `NEWS_CHANNEL_ID`):
  - daily schedule, live/game/series announcements with spoiler tags
  - weekly schedule edited in place as TBD matchups resolve
  - stale-response and duplicate-post hardening
  - `ESPORTS_API_KEY` from env with auth-failure alert and recovery notice
- Security hardening:
  - mutating commands require Manage Server/Administrator or `ADMIN_ROLE_ID`
  - all outgoing mentions suppressed bot-wide
  - raw exception text no longer echoed to Discord (safe reason + log ref)
- `/health` slash command and admin-only `!sync`; executor no longer leaks on reconnect.
- Ranked 5s (`710`) counted in the Flex bucket.
- Arena recap: damage dealt + team damage share; updated augment data source.
- Large recap batches split at player boundaries instead of truncating.
- Low-resource (NAS/IoT) hosting options (`STARTUP_PREFER_SNAPSHOT`, `BASELINE_MATCH_LIMIT`, `RIOT_REQUEST_YIELD_SECONDS`, `WORKER_STAGGER_SECONDS`, `ASYNCIO_THREAD_POOL_SIZE`).
- Backfill stall threshold raised and made configurable (`BACKFILL_STALE_THRESHOLD_SECONDS`).
- Repository renamed to Riftwatcher Poro; CI moved to GitHub Actions; LF line endings enforced via `.gitattributes`.

### Earlier

- Runtime + DB + command module split completed.
- Streak callouts moved to separate messages and TTS toggle added.
- `!tts` routing allowed in events + recap channels.
- `!profile Name#Tag` command implemented.
- `!remove Name#Tag` command implemented.
- `!backfill YYYY-MM-DD YYYY-MM-DD` command implemented (cache-only historical rebuild, up to 366 days).
- `player_daily_stats` expanded with additional performance fields:
  - assists/gold/warding/objective takedowns
  - multi-kill counters
  - kill participation numerator/denominator
- Command routing matrix tests added.
- Recap/streak separation integration test coverage added.
- Runtime reliability hardening:
  - previous-day message text corruption fixed
  - Riot 401 alert mark-on-success behavior
  - refresh cleanup state decoupled from message state
  - worker latency metrics export in `!health`
  - stalled-worker watchdog with deduped alert/recovery messages
  - transient Discord fetch failures no longer reset tracked daily/weekly message IDs
- Scoring system adjustments shipped (no Scoring V2 rewrite):
  - stricter Wilson confidence default
  - weighted performance percentile
  - performance weight ramp by game count
- Ops/docs refresh: added `OPERATIONS.md` runbook.
- Arena recap support:
  - queue `1750` formatted as Arena 3x6
  - placement/team ordering
  - named augments/items and skillshots hit/dodged
  - recap worker diagnostics for missing/skipped recaps
