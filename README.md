# Marico AI General Trade Telecalling Agent

A prototype outbound voice agent for General Trade retailers. It identifies the retailer,
talks in their language, recommends products from purchase history, captures and validates
an order against distributor stock, reads it back for explicit confirmation, and produces a
structured order record.

It is a **modular monolith**: one Python/FastAPI app and PostgreSQL (ADR-010/011). Business
truth (identity, inventory, orders, confirmation) lives in backend modules; the LLM only
interprets and talks (ADR-001).

- Requirements, architecture, API design, ADRs: [`docs/`](docs/)
- Diagrams (draw.io): [`docs/architecture.drawio`](docs/architecture.drawio), [`docs/database_schema.drawio`](docs/database_schema.drawio)
- Delivery plan and status: [`docs/implementation/implementation-plan.md`](docs/implementation/implementation-plan.md)
- Synthetic data (ground truth): [`docs/Marico_Synthetic_Data.xlsx`](docs/Marico_Synthetic_Data.xlsx)

## Demo video

An 8-minute walkthrough of the agent taking orders on live voice calls
([`docs/deliverables/slides/demo.mp4`](docs/deliverables/slides/demo.mp4), 30 MB). Click the
picture to open it.

[![Demo video: the call workspace during a live voice call](docs/images/call-workspace.png)](docs/deliverables/slides/demo.mp4)

## Screenshots

All data is synthetic (the challenge workbook).

**Call workspace** (`/`): a live voice or text call. The transcript shows each line's language;
the right panel shows the retailer, the call state and the order as it moves from draft to
read-back, confirmation and submission. "Under the hood" lists every tool call the model made.

![Call workspace: an order confirmed and submitted in English](docs/images/call-workspace.png)

**Orders** (`/orders`): every order placed on a call, newest first, at the distributor billing
price.

![Orders page: 15 orders, total value and average order value](docs/images/orders.png)

**Reports** (`/reports`): campaign metrics with filters, call outcomes, a cost estimate and the
trace of any call from a single ID.

![Reports page: attempts, conversion, order value, call quality and outcomes](docs/images/reports.png)

## Status

| Milestone | State |
|---|---|
| M1 Project skeleton | Done |
| M2 Schema and workbook ingestion | Done |
| M3 Catalogue, retailer context, inventory | Done |
| M4 Quantity and unit resolution | Done |
| M5 Order state machine and submission | Done |
| M6 Recommendations and cross-sell | Done |
| M7 Campaigns, call sessions, follow-ups | Done |
| M8 Agent orchestrator, text channel | Done |
| S1 Model adapters (Gemini/OpenAI/Anthropic/SLM, `BRAIN` switch) | Done; Gemini live round trip confirmed (`pytest -m live tests/live`). Claude Code headless test brain added 2026-12-09 (owner testing only) |
| S2 Sarvam STT/TTS spike (contract note, live probe, ADR-020 accepted) | Done; 10 languages measured (`scripts/probe_sarvam.py`) |
| S4 Browser WebRTC spike, Pipecat (contract note, echo/stop spike, measured) | Done; D-16 decided: Pipecat (ADR-017 amendment) |
| M9 Scenario suite (28 fixtures, tier 1 in CI, tier 2 live + Gemini grader, identity check A-5) | Tier 1 done; tier 2 baseline pending (Gemini top-up) |
| M10 Language manager (detection, switching, D-8 fallback for Assamese) | Done; CS05 tier 2 pending (Gemini top-up) |
| M11 Voice gateway, browser WebRTC, demo pages | Done: Hindi and English voice orders recorded; latency report in `docs/implementation/m11-latency-baseline.md` |
| M12 Reliability and failure modes | Done: fault-injection suite green |
| M13 Phone calls: Twilio for the demo, Exotel kept (`feat/m13-exotel`, stacked on M12) | Paused: built and tested; live Twilio trial calls end before the audio stream opens (see plan) |
| M14 Reporting and operator console | Done: metrics, filters, call trace, /reports page |
| M15 Submission deliverables | Done: documents B-E, demo script and slides in `docs/deliverables/`; all six surprise scenarios rehearsed by voice (f re-run after a fix) |

## Layout

