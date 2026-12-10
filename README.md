# BETTER

A Discord sports-betting signal bot, being rebuilt into an analytics system: real data ingestion
into Postgres, point-in-time features, backtested models, and a self-learning retrain loop,
replacing the original hand-tuned-constants version.

Full architecture, rationale, and phase-by-phase status live in [`PLAN.md`](PLAN.md) — that's
the source of truth for what's built vs. planned; this file is just setup/run/test instructions.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt   # includes requirements.txt + test deps

cp .env.example .env
# fill in DATABASE_URL (or use the Docker Compose Postgres below), ODDS_API_KEY,
# FOOTBALL_DATA_API_KEY, API_FOOTBALL_KEY, and the Discord webhook/bot vars you're using.
```

### Database

Either run Postgres via Docker Compose (`docker compose up -d postgres`, then point
`DATABASE_URL` at `postgresql+psycopg://postgres:postgres@localhost:5432/better`), or point
`DATABASE_URL` at any Postgres instance (Railway's add-on, Supabase, a VPS). Then apply the
schema:

```bash
alembic upgrade head
```

## Running

```bash
# One ingestion source, once, for manual testing:
python -c "from ingestion.odds_api import football_source; from db.session import get_session; football_source().run(get_session())"

# The full scheduler (ingestion, settlement, drift, retraining, pick-generation --
# see scheduler/jobs.py for what's wired and on what cadence):
python -m scheduler.jobs

# The new Phase 5 Discord bot (slash commands + #picks/#recap posting + invite tracking) --
# a SEPARATE process from scheduler.jobs above, needs its own DISCORD_BOT_TOKEN/GUILD_ID.
# Do not also run invite_tracker.py's gateway connection against the same bot token at the
# same time as this -- see bot/client.py's module docstring for the double-counting hazard.
python -m bot.client

# The existing production Discord bot (entrypoint unchanged by this rebuild so far -- still
# what Railway's Procfile runs; nothing above replaces it yet, see PLAN.md Phase 5 status):
python signal_bot.py
```

## Testing

```bash
pytest tests/ -v
```

Tests run against a real local Postgres (`DATABASE_URL`, default `better_test`), each wrapped in
a transaction that's rolled back afterward (`tests/conftest.py`) — they never touch your dev
database and never leave rows behind. External HTTP is mocked with `responses`; one test per
ingestion source is also meant to be run manually against the live API once (see each module's
docstring) to confirm the real response shape still matches what's parsed.

## Backtesting

`backtest/walkforward.py` is the generalized walk-forward engine (log loss / Brier / calibration /
ROI / CLV, run round-by-round so nothing is scored on its own future). `backtest/promotion.py`
adds the champion/challenger comparison Phase 4's retrain job uses. Numbers are reported in
`PLAN.md` phase-by-phase, honestly, including the Phase 3 deep model's negative result (gated off,
did not beat the baseline) — that's the source of truth, not this file.

## Deployment

`Dockerfile` + `docker-compose.yml` run the app and Postgres together. Staying on Railway (paid)
— see `PLAN.md`'s Open Questions, item 5.

This repo's Railway project builds with **Railpack** (confirmed 2026-12-10 via the Railway API;
despite the `Dockerfile`'s presence, Railway is not building from it) and reads `Procfile`'s process
types directly -- each becomes a separate **service**, with an optional per-service **Start Command**
override in that service's Settings tab taking precedence over its matching `Procfile` line. Three
services total:

| Service | Start Command | Needs |
|---|---|---|
| `signal_bot` (existing) | `python signal_bot.py` (Dockerfile default -- no override needed) | its existing env vars, **minus** `GUILD_ID`/`INVITE_REWARD_ROLE_ID` once `bot` takes over invites (see below) |
| `scheduler` (new) | `python -m scheduler.jobs` | `DATABASE_URL` (same Postgres as the others) + the ingestion API keys + its own Railway Volume at `/data` (for retrain's pickled model artifacts, `STATE_DIR/model_artifacts/` -- self-contained to this service, doesn't need to be shared) |
| `bot` (new) | `python -m bot.client` | `DATABASE_URL`, `DISCORD_BOT_TOKEN`, `GUILD_ID`, `FREE_PICKS_CHANNEL_ID`/`SILVER_PICKS_CHANNEL_ID`/`GOLD_PICKS_CHANNEL_ID` (one per `Pick.tier`, added 2026-12-10 -- a single shared channel would leak paid picks into the free channel or vice versa), `RECAP_CHANNEL_ID`, `RECAP_DAY_OF_WEEK`, `PICK_POST_INTERVAL_SECONDS`, and (since invites move here) `INVITE_REWARD_ROLE_ID`, `INVITE_THRESHOLD`, `INVITE_ANNOUNCE_CHANNEL_ID` |

