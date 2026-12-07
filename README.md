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

# The full scheduler (ticks ingestion on a cadence -- see scheduler/jobs.py for what's wired):
python -m scheduler.jobs

# The existing production Discord bot (entrypoint unchanged by this rebuild so far):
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

## Current status

Phases 1–4 are done for football (ingestion; point-in-time features + baselines + honest
backtest; a deep MLP that was built, backtested, and gated off for not beating the baseline; and
the self-learning loop -- settlement/CLV capture, model registry + rollback, scheduled retraining
with a champion/challenger gate, and drift monitoring with auto-pause). UFC is dropped from scope
for now -- see `PLAN.md`'s Open Questions, item 3. Phase 5 (the rebuilt Discord bot commands) is
still ahead. `PLAN.md`'s roadmap is the source of truth for exact phase-by-phase status and
numbers -- this file only covers setup/run/test.