```
backend/app/
  core/            config, clock, IDs, errors, JSON logging, correlation IDs, DB
  api/             HTTP routers (health so far)
  catalogue/       products, pack sizes, spoken product matching (Product_Master; lexicon.json)
  retailers/       retailer context bundle           (Retailer_Master, _Preferences, Purchase_History)
  inventory/       stock checks vs mapped distributor (Distributor_Inventory)
  recommendations/ cross-sell mapping (cross_sell_map.json)
  agent/           orchestrator, 18 tools, sentiment tracker, guardrails, policy, LLM interface (FakeLLM in tests)
  campaigns/       call jobs (durable queue), worker, eligibility, calling-window timing, sessions
  followups/       callbacks, escalations, market insights, do-not-call
  orders/          draft lifecycle (state.py), validation, confirmation, idempotent submission, OMS adapter
  units/           spoken quantities: numerals.json lexicon, parser, resolver, line interpreter
  language/        LanguageManager: per-call language state, detection (script, Hinglish/English
                   markers, optional model fallback), switching policy, D-8 fallback (lexicon.json)
  ingestion/       workbook parsing, data-quality report, loader
  scenarios/       test-scenario catalogue: workbook CS01-CS19 + project EX scenarios
backend/migrations/  Alembic migrations
scripts/             load_workbook.py, db-init SQL
tests/               pytest suite
```

Each module owns its tables. Cross-module references (e.g. `sku_id` in purchase history)
carry no database foreign key; their integrity is enforced by the ingestion data-quality
report, which refuses to load data with errors.

## Run locally

Prerequisites: Python 3.12, Docker Desktop.

```bash
# 1. Database (also creates the marico_test database on first start)
docker compose up -d db

# 2. Python environment
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"      # Windows; use .venv/bin/python elsewhere
cp .env.example .env

# 3. Schema and data
cd backend && ../.venv/Scripts/python -m alembic upgrade head && cd ..
.venv/Scripts/python scripts/load_workbook.py           # prints the data-quality report

# 4. API
cd backend && ../.venv/Scripts/python -m uvicorn app.asgi:app --reload
curl localhost:8000/healthz
```

Or run the API and database together: `docker compose up -d --build` (migrations run on
start; load the workbook from the host with step 3).

`scripts/load_workbook.py --check-only` prints the report without touching the database.
Reloading the workbook is idempotent and resets distributor stock to the snapshot.

## Deploying

[`docs/deployment.md`](docs/deployment.md): build the image here, pull it on a server, with HTTPS
and a password in front (`docker-compose.prod.yml`, ADR-021).

## Rebuilding the image

The Dockerfile installs the dependencies from `pyproject.toml` first and copies the source last,
so editing code and running `docker compose up -d --build` takes seconds: the slow package
install (about 10 minutes, mostly the voice libraries) is reused until `pyproject.toml` changes.

## Watching the language decision

Set `LANGUAGE_LOG_FILE=/srv/logs/log.txt` in `.env` (compose then shows it as `logs/log.txt`)
and follow it during a call, for example `tail -f logs/log.txt`. Each turn adds one line: the
language heard, the language the model marked its reply with, the language spoken, and any
switch. It never contains what was said.

## Tests

```bash
docker compose up -d db
REQUIRE_DB=1 .venv/Scripts/python -m pytest          # fail (not skip) if the DB is down
.venv/Scripts/python -m pytest --cov                 # with coverage
.venv/Scripts/python -m ruff check . && .venv/Scripts/python -m ruff format --check .
```

Database tests use the separate `marico_test` database (`TEST_DATABASE_URL`), rebuilt from
the migrations each run; each test rolls back its own changes. Time-dependent tests pin the
clock; at runtime the app uses the current date (plan D-4).

**Scenario suite (M9).** `tests/scenarios/fixtures/` holds one YAML file per scenario: the
workbook's CS01–CS19, the project's EX01–EX03 and the PDF surprise scenarios SP01–SP06.
- **Tier 1** replays each fixture's scripted model steps and runs with the normal suite.
- **Tier 2** lets the configured model (`BRAIN`) play the agent. It makes real API calls, so it
  runs only when asked:

```bash
SCENARIO_RUNS=5 SCENARIO_GRADE=1 REQUIRE_DB=1 .venv/Scripts/python -m pytest -m live tests/live/test_scenarios_live.py
SCENARIO_IDS=CS01,CS15 ...   # a subset; the report goes to reports/scenarios/
```

Do not run tier 2 at the same time as the normal suite: both rebuild `marico_test`.

To test without an API key, run tier 2 through your own Claude Code login (host only, not for
the demo; see `docs/integrations/claude-code.md`):

```bash
BRAIN=llm LLM_PROVIDER=claude_code LLM_MODEL=claude-haiku-5-5 LLM_REQUEST_TIMEOUT_SECONDS=60 \
  REQUIRE_DB=1 .venv/Scripts/python -m pytest -m live tests/live/test_scenarios_live.py
```

### Windows: "An Application Control policy has blocked this file"

On Windows with Smart App Control enabled, SQLAlchemy's compiled extensions are blocked.
Install SQLAlchemy in pure-Python mode instead (same behaviour, slightly slower):

```bash
DISABLE_SQLALCHEMY_CEXT=1 .venv/Scripts/python -m pip install --force-reinstall --no-deps --no-binary sqlalchemy "sqlalchemy>=2.0.30"
```

Coverage's C tracer is blocked the same way and falls back automatically. The Docker image
is unaffected.
