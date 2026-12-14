# EPL Telegram Broadcast Production Guide

This document is the operational source of truth for the EPL Telegram Broadcast system in its current state.

## Purpose

The system publishes English Premier League updates to Telegram in Amharic using fixture data from FixtureDownload, live score scraping from public websites, and state stored in Supabase.

## System Overview

- Data sources:
  - FixtureDownload JSON feed for fixture schedules
  - BBC Sport live scores
  - Sky Sports live scores fallback
- Database:
  - Supabase Postgres for fixtures and bot state
- Delivery:
  - Telegram Bot API
- Automation:
  - GitHub Actions scheduled workflow
- Timezone:
  - Ethiopian Time (`EAT`, `UTC+3`) for all business logic

## Production Secrets

The following environment variables are required in production:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `TELEGRAM_ADMIN_ID`
- `SUPABASE_URL`
- `SUPABASE_KEY`

Notes:

- `TELEGRAM_CHAT_ID` is the default broadcast destination.
- `TELEGRAM_ADMIN_ID` is used for admin-only commands and alert routing.

## Required Supabase Schema

### Table: `fixtures`

The runtime expects the `fixtures` table to include at least these fields:

- `matchnumber`
- `roundnumber`
- `dateutc`
- `dateeat`
- `location`
- `hometeam`
- `awayteam`
- `matchgroup`
- `season`
- `hometeamscore`
- `awayteamscore`
- `broadcaststatus`
- `last_broadcast_score`
- `half_time_sent`
- `daily_sent`
- `reminder_sent`
- `live_final_sent`
- `result_sent`

The repository includes [add_broadcast_state_columns.sql](/Users/nebiyou.yirga/Downloads/ft_dd/add_broadcast_state_columns.sql) for the new broadcast-state columns.
It also includes [add_fixture_season_column.sql](/Users/nebiyou.yirga/Downloads/ft_dd/add_fixture_season_column.sql)
for the `season` column.

Expected semantics:

- `dateeat` stores the EAT-normalized kickoff datetime as a string.
- `season` separates previous and new seasons, for example `2025-26`, `2026-27`, or `2026` for the World Cup.
- `broadcaststatus` remains a compatibility/status field for coarse state.
- `last_broadcast_score` prevents duplicate goal alerts.
- `half_time_sent` prevents duplicate half-time alerts.
- `daily_sent` prevents duplicate daily schedule posts.
- `reminder_sent` prevents duplicate reminder posts.
- `live_final_sent` prevents duplicate live final-score sends.
- `result_sent` prevents duplicate result roundup posts.

### Table: `bot_state`

The runtime also expects a `bot_state` table with:

- `key`
- `value`

This is used to persist the Telegram `last_update_id` for command polling.

### World Cup analysis tables

The repository includes [add_world_cup_analysis_schema.sql](/Users/nebiyou.yirga/Downloads/ft_dd/add_world_cup_analysis_schema.sql)
for World Cup-specific analysis data. These tables live in the same Supabase project; do not create a separate database.

The schema adds proper tournament/result fields to `fixtures`:

- `result_note`
- `went_extra_time`
- `went_penalties`
- `home_penalties`
- `away_penalties`
- `winner_team`
- `source_status`
- `source_notes`

It also creates dedicated analysis tables:

- `world_cup_fixture_source_checks`
- `world_cup_teams`
- `world_cup_players`
- `world_cup_recent_matches`
- `world_cup_player_availability`
- `world_cup_group_standings`
- `match_analysis`
- `match_predictions`

`match_analysis` supports both pre-match previews and post-match recaps:

- `preview` is the pre-match analysis flow
- `recap` is the post-match analysis flow

For only score-prediction storage, run [add_match_predictions_table.sql](/Users/nebiyou.yirga/Downloads/ft_dd/add_match_predictions_table.sql)
in Supabase SQL Editor.

Run the full World Cup analysis SQL in Supabase SQL Editor, then populate source checks with:

```bash
python3 verify_world_cup_sources.py --persist
```

The verifier compares FixtureDownload against OpenFootball. Current expected state:

- FixtureDownload matches: `104`
- OpenFootball matches: `104`
- Confirmed group-stage matches: `72`
- Knockout/placeholders: `32`
- Known mismatches: `2` kickoff-time disagreements
  - Match 29: Brazil vs Haiti
  - Match 31: Türkiye vs Paraguay

