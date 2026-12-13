# CLAUDE.md

Marico AI General Trade telecalling agent: an outbound voice agent prototype that captures
retailer orders. Python 3.12 / FastAPI / PostgreSQL. **Modular monolith.**

Read before working: [`docs/implementation/implementation-plan.md`](docs/implementation/implementation-plan.md)
(milestones, acceptance criteria, open decisions), [`docs/ADR.md`](docs/ADR.md),
[`docs/api_design.md`](docs/api_design.md), the FR/NFR docs, and [`README.md`](README.md).

## Non-negotiables

- **Modular monolith** (ADR-010). One deployable. No microservices.
- **Accepted ADRs are binding.** Never change one silently: flag the conflict, or propose
  a new/superseding ADR.
- **Never invent external contracts** (Exotel, Sarvam, Gemini, LiveKit/Pipecat, the
  distributor OMS). Write a contract note in `docs/integrations/` from the official docs
  first; until then, use fakes behind adapters.
- **The workbook is ground truth** (`docs/Marico_Synthetic_Data.xlsx`) and is never
  edited. Use workbook IDs verbatim (R001, D001, P001).
- **Backend owns truth** (ADR-001): identity, stock, orders, confirmation and submission
  are decided in code, never by the LLM. Tool arguments never carry
  `retailer_id`/`distributor_id`.
- **Module boundaries:** each module owns its tables. Other modules call its `service.py`
  and get pydantic DTOs back, never ORM objects. No cross-module table reads or foreign
  keys. The agent reaches business logic only through tools.
- **Simple over clever:** no abstractions without a current need.
- **Never log** secrets, contact IDs, transcript text or abusive language.
- **Document updates** If there is a change the functional/non funcional/architecture/etc then please update the relevant docs for them as well.

## Milestone workflow

Work one milestone at a time, in plan order. A milestone is done only when its whole
regression gate is green.

1. **Scope:** read the milestone's scope and acceptance criteria in the plan.
2. **Build:** implement it.
3. **Test the new work:**
   - Unit tests for pure logic.
   - Database integration tests for services.
   - **Mock-data tests** for cases the workbook doesn't contain, e.g. a retailer with
     no history, a missing stock row, odd pack sizes, provider failures. Insert
     synthetic rows inside the rolled-back `db_session`, or build mock workbooks with
     `make_workbook`. External providers use fakes that follow documented contracts.
4. **Regression gate** (everything must pass, not just the new tests):
   ```bash
   REQUIRE_DB=1 .venv/Scripts/python.exe -m pytest -q          # full suite, all milestones
   .venv/Scripts/python.exe -m ruff check . && .venv/Scripts/python.exe -m ruff format --check .
   .venv/Scripts/python.exe scripts/load_workbook.py --check-only   # data-quality report, no errors
   ```
   If dependencies, migrations, the Dockerfile or compose changed, also run
   `docker compose up -d --build` and confirm `curl localhost:8000/healthz` returns
   `database: ok`.
5. **Acceptance:** check every acceptance criterion in the plan explicitly, each backed
   by a test where possible.
6. **If anything fails:** fix it before moving on. Never skip, xfail, loosen an assertion
   or delete a test to get green. If a criterion can't be met as written, stop and flag it.
7. **Docs:** update the README status table and the plan, recording any deviation
   explicitly. Write an ADR for any new architectural decision.
8. **Commit** using the convention below.
9. **Push and check CI:** push the milestone branch. The GitHub Actions `CI` workflow
   (`.github/workflows/ci.yml`) runs the same gate on Linux with Postgres, plus a Docker
   build, and must be green.
10. **Merge into `main`**, keeping history linear: fast-forward locally and push, or use
    GitHub's "Rebase and merge". Tag the milestone (`git tag -a m<n>`), push the tag,
    delete the branch, and report the results (test count, criteria met, deviations).
    Only then start the next milestone, on a new branch from the updated `main`.

## Commit convention

```
M<n>: <short description, imperative, <= 72 chars>

Changes:
- <what was added or changed, one line each>

Notes:
- <decisions, deviations from the plan, follow-ups>

Tests: <N> passed (REQUIRE_DB=1), ruff clean[, docker healthz ok]
```

- For work outside a milestone, use a type prefix: `docs: ...`, `fix(M<n>): ...`,
  `test(M<n>): ...`, `chore: ...`. Same body sections, where they apply.
## Branching

- **One short-lived branch per milestone**, taken from the latest `main`:
  `feat/m<n>-<topic>` (e.g. `feat/m4-quantities`). For other work, use `fix/...`,
  `chore/...` or `docs/...`.
- **Merge into `main` after every milestone**, never in one batch at the end. `main` is
  always gated, green and demoable, and each milestone is regression-tested on top of
  everything already merged.
- **Never commit straight to `main`.** Merge only after the local gate and CI are green.
- **Final end-to-end testing runs on `main`**: the scenario suite with the real model
  (M9), voice (M11) and the demo rehearsal (M15).
- Pushing milestone branches and `main` (with tags) is part of the workflow. Force-push
  only a personal, unmerged branch, and never `main`.

## Commands

```bash
docker compose up -d db                                   # Postgres (+ marico_test DB)
cd backend && ../.venv/Scripts/python.exe -m alembic upgrade head && cd ..
.venv/Scripts/python.exe scripts/load_workbook.py         # load the workbook + report
cd backend && ../.venv/Scripts/python.exe -m alembic revision --autogenerate -m "<msg>"   # review it!
cd backend && ../.venv/Scripts/python.exe -m uvicorn app.asgi:app --reload
```

## Testing conventions

- Database tests are marked `@pytest.mark.db`. They use `marico_test`, migrated from
  scratch and seeded with the workbook once per run. Each test's `db_session` rolls back.
- Time is injected: tests use `fixed_clock`, pinned to 2026-11-20 (the workbook snapshot
  date). The runtime uses the real date (D-4).
- Use the `count_queries` fixture to guard against N+1 queries.
- Assert on behaviour and state, not on LLM wording.

## Environment notes (Windows dev machine)

- Use `.venv/Scripts/python.exe`. The bash `python` is MSYS2's interpreter; create venvs
  with `py -3.12`.
- Smart App Control blocks SQLAlchemy's compiled extension, so SQLAlchemy is installed in
  pure-Python mode (see README). Test-import any new compiled dependency first.
- Set `PYTHONIOENCODING=utf-8` when printing Devanagari to the console.
- Docker Desktop must be running. "Failed to write cache file" warnings from ruff on
  OneDrive are harmless.

## General Rules:

1. Always create schemas for return types and also for function arguements. If a code block raises an error we should have schemas for that as well like AppError, AuthorizationError etc.

2. Always create these five documents before building any documents:
  - Functional Requirements.md  -> This should be the first document
  - Non Functional Requirements.md  -> This should follow next
  - ADR.md -> This should take reference from above two and then build upon it.
  - Architecture.md -> Create this after ADRs
  - Implementation_Plan.md -> At the last based on the above four documents.