**Migrations are never part of any service's Start Command.** Apply them as a one-off step --
`railway run alembic upgrade head` (CLI) or the dashboard's one-off command against the `scheduler`
or `bot` service -- before deploying code that depends on a new migration. **Do not prepend
`alembic upgrade head &&` to a service's Start Command on this project.** Found 2026-12-10: the
`scheduler` service had exactly that manually set as its override, and it silently hung the
container on every single deploy for over a day straight (0% CPU, 0 fixtures/picks ever ingested)
-- `alembic` itself never returned control to the shell, with no traceback and no crash-loop (so
nothing in Railway's UI flagged it as unhealthy), while `BOT` and `SPORTA ANALĪTIĶIS` -- whose Start
Commands matched their plain `Procfile` lines with no migration step -- ran fine the whole time.
Root cause of the alembic hang itself wasn't pinned down (removing it was the fix, not explaining
it); if this needs revisiting, Railway's native `preDeployCommand` (a separate one-off step before
Start Command runs, with its own timeout) is the next thing to try, untested here.

**Moving invite tracking from `signal_bot.py` to `bot`** (so the two gateway connections never run
against the same bot token at once, which would double-count every invite -- see `bot/client.py`'s
module docstring): remove `GUILD_ID` and `INVITE_REWARD_ROLE_ID` from the `signal_bot` service's
variables (either one alone disables its `invite_tracker` gateway per `signal_bot.py::main()`;
nothing else in that file reads them, so the betting loop and webhook posting are unaffected), then
set `GUILD_ID`/`INVITE_REWARD_ROLE_ID`/`INVITE_THRESHOLD`/`INVITE_ANNOUNCE_CHANNEL_ID` on `bot`
instead.

**Don't lose existing invite counts.** `bot/invites.py` reads/writes the same `invites.json` path
`invite_tracker.py` always used (`STATE_DIR/invites.json`, default `/data/invites.json`) for
backward compatibility. That file lives on the Railway Volume currently attached to `signal_bot`.
Attach that *same* volume to the new `bot` service too if your Railway plan supports attaching one
volume to multiple services; if not, copy `invites.json`'s current contents onto `bot`'s own volume
once before switching GUILD_ID over, or `bot` starts every inviter's count from zero.