World Cup match-duration rule:

- Group-stage matches are treated as 90-minute matches for result and standings logic.
- Knockout matches can go beyond 90 minutes with extra time and penalty shoot-outs.

### Table: `news_items`

The review queue for football news uses a dedicated `news_items` table.

The repository includes [rebuild_news_schema.sql](/Users/nebiyou.yirga/Downloads/ft_dd/rebuild_news_schema.sql) to create it.

Core fields:

- `source_key`
- `source_name`
- `article_url`
- `title`
- `summary`
- `story`
- `published_at`
- `review_status`
- `relevance_score`
- `translated_title_am`
- `translated_story_am`
- `content_hash`

## Runtime Execution Model

The CLI entrypoint is `telegram_broadcast.py`.

Operational responsibilities are split across modules:

- `sync.py`
- `commands.py`
- `live.py`
- `broadcasts.py`
- shared config/state helpers in `bot_config.py` and `store.py`
- agent-facing routing and result models in `orchestrator.py`, `worker_services.py`, and `service_models.py`

Each invocation runs only the mode requested on the CLI:

- `refresh`
- `commands`
- `live`
- `daily`
- `reminders`
- `results`
- `standings`
- `world-cup-recap`
- `heartbeat`
- `event` for structured agent/orchestrator input
- `news-fetch`
- `news-queue`
- `news-mark`

The `event` mode accepts a JSON object shaped like:

```json
{
  "intent": "results",
  "source": "voice",
  "locale": "am",
  "payload": {}
}
```

## Render Web Service

For the News Desk web UI on Render, use:

- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn news_dashboard:app --bind 0.0.0.0:$PORT --workers 1 --threads 2 --timeout 120 --max-requests 200 --max-requests-jitter 30`

The news workflow is intentionally human-in-the-loop:

1. `news-fetch` collects and normalizes source items
2. source items are auto-classified into `filtered` or `rejected`
3. `news-queue` shows reviewable items by default
4. `news-mark` moves items through review states such as `approved`, `translated`, and `published`

`news-mark` enforces status validation:

- Allowed statuses: `filtered`, `approved`, `translated`, `published`, `rejected`
- `published` is terminal for normal flow (only `published -> published` is allowed)
- Publishing still requires both `translated_title_am` and `translated_story_am`

Image handling for publishing with photo now includes safety limits:

- Validates remote `Content-Type` is `image/*`
- Enforces max download size (default 8MB; env `NEWS_IMAGE_MAX_BYTES`)
- Enforces max decoded pixel area (default 40,000,000; env `NEWS_IMAGE_MAX_PIXELS`)

The default initial filter is Premier League-oriented and excludes low-priority categories such as generic features, podcasts, videos, women's football, death notices (obituaries, tributes, funerals), betting tips and tipster columns, and non-target domestic leagues.

News source aggregation:

- Core sources: BBC Sport Football RSS + The Guardian Premier League RSS + Sky Sports Premier League RSS
- Opta Analyst (`opta_analyst_rss`): post-match stats articles only, one per game, Premier League and Champions League only for now. At translation:
  - Write an original Amharic analysis, 8-12 sentences (at most 1500 characters). Do not translate or follow their article; add match facts from other sources' reports.
  - Never rejected or counted as a same-event repeat.
  - It arrives without an image; do not use Opta's graphics. Use the photo from another source's report of the same match.
  - It posts first and leads its league section in the merged video.
- Club sources: available official Premier League club RSS feeds (where exposed)
- `news-fetch` now pulls from all configured sources in one run
- Source-level failures are isolated; one failing feed does not stop the whole fetch job
- Source fetches run concurrently to reduce dashboard request latency
- Per-source item caps are enforced (`NEWS_RSS_MAX_ITEMS_CORE`, `NEWS_RSS_MAX_ITEMS_CLUB`)
- Recommended low-memory defaults for Render web service:
  - `NEWS_FETCH_MAX_WORKERS=3`
  - `NEWS_RSS_MAX_ITEMS_CORE=25`
  - `NEWS_RSS_MAX_ITEMS_CLUB=10`

Important operational consequence:

- The modes are now isolated.
- Workflow orchestration determines which actions run together.

## Merged News Videos

Implemented in `youtube_digest.py`, called at the end of `process_automated_news` and by the manual `telegram-digest` workflow. These rules are settled; change them here and in `youtube_digest.py` together.

- One merged video per fetch run, never one per category. It contains every published story not yet in a video (`video_batch_id` is null, last 48 hours).
- No per-run publish cap (removed 2026-11-29; `NEWS_PUBLISH_BATCH_SIZE` no longer exists). Every translated row in the queue is published in one run, so one run yields one video.
- Minimum 3 stories in total (`MIN_MERGED_STORIES`, not lowerable by env). No maximum. Fewer than 3 pending: no video, the stories wait for the next fetch.
- Section order: Premier League, Champions League, Europa League, La Liga, Serie A, Bundesliga, other (Conference League, World Cup, anything else). Transfer gossip counts as Premier League; stories with no competition tag default to Premier League.
- La Liga, Serie A and Bundesliga stories are tagged `competition:la_liga` / `competition:serie_a` / `competition:bundesliga` from their Guardian feed (`guardian_la_liga_rss`, `guardian_serie_a_rss`, `guardian_bundesliga_rss`) or from the headline. A Champions or Europa League tag wins over a domestic-league tag.
- Scoring is identical for every league: transfer +5, injury +7, gossip +2, pre-match and post-match +0. Only Champions League and Europa League headlines get the +20 bonus. The new leagues get none, so they sort with the Premier League.
- The three league feeds skip the `INCLUDE_TERMS` club check (their stories name clubs the list does not have). Exclusion patterns still apply.
- Each section that has stories opens with a voiced intro: "the next N stories are about <competition>" (`section_intro_text`). There is no section card and no on-screen text: the intro is voiced over the section's first story image, which already carries the league logo (`_render_section_intro`). A section with no stories is skipped with no intro. N counts stories that actually rendered.
- Stories inside a section are ordered by story type (set 2026-11-28 from a YouTube analytics suggestion): injury updates, transfer and contract news, tactical or match analysis, manager quotes and press-conference drama, player comparisons and debates, financial and rules controversies. Stories of the same type keep broadcast order (`reviewed_at` ascending). The type is tagged by reading the full story text, never the title or summary alone. YouTube chapters list each section heading.
- Implementation gap: `group_by_section` in `youtube_digest.py` still keeps plain broadcast order inside a section, because no story-type tag exists in code or in `news_items`. The type order is applied today only when a video is planned by hand with the `epl-news-am` skill. Until a tag exists, the automated path does not follow it.
- After the video is sent, its stories are stamped with `video_batch_id`. A failed send leaves them unstamped and the next run retries.
- Telegram rejects uploads over 49 MB; a merge over that fails and alerts the admin.

## Broadcast Modes

### `daily`

- Intended schedule: only before the first World Cup kickoff of the day, so overnight and early-morning matchdays can still post once and only once before play starts.
- Policy rule: `current_at < first_kickoff_at`
- Query: fixtures whose `dateeat` starts with today’s EAT date and `daily_sent` is false
- Output: grouped list of today’s fixtures in Amharic
- State change: updates selected rows to `daily_sent = true`

### `reminders`

- Intended schedule: every 10 minutes
- Query: fixtures starting within the next 60 minutes and `reminder_sent` is false
- Output: reminder message in Amharic
- State change: updates sent rows to `reminder_sent = true`

### `results`

- Intended schedule: every 10 minutes
- Query: today’s fixtures where score data exists and `result_sent` is false
- Output: consolidated results roundup in Amharic
- State change: updates sent rows to `result_sent = true`
- Locking: per-day lock in `bot_state` prevents overlapping runs from sending duplicate results
- Post-step: sends `standings short` automatically when the latest kickoff match(es) of the day have final scores
- Idempotency: auto-standings post is capped to once per day via `bot_state`

### `live updates`

- Runs on the dedicated live polling workflow and when `telegram_broadcast.py live` is invoked manually
- Self-skips unless at least one fixture falls in the active window of `now - 30m` to `now + 4h`
- Reads scores from BBC first, then Sky Sports if BBC yields no usable matches
- Sends:
  - goal alerts when score changes
  - half-time alerts once per match
  - final-score alerts once per match

### `heartbeat`

- Sends a health/status message
- Can be triggered by CLI mode or by Telegram admin command

## GitHub Actions Schedule

The current scheduled workflows are `.github/workflows/broadcast.yml` and `.github/workflows/live.yml`.

Configured schedules:

- `0 3 * * *`
  - Runs at `03:00 UTC`, which is `06:00 EAT`
- `0 17 * * *`
  - Runs at `17:00 UTC`, which is `20:00 EAT`
- `0 15 * * *`
  - Runs at `15:00 UTC`, which is `18:00 EAT`
- `30 20 * * *`
  - Runs at `20:30 UTC`, which is `23:30 EAT`
- `*/10 * * * *`
  - Runs every 10 minutes
- `*/5 * * * *`
  - Runs every 5 minutes

Current workflow behavior:

- `refresh` runs on the two daily refresh schedules and on manual dispatch.
- `world-cup-analysis` runs before the World Cup evening and overnight kickoff blocks and on manual dispatch.
- `world-cup-analysis-review-reminder` runs after analysis generation and sends the admin pending drafts for the next 8 hours.
- `world-cup-analysis-publish` runs on the 10-minute schedule and posts approved previews whose kickoff is within 90 minutes.
- `world-cup-fact` runs on the `03:00 UTC` schedule and on manual dispatch, stores a fact queue in `bot_state`, and sends one fact per EAT day.
- `commands` runs on the 10-minute schedule and on manual dispatch.
- `live` runs on the 5-minute live polling workflow and on manual dispatch.
- The daily step runs on the `03:00 UTC`, 10-minute schedule, and on manual dispatch; policy blocks broadcasts once the first kickoff has been reached.
- The reminders step runs on the 10-minute schedule and on manual dispatch.
- The results step runs on the 10-minute schedule and on manual dispatch.

This means the 03:00 UTC run executes:

- `refresh`
- `daily`
- `world-cup-fact`

And the World Cup analysis schedules execute:

- `world-cup-analysis` at `15:00 UTC` / `18:00 EAT`
- `world-cup-analysis` at `20:30 UTC` / `23:30 EAT`
- `world-cup-analysis-review-reminder` after each generation run

And the 10-minute schedule executes:

- `commands`
- `reminders`
- `news-fetch`
- `world-cup-analysis-publish`
- `results`

And the 5-minute live workflow executes:

- `live`

## Manual Operations

Examples:

```bash
python3 telegram_broadcast.py refresh
python3 telegram_broadcast.py commands
python3 telegram_broadcast.py live
python3 telegram_broadcast.py daily
python3 telegram_broadcast.py reminders
python3 telegram_broadcast.py results
python3 telegram_broadcast.py standings
python3 telegram_broadcast.py standings short
python3 telegram_broadcast.py standings full
python3 telegram_broadcast.py heartbeat
python3 telegram_broadcast.py news-fetch
```

Before manual execution, ensure the required environment variables are present or available through `.env`.

## Success Checks

After deployment or manual runs, verify:

- The GitHub Actions job completes successfully
- Telegram receives the expected message
- Supabase rows update as expected for `broadcaststatus`, `last_broadcast_score`, `half_time_sent`, `daily_sent`, `reminder_sent`, `live_final_sent`, and `result_sent`
- The `bot_state` table contains a valid `last_update_id` after command polling

## Failure Handling

### Telegram failure

Symptoms:

- No message delivered
- Admin alert not delivered

Checks:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `TELEGRAM_ADMIN_ID`
- Workflow logs

### Supabase failure

Symptoms:

- No fixture reads or writes
- No state transitions
- Command polling state not persisted

Checks:

- `SUPABASE_URL`
- `SUPABASE_KEY`
- Required tables and columns exist

### Live scraping failure

Symptoms:

- No live alerts despite matches being in progress

Checks:

- BBC page structure may have changed
- Sky Sports page structure may have changed
- Team names from scraper output must match `TEAM_MAPPING`

## Known Gaps

- There is no Goal provider implemented, despite earlier roadmap language that suggested one.
- `dateeat` is still stored as a string, so time-window logic depends on consistent formatting.
- The document reflects the current implementation, not an ideal future architecture.

## Recommended Next Changes

- Consider separating `commands` from broadcast-oriented schedules if Telegram polling latency becomes a problem.
- Replace string-based datetime storage with a native timestamp column if schema changes are acceptable.
- Add an explicit schema migration and keep this document aligned with it.
