# TTPBot

<img src="ttpbot.png" alt="TTPBot logo" width="120" align="right" />

A provider-neutral category bot for **Zelda 1 Randomizer Triforce Triple Play**. The same release can target `https://racetime.gg/z1r` or `https://raceroom.z1rracing.com/z1rr`; its destination is selected only by validated runtime configuration. Note the category slugs differ per origin (`z1r` on racetime.gg, `z1rr` on the raceroom), as do the Season 5 goal strings (`TTP Season 5` and `TTP: Season 5` respectively).

TTPBot opens scheduled Triforce Triple Play race rooms and joins them to provide commands, seed rolling, hash confirmation, and chat logging. It handles **only TTP-managed rooms** — races matching the season goal, or post-season rooms carrying a TTP `info_bot` label. The racetime.gg `z1r` category is shared with the wider Z1R community, so TTPBot stays out of races it did not schedule.

`TTPBOT_COMMUNITY_ROOMS=true` is the exception: TTPBot stands in for SahasrahBot in every z1r room, unlisted ones included. A community room gets its own greeting and a short `!help` (`!flags`, `!race`, the current season's presets, `!cancel`, `!summary`, `!matchup`); every other command still answers when typed. SahasrahBot stopped joining z1r rooms at the end of November 2026. Once it is back, the deference below keeps the two from rolling twice, and the switch can go back off.

Council can flip that switch without a deploy, along with the Autumn, Torneo Corto and TTP season tournament runners, grace minutes (tracked, and enforced) and the TTP nightly reminders: Council Tools → TTPBot. Z1RR.Data keeps the record, the site publishes it as `https://z1rracing.com/ttpbot-settings.json`, and with `Z1RR_TTPBOT_SETTINGS_URL` set TTPBot reads it every minute (`ttpbot/council_settings.py`), keeping the last good copy in `$TTPBOT_DATA_DIR`. Until Council saves once there is no file and the environment applies; after that the file wins for those four. A tournament switched off opens no rooms and sends no invitations or announcements, and a room already open keeps TTPBot until it ends. Grace and reminders are fixed when a room begins, so a change applies from the next room.

Where SahasrahBot is also present, TTPBot defers to it: seed commands (`!race`, `!flags`, `!ttp2`/`!ttp3`/`!ttp4` and the direct preset shortcuts) go silent as soon as SahasrahBot is detected, from chat history on join or from its first live message. Informational commands (`!schedule`, `!info`, `!ttpflags`, `!z1rr`, `!help`) always answer. On an origin with no SahasrahBot, TTPBot acts as the full seed-rolling stand-in.

## What it does

### Scheduled race-room creation

TTPBot opens a fresh race room 30 minutes before every scheduled Triforce Triple Play race. The normal schedule (US/Eastern) is:

| Day | Races |
|-----|-------|
| Mon–Fri | 8 PM, 10 PM, then 12 AM the following morning |
| Saturday | 6 PM, 8 PM, 10 PM, then 12 AM the following morning |
| Sunday | No evening races (only Saturday's 12 AM race) |

Discord announcements number each slate TTP1, TTP2, TTP3 for the 8 PM, 10 PM and 12 AM races. Saturday's 6 PM race is announced as TTP0.

A season's goal, nights and room label come from the season record (`/ttp-seasons.json`, read through `Z1RR_SEASONS_URL`; Season 5 is built in until a first load). Season 5's rooms use the `TTP Season 5` goal from Monday, August 31, 2026 through Saturday, December 19, 2026, and its last room is the 12 AM race that closes that night. A season set to `stop` opens nothing after that until the next season's first night; one set to `continue` keeps opening rooms on the `Beat the game` goal with an `info_bot` label beginning with `Triforce Triple Play | Scheduled:`. Rooms use `streaming_required: true`, a 4-hour time limit, a 15-second start delay, and auto-start when all entrants ready up. Rooms are deduplicated across bot restarts via a persisted `created_races.json` so a service restart mid-slate won't double-open anything.

### Discord announcements

League race-room announcements use a single card with the matchup, scheduled
time, crew, broadcast channel, and an **Open race room** link. The room link
does not generate a separate racetime preview. Known racers receive their
Discord notifications. Assigned crew are included only when a broadcast
channel is assigned. For Autumn, Torneo Corto, and League races without a
channel, the race room still opens; no booth is created and crew are not
notified, even if their names have already been assigned.

20 minutes before each race (10 minutes after the room opens), TTPBot posts a message to the configured Race Seekers Discord channel with an `@Race Seekers` mention and the room URL:

```
@Race Seekers Saturday TTP2: https://racetime.gg/z1rr/...
```

The TTP number (1/2/3) is derived from the race's scheduled time.

### Per-race handler

Once a Z1RR room is live, TTPBot joins and handles:

- **Scheduled TTP reminders** at T-10, T-5, T-1, and T-0 minutes for TTP-managed scheduled rooms.
- **Hash detection.** When entrants post the 4-item ROM hash in chat, TTPBot recognizes it — tolerating player aliases (`boomerang`, `tringle`, `ruppees`, …), multi-word forms (`spice rack`, `blue candle`), and typos. If 3 of 4 items match exactly, the 4th is fuzzy-matched and the new alias is auto-learned to `learned_aliases.json` for next time.
- **Chat logging.** Every message in the room is written to `chat_logs/<race-slug>.log`.
- **Seed rolling.** TTPBot handles `!race <preset>`, `!flags <flagstring>`, and the available curated pickers (`!ttp4`, `!ttp4rp`, `!ttp4hopla`, `!ttp4consternation`) directly in Z1RR rooms.
- **Z1RR Discord.** `!z1rr` posts the configured Z1RR Discord invite.

### League co-op weeks

A Matchups week whose header names a co-op format ("Week 3 - Coop Info Share
...", "Co-Op 4x4 ...") is a 2 vs 2 week. Its two Schedule rows for one fixture,
start time and game become one match: one unranked "Beat the game" room titled
`League: A & C vs. B & D` (away team first), all four runners invited, and one
Discord post crediting every Comms and Tracker either row names. Only rows with
a Channel get a booth, one per channel, sent with `coop: true` so the restream
keeps the winner banner off for that race. With
`LEAGUE_COOP_FOUR_RACER_BOOTH=true` the match gets one four-racer booth instead,
on the first featured row's channel and under that row's key, with both teams
as columns (at most two commentators and one tracker). A channel whose lane
cannot host the large encoder refuses it, and the match falls back to the
per-row booths. A co-op match with one row, rows at
different times or games, a repeated racer, or a row that does not line up with
the fixture opens **no** room; it is logged as `League co-op match ... held`
from 35 minutes before its start.

**Matchups is required.** Until the Matchups tab has loaded once in a process,
no League rooms open at all (`League matchups unavailable`), because co-op rows
cannot be told from 1v1 rows without it. It retries every minute.

### Tournament racer names

Tournament schedule names are matched without regard to capitalization, using
the existing punctuation/rank-prefix handling and registered aliases. Once a
match is found, racer invites, booth setup and result tracking all use the
bracket's canonical names and verified account mappings. There is no need to
retype a schedule entry just to match capitalization; a genuinely unknown racer
or missing account mapping still needs correction.

### ZORA category

A second service, `ttpbot-zora.service`, serves ZORA's own category
(`https://racetime.gg/zora`) from the same code, with `TTPBOT_CATEGORY_SLUG=zora`.
It joins every open room there, unlisted ones included, and answers TTPBot's
seed commands with a second, optional flag string for ZORA:

- `!flags <flagstring> [zora flags]` rolls with a Z1R flag string and a ZORA one
- `!race <preset>` and `!<preset>` roll a ZORA preset (zora.gg's `presets.json`
  through `ZORA_PRESETS_URL`, or the built-in `ZORA_PRESETS`)
- `!summary` describes the current seed. Use `!summary <preset>` or
  `!summary <flagstring> [zora flags]` for another pair. The bot reads
  ZORA 2.0.1 rules offline and reports ZORA settings first.
- `!cancel` clears a roll and `!help` lists the room commands

Race info reads `Seed: N - Flags: <z1r> - ZORA: <zora> - <zora.gg link>`, and the
link opens zora.gg with both flag strings and the seed. Nothing in the z1r
category changes. See "ZORA category" in
[docs/oci-service-runbook.md](docs/oci-service-runbook.md).

## Requirements

- Python ≥ 3.10 (tested on 3.13)
- The exact packages in `requirements.lock`
- An OAuth2 client with bot permissions on the configured Racetime category
- Optional paired Discord webhook and Race Seekers role configuration
- Optional `!z1rr` Discord invite via `TTPBOT_Z1RR_DISCORD_URL`

## Install

```
python -m pip install -r requirements.lock
python -m pip install --no-deps -e .
```

## Provider configuration

Approved Racetime.gg category:

```text
TTPBOT_RACETIME_ORIGIN=https://racetime.gg
TTPBOT_CATEGORY_SLUG=z1rr
```

Self-hosted contingency:

```text
TTPBOT_RACETIME_ORIGIN=https://raceroom.z1rracing.com
TTPBOT_CATEGORY_SLUG=z1rr
```

The destination-bound `created_races.json` and `sent_webhooks.json` store the
canonical `destination_key`; a state file from another origin/category fails
closed. Set every variable shown in `deploy/ttpbot.env.example`. Webhook and role
must be both set or both empty.

Validate without creating a room or sending a webhook:

```bash
python -m ttpbot --check-config
python -m ttpbot --probe
```

The probe uses only OAuth token and category GET calls. Safe output contains no
credential, webhook, token, role ID, response body, or filesystem path.

## Run

```bash
python -m ttpbot
```

The service host enforces exactly one scheduler with a nonblocking `flock`.
Never run a manual scheduler beside the service.

### Deployment (Linux systemd)

Production runs as a standalone `ttpbot.service` on the OCI `coop-relay` VM.
The Linux service reads credentials from `/etc/ttpbot.env` and writes runtime
state to `/var/lib/ttpbot` via `TTPBOT_DATA_DIR`.

See [docs/oci-service-runbook.md](docs/oci-service-runbook.md).

## Configuration

All tunable values live in [`ttpbot/config.py`](ttpbot/config.py):

- `SEASON_START` / `SEASON_END` — Season 5's window, for the built-in copy (`season_record.py`)
- `ROOM_OPEN_MINUTES_BEFORE` — how far ahead of race time to open the room (default 30)
- `WEBHOOK_MINUTES_BEFORE` — how far ahead to post the Discord announcement (default 20)
- `REMINDER_SCHEDULE` — which reminders to send and when
- `HASH_ALIASES` / `HASH_ALIASES_MULTI` — the canonical alias map for hash recognition
- `SEED_PRESETS` — the named Z1R presets, each usable with `!race` and `!summary`
- `TTP2_PRESETS` / `TTP3_PRESETS` / `TTP4_PRESETS` — pools for the `!ttpN` random pickers

### League restream environment

League race rooms open without any of these. They only govern the restream
automation — the control-plane wake, the crew roster lookup, and the booth
request — each of which is skipped when its variables are unset.

- `Z1RR_ROSTER_URL` / `Z1RR_ROSTER_TOKEN` — crew roster lookup, so the
  announcement can tag crew by Discord ID rather than by name. At the Crew
  cutover, use the always-on owner's `/v1/roster` and its read credential.
- `Z1RR_ROSTER_ENVIRONMENT` — `production` or `staging` for the versioned owner.
  Responses and disk caches must match this environment. Exact verified aliases
  resolve to the same managed UUID and Discord ID. A complete, valid empty
  snapshot clears mappings; failed, malformed or incomplete reads retain the
  last good announcement cache. This cache never grants booth access.
- `Z1RR_BOOTH_TOKEN` — CP relay credential, separate from the owner read token.
  Required with a CP URL in central roster mode; leave production configuration
  unchanged until the fresh identity import and coordinated cutover. Legacy mode
  keeps the existing `Z1RR_ROSTER_TOKEN` fallback until then.
- `Z1RR_RELAY_URL` — lifecycle relay base URL (loopback; the relay runs on
  the same host)
- `Z1RR_WAKE_TOKEN` — bearer token for `POST /api/wake`. It must match the
  relay's own CI wake token; without it the relay answers 401 and no wake
  happens. Take it from `/etc/z1rr-lifecycle-relay.env`.
- `Z1RR_WAKE_TARGET` — which control plane to wake, `production` (default)
  or `staging`. Set it to `staging` for a rehearsal.
- `Z1RR_CONTROL_PLANE_URL` — control plane base URL for the booth request

### Always-on Z1RRbot room context (pending bot cutover)

Optional `Z1RR_CHAT_CONTEXT_URL`, `Z1RR_CHAT_CONTEXT_TOKEN` and
`Z1RR_CHAT_CONTEXT_ENVIRONMENT=production|staging` publish the exact League room
format after creation or recovery. The token is dedicated to format publication;
do not reuse the Crew, booth or Discord credentials. Leave these unset until the
always-on bot owner is deployed. The URL is its internal base, including an edge
prefix such as `/z1rrbot` when applicable.

Publication times out after five seconds. A failure never prevents room creation,
booth requests or announcements, and retries on the next normal scheduler tick.
Only confirmed successes are cached. Co-op stays silent for `!matchup`; unknown
League format also stays silent until publication succeeds. Racers and flags
remain available. This integration neither sends chat nor wakes a CP.

## License

MIT

## Central League staffing

Set `LEAGUE_CENTRAL_STAFFING=1` alongside the League database read-model configuration after the Data/relay cutover. Week 8 onward receives both trackers and the channel from Data's central staffing projection; schedules, runners and flags still originate in the League sheet. The bot refuses a raw-sheet snapshot in this mode. No Tracker 2 sheet column is needed. The four-racer co-op/Championship builders deduplicate the shared crew from both paired rows. Earlier League weeks retain their original assignments.