**Before flipping any of this on a live server**, also confirm **Server Members Intent** is enabled
for the bot application in the [Discord Developer Portal](https://discord.com/developers/applications)
-- `bot/client.py` requests it (`intents.members = True`) and Discord will refuse to connect
without the matching portal toggle. `bot/client.py`'s first `tree.sync()` call registers slash
commands globally, which can take up to an hour to show up in Discord the first time.

## Current status

Phases 1–5 are built and tested for football (ingestion; point-in-time features + baselines +
honest backtest; a deep MLP that was built, backtested, and gated off for not beating the
baseline; the self-learning loop -- settlement/CLV capture, model registry + rollback, scheduled
retraining with a champion/challenger gate, and drift monitoring with auto-pause; and the
Discord features -- `bot/client.py`'s merged bot process, `/picks /match /record /model /bankroll
/betslip /buy_vip` + admin slash commands, and a weekly P/L recap chart).

**Every single bet analysed, not just the winner (added 2026-12-08, per your request):**
`ingestion/odds_api.py` now ingests `totals`/`btts` real bookmaker prices alongside `h2h`, and
`scheduler/picks.py` checks ALL of them for an edge -- h2h, every over/under line
`models/live.py` reports a real probability for, and BTTS -- posting one independent Pick per
market that clears `min_edge` on its own, not just the single best 1X2 outcome. A fixture can now
get more than one Pick per tick. *(Asian handicap/spreads followed the same day -- see "Asian
handicap/spreads" below.)* `(unverified)`: The Odds API's exact `totals`/`btts` market key names
and plan-tier availability haven't been confirmed against a live response; an unrecognized/
unentitled market key is silently skipped during ingestion rather than crashing.

**Corners, model only, no real price (added 2026-12-08, per your request -- "Analyse corners
aswel"):** ~~no real bookmaker price for corners exists in this project's odds source (The Odds API
doesn't list a corners market for soccer, `(unverified)`)~~ **corrected the same day, see "Real
corners pricing + new cards market" below -- that claim was wrong**, so this ~~is display-only in
`/match`, never a Pick -- `scheduler/picks.py` is untouched~~ **(corrected below: real Picks now
get created once a real price exists)**. `ingestion/api_football.py` fetches each
finished fixture's corner-kick counts (API-Football's `/fixtures/statistics`) onto the new
nullable `Result.home_corners`/`away_corners` columns, going forward only (no backfill, same as
`odds_history`'s CLV). `models/baselines/football_corners.py` is an independent-Poisson model
(same approach as the existing `football_poisson_elo`, without the goals-specific Dixon-Coles
correction) that returns `None` -- and is expected to, for a long while -- until enough matches
with real corner data accumulate; no backtest exists yet since there's no historical corner data
to walk forward over. 201 tests passing (up from 191), 0 regressions.

**Real corners pricing + new cards market (added 2026-12-08, later the same session, per your
"finally make the other betting options like corners; asian handicap; cards; goal handicap"
request):** the "no real price" premise above was wrong -- it came from a DNS check that failed
(the host wasn't allowlisted yet in this session) and got misread as "no market exists" instead of
"couldn't check." The Odds API's own live docs confirm `alternate_totals_corners` and
`alternate_totals_cards` markets exist for soccer, just not on the bulk `/sports/{sport}/odds`
endpoint already used for h2h/totals/btts/spreads -- they need a separate per-EVENT call
(`/sports/{sport}/events/{eventId}/odds`), one real API call per fixture rather than per sport_key.
New `OddsApiEventMarketsSource` (`ingestion/odds_api.py`) makes that call, scoped only to fixtures
already inside `scheduler/picks.py`'s own lead window (`scheduler/jobs.py`'s
`_upcoming_extra_market_event_refs()`, run right after the bulk odds fetch each tick) to bound the
extra quota cost. Total cards is a brand-new market built the same way -- new
`Result.home_cards`/`away_cards` columns, new `models/baselines/football_cards.py` (same
independent-Poisson approach as corners, `CARD_LINES = (2.5, 3.5, 4.5, 5.5)`), and
`ingestion/api_football.py` now sums "Yellow Cards" + "Red Cards" per team from
`/fixtures/statistics` into it (either stat missing for a team means that team's total is
unavailable, never assumed zero). `scheduler/picks.py`, `scheduler/settlement.py`, and
`bot/formatting.py` all gained matching corners/cards branches, mirroring the existing
totals/btts/handicap pattern exactly -- corners' `/match` embed field lost its "(model only, no
real price)" wording now that the price is real, and cards gets its own new, independently-optional
"🟨 Cards" field. "Goal handicap" from your request is read as your own phrasing for the Asian
handicap feature above, not a fifth market -- flagged here in case that reading is wrong.
`(unverified)`: whether `eu`-region bookmakers actually carry these two markets for the tracked
competitions hasn't been confirmed against a live response (no API key available locally); API-
Football's own domain blocks this session's non-browser requests with a Cloudflare challenge, so
the "Yellow Cards"/"Red Cards" stat-type strings are corroborated via secondary sources rather than
a live response too. 260 tests passing (up from 239), 0 regressions.

**Every big league, not just Premier League (added 2026-12-08, per your "I want every big league
to be posted come on" request):** you asked why no Champions League signal had posted; pick
generation and retraining were hard-scoped to Premier League by deliberate design
(`PRIMARY_COMPETITION_CODE` in `scheduler/picks.py`/`scheduler/retrain.py`) since it was the only
competition with enough backtested history so far -- not a bug or a data gap. Ingestion already
covered La Liga, Serie A, Bundesliga, Ligue 1, Champions League, and World Cup; the real gap was
`models/registry.py`, which had no competition column, so retraining a second league would have
silently overwritten whichever league's champion already held that global `(sport, family)` slot.
New `MLModel.competition_code` column (migration `766b037ad029`, backfilled from the
`competition_code` already stashed in every existing model's `metrics` JSON) plus a
competition-aware `get_champion`/`promote`/`rollback`/`register_model` in `models/registry.py`
mean each tracked competition now holds its own independent champion. New
`scheduler.picks.TRACKED_COMPETITION_CODES` (`PL, PD, SA, BL1, FL1, CL, WC`) -- a deliberately
separate, hand-maintained list from what ingestion merely fetches, since actively retraining and
posting real picks for a competition is a choice, not an automatic consequence of ingesting it --
and `scheduler/jobs.py`'s pick-generation and weekly-retrain ticks now loop over that list instead
of Premier League alone. `/model` reports one line per competition+family; `/match` now searches
every tracked competition for the fixture you name, not just PL. A competition with too little
history simply keeps failing its own promotion gate (same fail-safe `predict_live_match` already
relied on for PL) -- no result is ever forced for a league that isn't ready. 272 tests passing
(up from 260), 0 regressions.

**Community role via rules-agreement gate (added 2026-12-08, per your request; mechanism switched
from a button to a reaction later the same day -- see below for the current mechanism):** set
`COMMUNITY_ROLE_ID` and `RULES_CHANNEL_ID`, and new members get that role only after reacting ✅ to
a rules + basic-info message (English first, then Latvian) posted once to `RULES_CHANNEL_ID` --
never automatically on join. *(Corrects an earlier version of this feature that granted the role
unconditionally on join; that behavior is fully replaced, not layered on.)* Shared logic lives in
`bot/rules.py` (the embeds, the state file), imported by both `invite_tracker.py` (what
`signal_bot.py` actually runs today) and `bot/client.py` (the new, not-yet-cut-over pipeline), so
it's live right away rather than waiting on that cutover and wording/behavior can't drift between
the two. The rules text is a DRAFT template -- review and edit it before this goes live for real.
Left unset, no rules message is posted and the role can only be granted manually.

**Rules-gate button fix (fixed 2026-12-08, found in your live testing):** the first real "I Agree"
click on the deployed bot failed with Discord's "The application didn't respond in time" --
`agree()` was granting the role (a real API call) *before* acknowledging the interaction, so any
slip past Discord's 3-second ACK window timed the click out with no feedback at all. Fixed by
deferring the interaction immediately, before any slow work, and replying via `interaction.followup`
from then on (a 15-minute window instead of 3 seconds); also added a catch-all so an unexpected
error still reaches the member as a message instead of another silent timeout. 218 tests passing
(up from 212), 0 regressions.

**Rules-gate button fix #2 (fixed 2026-12-08, found in your live re-test right after fix #1
deployed):** the next click failed with a *different*, immediate error -- "This interaction
failed" -- pointing at `defer()`'s own semantics rather than `add_roles` again. discord.py's
`ephemeral` argument to `defer()` only applies to a button click when `thinking=True` is also
passed; without it, the ack means "I'll edit the original message," which this code never does (it
only ever sends a followup) -- so Discord showed a failure even though a followup message did go
out. Fixed: `defer(ephemeral=True, thinking=True)`. 219 tests passing (up from 218), 0
regressions.

**Rules gate switched from a button to a reaction (changed 2026-12-08, per your request -- "Make
it so you just have to react on it so its esier"):** after fix #2 deployed, the *exact same*
"The application didn't respond in time" error recurred on the next live click -- the identical
symptom fix #1 was supposed to have eliminated, despite both fixes being confirmed live. Rather
than keep chasing a third cause in the same bug class, the whole mechanism was replaced: a button
click is a Discord *interaction*, bound by a hard 3-second acknowledgment deadline that can fail in
ways a member sees even when the bot's own code eventually succeeds; a raw reaction add
(`on_raw_reaction_add`) is a plain gateway event with no such deadline at all, so there is nothing
left in this bug class to keep debugging. `bot/rules.py`'s `RulesAgreeView`/`RULES_BUTTON_CUSTOM_ID`
are gone, replaced by `RULES_AGREE_EMOJI` (✅) and a pure `is_agree_reaction()` helper; both
`invite_tracker.py` and `bot/client.py` now add that emoji to the message once at post time and
grant the role from `on_raw_reaction_add` instead of a button callback -- `agree_outcome()`, the
actual decision logic, is unchanged, since it never depended on how the click arrived. Old
`rules_state.json` from the button era lacks a `"mechanism"` field, so `ensure_rules_posted()`
treats that as "not yet posted with the new mechanism" and posts one fresh reaction-based message
on the next restart -- the old (now non-functional) button message is left in the channel and
needs deleting by hand. 217 tests passing (down from 219 -- the button-callback tests and their
fake-interaction harness are gone, replaced by direct `is_agree_reaction()` tests plus a
migration-repost test), 0 regressions. *(Not yet tested live -- test the reaction once this
redeploys.)*

**Asian handicap/spreads (added 2026-12-08, per your "go further with all the bets it analyses"
request):** `scheduler/picks.py` now checks a real price for handicap too, alongside h2h/totals/
btts -- `models/baselines/football_poisson_elo.py`'s `match_probabilities()` derives "home covers
-0.5/-1.5/-2.5" and "away covers +0.5/+1.5/+2.5" directly from the same scoreline grid over/under
already used, so no new model was needed, just a new slice of the existing one's output.
`ingestion/odds_api.py` now requests The Odds API's `spreads` market alongside `h2h,totals,btts`,
storing each outcome as the team's own name plus its signed line (e.g. "Arsenal -1.5") so the
home/away side of the same magnitude never collides in `odds_history`; `ingestion/event_linking.py`
resolves a `home_handicap_<line>`/`away_handicap_<line>` Pick market to that row the same way it
already does for totals/btts. **Deliberately half-goal lines only** (0.5/1.5/2.5): a half-goal
line can never push (the goal margin is always an integer, never exactly equal to a half-line), so
"home covers" and "away covers" stay simple complements that sum to 1 -- whole-number lines
(pick'em, -1, -2...) and quarter lines (-0.25, -0.75...) both involve a push or a split stake
across two lines, real settlement complexity this pass doesn't take on; those are left as a later
build, same deferral this whole feature itself got earlier today. `scheduler/settlement.py` grades a
handicap pick from the adjusted goal margin directly (no push case to handle, per the half-goal
restriction above); `/match`'s embed gained a "⚖️ Handicap" field showing the home side's covering
probability at each line. `(unverified)`: "spreads" is The Odds API's own documented market key
for a point-spread/handicap market, not confirmed against a live response in this session -- same
caveat as `totals`/`btts` above. 224 tests passing (up from 217), 0 regressions.

**Free/Silver VIP channel-visibility split (added 2026-12-08, per your request):** free members
now see only the channels you list as free; Silver VIP members see those plus the Silver VIP
channels (confirmed with you: additive, not Silver-only, since paid tiers shouldn't see less than
free). New `bot/channel_access.py` (`parse_channel_ids`, `access_plan` -- pure, discord.py-free
tier logic) and `bot/client.py`'s `sync_channel_access()`, which applies it via real
`channel.set_permissions(...)` calls on every bot connect/reconnect -- safe to re-run every time
(idempotent) and self-healing if someone edits a managed channel's permissions by hand in between.
Only the channels you list in the two new env vars are ever touched; Gold VIP's own channels and
everything else are left exactly as configured today -- that wasn't part of this request. New env
vars: `SILVER_VIP_ROLE_ID` (the Silver VIP role already exists on your server -- you confirmed
that, so no new ticket-purchase flow was built, just the role-ID wiring, same manual-payment model
as `GOLD_VIP_ROLE_ID`), `FREE_CHANNEL_IDS`, `SILVER_CHANNEL_IDS` (comma-separated channel IDs --
see `.env.example`). 237 tests passing (up from 224), 0 regressions.

`/buy_vip` opens a
private ticket channel with the Gold VIP price ($30/mo or $250/yr) and a Solana wallet address;
payment itself is verified manually -- the bot never touches a blockchain -- and `/admin grant_vip`
grants the role and closes the ticket once you've confirmed the transfer yourself (`/admin
close_ticket` closes one without granting a role, e.g. an abandoned ticket). Needs `GOLD_VIP_ROLE_ID`
and `SOL_WALLET_ADDRESS` set (see `.env.example`) or `/buy_vip` tells the customer it isn't set up
yet rather than failing silently. UFC is dropped from scope for now
-- see `PLAN.md`'s Open Questions, item 3. **None of Phase 5 has run against a real Discord server
yet**, and the live production bot (`signal_bot.py`, still what Railway's `Procfile` runs) has
not been cut over to `bot/client.py` -- that's a deliberate, separate decision, not an oversight;
see `PLAN.md`'s Phase 5 status for the full list of what's deliberately out of scope. `PLAN.md`'s
roadmap is the source of truth for exact phase-by-phase status and numbers -- this file only
covers setup/run/test.
