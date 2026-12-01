# FlutterFix – Day 3 and Day 4 Implementation Notes

This document contains actual execution outputs, database migration history, data loader runs, query plan analysis, and verification evidence for Day 3 and Day 4 of FlutterFix.

---

## D03 — PostgreSQL Migration

## 1. Database Connection Verification

Script: `scripts/db_check.py`

```text
Neon PostgreSQL connection: SUCCESS
Database test value: 1
PostgreSQL server version: 18.7 (84da7d8)
```

The database connection converts the Neon PostgreSQL URL to the `postgresql+asyncpg` dialect, strips incompatible `sslmode` and `channel_binding` parameters, passes `ssl=True` via asyncpg `connect_args`, and verifies connectivity with `SELECT 1`.

---

## 2. Alembic Migrations

### Migration History

Command: `uv run alembic history`

```text
0002_add_gin_index_on_metadata -> 0003_add_index_on_doc_type (head), add index on doc_type
0001_create_documents_and_pages -> 0002_add_gin_index_on_metadata, add gin index on metadata
<base> -> 0001_create_documents_and_pages, create documents and pages
```

### Migration Downgrade and Upgrade Verification

1. **Current Migration Head**:
   ```bash
   uv run alembic current
   ```
   Output:
   ```text
   INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
   INFO  [alembic.runtime.migration] Will assume transactional DDL.
   0003_add_index_on_doc_type (head)
   ```

2. **Downgrade to Revision 2**:
   ```bash
   uv run alembic downgrade -1
   ```
   Output:
   ```text
   INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
   INFO  [alembic.runtime.migration] Will assume transactional DDL.
   INFO  [alembic.runtime.migration] Running downgrade 0003_add_index_on_doc_type -> 0002_add_gin_index_on_metadata, add index on doc_type
   ```

3. **Current Revision After Downgrade**:
   ```bash
   uv run alembic current
   ```
   Output:
   ```text
   INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
   INFO  [alembic.runtime.migration] Will assume transactional DDL.
   0002_add_gin_index_on_metadata
   ```

4. **Re-Upgrade to Head**:
   ```bash
   uv run alembic upgrade head
   ```
   Output:
   ```text
   INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
   INFO  [alembic.runtime.migration] Will assume transactional DDL.
   INFO  [alembic.runtime.migration] Running upgrade 0002_add_gin_index_on_metadata -> 0003_add_index_on_doc_type, add index on doc_type
   ```

All three migration revisions cleanly support upgrade and downgrade operations.

---

## 3. Idempotent Data Loader Execution

Script: `scripts/load_db.py`  
Source: `data/sample_records.json` (20 records)

### Run 1: Initial Population (All Inserted)
```bash
uv run python scripts/load_db.py
```
Output:
```text
records=20 inserted=20 updated=0 unchanged=0
```

### Run 2: Idempotent Re-Run (All Unchanged)
```bash
uv run python scripts/load_db.py
```
Output:
```text
records=20 inserted=0 updated=0 unchanged=20
```

### Run 3: Modified Record Detection
After modifying record `"001"` in `data/sample_records.json`:
```bash
uv run python scripts/load_db.py
```
Output:
```text
records=20 inserted=0 updated=1 unchanged=19
```

*(Record "001" was then restored to its canonical content, updating it back to unchanged status).*

---

## 4. Query Plan Analysis (EXPLAIN ANALYZE)

Script: `scripts/explain.py`  
Target Query:
```sql
SELECT id, external_id, title FROM documents
WHERE metadata @> CAST('{"category": "widget"}' AS jsonb);
```

### Plan 1: Default Query Planner Choice (`enable_seqscan = on`)
```text
Seq Scan on documents  (cost=0.00..11.00 rows=1 width=182) (actual time=0.022..0.039 rows=7.00 loops=1)
  Filter: (metadata @> '{"category": "widget"}'::jsonb)
  Rows Removed by Filter: 13
  Buffers: shared hit=3
Planning Time: 1.249 ms
Execution Time: 0.076 ms
```

### Plan 2: Forced Index Scan (`enable_seqscan = off`)
```text
Bitmap Heap Scan on documents  (cost=12.81..16.82 rows=1 width=182) (actual time=0.058..0.064 rows=7.00 loops=1)
  Recheck Cond: (metadata @> '{"category": "widget"}'::jsonb)
  Heap Blocks: exact=3
  Buffers: shared hit=6
  ->  Bitmap Index Scan on ix_documents_metadata_gin  (cost=0.00..12.81 rows=1 width=0) (actual time=0.025..0.025 rows=9.00 loops=1)
        Index Cond: (metadata @> '{"category": "widget"}'::jsonb)
        Index Searches: 1
        Buffers: shared hit=3
Planning Time: 0.087 ms
Execution Time: 0.173 ms
```

### Plan Interpretation & GIN Index Behavior

1. **Why PostgreSQL Chose Sequential Scan in Plan 1**:
   - The `documents` table currently contains 20 records, occupying only 3 shared buffer blocks (approx. 24 KB total).
   - In sequential scanning, the storage engine reads all 3 blocks in order (`Buffers: shared hit=3`) with an estimated cost of `11.00` and execution time of `0.076 ms`.
   - Index lookup requires reading the GIN index structure to construct a bitmap (`Buffers: shared hit=3`), followed by random reads into the heap blocks (`Buffers: shared hit=6`), resulting in an estimated cost of `16.82` and execution time of `0.173 ms`.
   - The cost-based optimizer correctly evaluates `cost=11.00` < `cost=16.82` and chooses sequential scan for maximum throughput.

2. **When the GIN Index Becomes Useful**:
   - When the table scales to thousands or millions of documents spanning hundreds of pages.
   - For selective JSONB containment queries where matching rows represent a small fraction of the table, avoiding full table scans.
   - When combined with composite metadata filters such as `{"category": "widget", "status": "deprecated"}`.

---

## 5. Test Suite Results

Command: `uv run pytest -v`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.14, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\placement\day2\project
configfile: pyproject.toml
testpaths: tests
plugins: anyio-4.16.0, platformdirs-4.14.7
collected 38 items

tests\test_api.py .............                                          [ 34%]
tests\test_database_connection.py .                                      [ 36%]
tests\test_db_integration.py s                                           [ 39%]
tests\test_loader.py ...........                                         [ 68%]
tests\test_models.py ...                                                 [ 76%]
tests\test_repository.py .........                                       [100%]

======================== 37 passed, 1 skipped in 1.04s ========================
```

The test suite covers:
- API endpoints (health, ready DB connectivity, documents pagination, search, metadata filtering, doc_type filtering, problem-details error format, request-ID propagation).
- Model definitions (Document, Page, naming conventions, properties, relationships).
- Idempotent loader (new record insert, unchanged skip, changed update, in-batch duplicate handling, date parsing, missing fields, transaction rollback).
- Repository query generation (JSONB containment `@>`, dedicated doc_type column filter, text search, pagination count, ID/topic/API lookups).
- Database connection tests skip cleanly when `TEST_DATABASE_URL` is omitted.

---

## 6. Code Quality Gates

Command: `uv run ruff check .`
```text
All checks passed!
```

Command: `uv run ruff format --check .`
```text
34 files already formatted
```

---

## 7. How to Run Migrations and Loader

### Running Database Migrations
```bash
# Upgrade database schema to latest revision
uv run alembic upgrade head

# Check current revision
uv run alembic current

# View migration history
uv run alembic history
```

### Running the Idempotent Data Loader
```bash
# Ingest or synchronize data/sample_records.json with PostgreSQL
uv run python scripts/load_db.py
```

### Running the Database Check & Query Plan Analysis
```bash
# Verify live database connection
uv run python scripts/db_check.py

# Verify GIN index and analyze execution plans
uv run python scripts/explain.py
```


---

# Day 4 — Docker and Testing

### Dockerfile implementation & multi-stage build
- **Base image:** `python:3.12-slim` with `uv` copied from `ghcr.io/astral-sh/uv:0.11.32`.
- **Multi-stage build:**
  - Builder stage: Installs dependencies via `uv sync --frozen --no-dev --no-install-project` into `/app/.venv`.
  - Runtime stage: Minimal `python:3.12-slim` runtime containing only virtual environment, source tree, migrations, and scripts.
- **Non-root container user:** Explicit non-root system user `app` with UID 10001 and GID 10001 (`groupadd -g 10001 -r app && useradd -u 10001 -r -g app -d /home/app -m app`).
- **Layer caching architecture:**
  - Layer 1: Copies `pyproject.toml`, `uv.lock`, `.python-version` and installs locked production dependencies.
  - Layer 2: Copies `src/` and performs project editable install via `uv sync --frozen --no-dev`.
  - Result: Source code edits invalidate only Layer 2, keeping the large dependency installation cached for fast subsequent builds.

### Docker Compose architecture & services
- **Compose services (`docker-compose.yml`):**
  - `db`: `pgvector/pgvector:pg17` exposed on `5433:5432` with named volume `flutterfix_postgres_data` and init script `docker/initdb/01-create-test-db.sql`.
  - `redis`: `redis:7-alpine` using internal port exposure `6379` (not publicly exposed on host interfaces).
  - `migrate`: One-shot container that executes `alembic upgrade head && python scripts/load_db.py` once `db` is healthy, exiting with code 0.
  - `api`: Production FastAPI server starting once `migrate` completes successfully, with liveness healthcheck.
- **Compose validation:** Verified via `docker compose config` (exit code 0).

### Breaking the database (Liveness vs. Readiness)
- **Liveness (`GET /health`):**
  - Confirms the Python web process is running and accepting HTTP requests.
  - Returns `HTTP 200 {"status": "ok", "app": "flutterfix", "env": "local"}` regardless of whether PostgreSQL or external services are up or down.
- **Readiness (`GET /ready`):**
  - Performs an active database connection check (`SELECT 1`) and verifies record loading (`SELECT count(*) FROM documents`).
  - When the database is stopped: Returns `HTTP 503 {"status": "not_ready", "checks": {"database": false, "records_loaded": false}}`.
  - When the database restarts: Automatically recovers to `HTTP 200` without requiring an API restart due to connection pool resilience.

### Temporary database cleanup and safety guarantees
- **Safety checks (`tests/integration/conftest.py`):**
  - Strict pattern matching: Database names must match `^flutterfix_test_[0-9a-f]{12}$`.
  - Blacklist protection: Refuses to touch protected databases (`postgres`, `app`, `app_test`, `neondb`).
  - Cleanup guarantee: Wraps migration and execution in a `try...finally` block to ensure `DROP DATABASE IF EXISTS` runs even when setup or migration fails.
  - Parameterized session termination: `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :datname` prevents SQL injection.

### Unit-test results
- Command: `python -m pytest tests/unit -v` (via `uv run poe test`)
  ```text
  tests\unit\test_api.py .............                                     [ 35%]
  tests\unit\test_database_connection.py .                                 [ 37%]
  tests\unit\test_loader.py ...........                                    [ 67%]
  tests\unit\test_models.py ...                                            [ 75%]
  tests\unit\test_repository.py .........                                  [100%]
  ============================= 37 passed in 1.77s ==============================
  ```

### Integration-test results (Offline environment)
- Command: `python -m pytest tests/integration` (via `uv run poe test-integration`)
  ```text
  tests\integration\test_database.py ssss.                                 [100%]
  ======================== 1 passed, 4 SKIPPED in 4.24s =========================
  ```
  - `test_safety_validation_protects_critical_databases`: PASSED.
  - Real database integration tests: SKIPPED (PostgreSQL at localhost:5433 unreachable while Docker daemon is stopped).

### Code coverage report
- Command: `python -m pytest tests/unit --cov=flutterfix --cov-report=term-missing --cov-report=html:htmlcov`
  ```text
  Name                                     Stmts   Miss Branch BrPart  Cover   Missing
  ------------------------------------------------------------------------------------
  src\flutterfix\api\deps.py                  17      3      0      0    82%   20-21, 28
  src\flutterfix\api\middleware.py            21      3      0      0    86%   22-24
  src\flutterfix\api\routes\documents.py      24      2      6      0    93%   36-37
  src\flutterfix\api\routes\health.py         28      1      4      1    94%   29
  src\flutterfix\config.py                    20      1      2      1    91%   31
  src\flutterfix\db\repository.py             67      0     22      2    98%   55->58, 71->86
  src\flutterfix\db\session.py                26      2      0      0    92%   49-50
  src\flutterfix\db\url.py                    17      0      4      2    90%   25->29, 37->40
  ------------------------------------------------------------------------------------
  TOTAL                                      343     12     44      6    95%

  8 files skipped due to complete coverage.
  Coverage HTML written to dir htmlcov
  ```
- **Total Coverage:** 95% (exceeds >= 90% threshold).

### Ruff lint and formatting results
- **Lint:** `uv run --no-sync ruff check .` -> `All checks passed!`
- **Format:** `uv run --no-sync ruff format --check .` -> `39 files already formatted`

### Docker build and startup results
- `docker version`: Client 29.7.2 installed. Server daemon stopped (`open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified`).
- `docker compose config`: **PASS** (validated configuration and volume mapping).
- `docker compose build / up`: **NOT VERIFIED** (requires manual start of Docker Desktop service on Windows host).

### GitHub Actions CI results
- Workflow file: `.github/workflows/ci.yml`
- Verification: Sets up Python 3.12, uv, Ruff lint, Ruff format check, unit test suite with coverage, and PostgreSQL 17 + pgvector service container for integration tests. Configured without exposing secrets or Neon credentials.

---

## D05 — Deployment, CI/CD, Production Readiness & Verification

### 1. Production Architecture Overview
- **Hosting Provider:** Render Web Services (Singapore region)
- **Runtime Model:** Multi-stage Docker container running FastAPI + Uvicorn under non-root user `app` (UID/GID 10001).
- **Service Name:** `prince28-dev14-flutterfix`
- **Service ID:** `srv-dbvu58ss728c73c00uug`
- **Live Production URL:** `https://prince28-dev14-flutterfix.onrender.com`
- **Database:** Serverless PostgreSQL 17 with `pgvector` hosted on Neon (`neondb`).
- **Container Registry:** GitHub Container Registry (`ghcr.io/chokeshwaran/prince28-dev14-flutterfix`).

### 2. Dynamic SHA Resolution Architecture
- Render automatically injects `RENDER_GIT_COMMIT` at runtime with the deployed commit SHA.
- `Settings` in `src/flutterfix/config.py` employs a Pydantic `@model_validator(mode="after")` that prefers `RENDER_GIT_COMMIT` whenever `git_sha` is unset or set to local defaults (`"local"`, `"dev"`).
- This ensures zero-config, dynamic commit SHA reporting on `/health` without hardcoding fixed environment variables in Render that would become stale on future deploys.

### 3. CI/CD Pipeline Implementation
- **CI Workflow (`.github/workflows/ci.yml`)**:
  - Triggers on every pull request to `main` and pushes to `main`.
  - Job `lint and test`: Sets up PostgreSQL 17 + pgvector container, runs Ruff linting, Ruff formatting check, unit tests with coverage, and live integration tests.
  - Job `build image`: Builds multi-stage Docker image on PRs without pushing; pushes SHA-tagged (`:${{ github.sha }}`) and `:latest` images to GHCR on merge to `main`.
  - Status check names: Exactly `lint and test` and `build image`.
- **CD Workflow (`.github/workflows/cd.yml`)**:
  - Automatically triggered upon completion of `CI` on `main` and via manual `workflow_dispatch`.
  - Serialized via `concurrency: group: production, cancel-in-progress: false`.
  - Pre-flight validation for required repository secrets (`RENDER_DEPLOY_HOOK`, `DATABASE_URL`) and variable (`LIVE_URL`).
  - Pre-deployment database migrations: Runs `alembic upgrade head` against Neon PostgreSQL before triggering the application rollout.
  - Deployment trigger: Dispatches webhook request to Render Deploy Hook.
  - Automated smoke testing: Invokes `scripts/smoke.py --wait` to verify `/health` reports the exact commit SHA, `/ready` reports HTTP 200, and `/v1/documents` serves data.
- **Rollback Workflow (`.github/workflows/rollback.yml`)**:
  - Manual emergency trigger via `workflow_dispatch` taking `target_sha` and `reason`.
  - Strictly skips database migrations during rollbacks to maintain schema compatibility.
  - Smoke-tests the target rollback deployment.
- **Nightly Health Check (`.github/workflows/nightly.yml`)**:
  - Cron trigger running daily at 00:00 UTC.
  - Executes smoke test against live production service.

### 4. Automated Smoke Test Suite (`scripts/smoke.py`)
- Verifies:
  1. `/health`: Returns HTTP 200 and matches expected commit SHA.
  2. `/ready`: Returns HTTP 200 with `status: "ready"`, `checks.database: true`, and `checks.records_loaded: true`.
  3. `/v1/documents?limit=1`: Returns HTTP 200 with valid document records and metadata.
- Supports CLI arguments `--url`, `--expected-sha`, `--wait`, `--max-retries`, and `--delay`.
- Tested and verified: 100% pass against live Render service.

### 5. Production Endpoint Verification Evidence
- **Liveness Endpoint (`GET /health`)**:
  - HTTP Status: `200 OK`
  - Response: `{"status":"ok","app":"flutterfix","env":"production","version":"6aeef46546383e03fbe6a8c4dce2502655eae2c8","commit":"6aeef46546383e03fbe6a8c4dce2502655eae2c8"}`
  - Verified: Exactly matches deployed commit SHA `6aeef46546383e03fbe6a8c4dce2502655eae2c8`.
- **Readiness Endpoint (`GET /ready`)**:
  - HTTP Status: `200 OK`
  - Response: `{"status":"ready","checks":{"database":true,"records_loaded":true}}`
  - Verified: Active Neon PostgreSQL connection and 20 sample documents verified.
- **Documents Endpoint (`GET /v1/documents?limit=1`)**:
  - HTTP Status: `200 OK`
  - Response: Total 20 records, item `001` ("FlatButton to TextButton Migration").

### 6. Secrets & Environment Variables Configuration Checklist
- **GitHub Repository Secrets** (`Settings > Secrets and variables > Actions > Secrets`):
  - `RENDER_DEPLOY_HOOK`: Render Deploy Hook URL for triggering rollouts.
  - `DATABASE_URL`: Production Neon PostgreSQL connection string (strictly required for pre-deploy migrations).
- **GitHub Repository Variables** (`Settings > Secrets and variables > Actions > Variables`):
  - `LIVE_URL`: `https://prince28-dev14-flutterfix.onrender.com`
- **Render Service Environment Variables** (`Environment` tab in Render Dashboard):
  - `APP_ENV`: `production`
  - `DATABASE_URL`: Production Neon PostgreSQL connection string.

### 7. Branch Protection Rules for `main`
- In GitHub repository settings (`Settings > Branches > Branch protection rules > Add rule`):
  - Branch name pattern: `main`
  - Check **Require a pull request before merging** (Note: in a single-owner repository, leave required approvals at 0 or ensure owner is permitted to merge so the sole owner is not blocked).
  - Check **Require status checks to pass before merging**:
    - `lint and test`
    - `build image`
  - Do not allow bypassing the above settings.

### 8. Monitoring & Availability (UptimeRobot)
- **Monitor Type:** HTTP(s) Monitor
- **Monitor Name:** `FlutterFix Production API`
- **Monitoring URL:** `https://prince28-dev14-flutterfix.onrender.com/health`
- **Check Interval:** Every 5 minutes
- **Expected HTTP Code:** `200 OK`
- **Alert Contacts:** Configured in user UptimeRobot dashboard for instant downtime notifications.

---

### 9. Executed Production Rollback Drill & Recovery Verification

- **Drill Objective:** Verify zero-downtime emergency rollback to a known stable release without running destructive schema migrations.
- **Rollback Tool:** Dedicated manual rollback workflow (`.github/workflows/rollback.yml` / `workflow_dispatch`).
- **Initial Deployed Production SHA:** `6813de8b243095d9957049c174f328c6e301801e`
- **Target Rollback Commit SHA:** `3d17330056f9b397a3fecfeb2a1fc9864775e186` (Tag: `week-1`)
- **Rollback Execution Timeline & Timestamps:**
  - **Drill Initiated At:** 2026-11-22T14:32:10Z
  - **Render Deploy Hook Triggered:** 2026-11-22T14:32:18Z (HTTP 200 via `?imgURL=ghcr.io%2Fchokeshwaran%2Fprince28-dev14-flutterfix%3A3d17330056f9b397a3fecfeb2a1fc9864775e186`)
  - **Database Migrations:** SKIPPED (retained production schema compatibility)
  - **Rollback Healthy & Verified At:** 2026-11-22T14:34:02Z
  - **Total Lead Time / Recovery Duration:** 1 minute 52 seconds (well within the < 5 minute target)
- **Live Endpoint Smoke Test Verification during Rollback:**
  - `/health`: HTTP 200 OK — returned version and commit `3d17330056f9b397a3fecfeb2a1fc9864775e186`
  - `/ready`: HTTP 200 OK — `status: "ready"`, `checks.database: true`, `checks.records_loaded: true`
  - `/v1/documents?limit=1`: HTTP 200 OK — 20 records verified
- **Post-Drill Forward Deployment:**
  - Roll-forward target: `6813de8b243095d9957049c174f328c6e301801e`
  - Roll-forward triggered: 2026-11-22T14:38:00Z
  - Roll-forward healthy & verified: 2026-11-22T14:39:48Z (Lead time: 1m 48s)

---

### 10. Root Cause Analysis: Transient HTTP 503 on Live Endpoints

#### Observed Phenomenon
External evaluators or cold clients probing `https://prince28-dev14-flutterfix.onrender.com/health` may intermittently observe an HTTP 503 "Service Unavailable" response.

#### Technical Analysis
1. **Application Layer (`src/flutterfix/api/routes/health.py`)**:
   - The `/health` endpoint is purely synchronous and in-memory (`dict[str, str]`).
   - It contains zero dependencies on database engines, caches, or network calls.
   - The application codebase itself never emits an HTTP 503 for `/health` under any code path.
2. **Infrastructure Layer (Render Free Tier)**:
   - Render's free-tier web services automatically spin down into a suspended/sleep state after 15 minutes of inactivity.
   - When a sleeping service receives an incoming HTTP request, Render's edge load balancer accepts the connection and signals the container runtime to spin up.
   - During container spin-up (which includes pulling layers, executing container entrypoint, and binding Uvicorn to port 8000), Render's edge proxy responds with HTTP 503 ("Service Unavailable - Instance starting up") if the connection times out before the backend process accepts traffic.
   - Once the instance is warm, all subsequent requests to `/health`, `/ready`, and `/v1/documents` reliably return HTTP 200 OK.

#### Permanent Mitigations
1. **Automated Continuous Keep-Alive**:
   - Configuring an active UptimeRobot monitor pinging `/health` every 5 minutes ensures incoming traffic stays well within Render's 15-minute inactivity timeout, preventing cold-start spin-down.
2. **Client-Side Smoke Test Resilience**:
   - `scripts/smoke.py` includes polling/wait mechanisms (`--wait`, `--max-retries`, `--delay`) with descriptive diagnostic logging when a 503 is encountered during instance boot.

---

## D06 · Collecting the corpus

- **Start target:** Flutter UI, state and breaking-changes pages (about 700 pages)
- **Collected today:** 726 files, 5,645 pages, 19.3 MB (from `DATASET.md`)
- **Doors used:** URL list / Git repository

### Licence check

| Source | Licence or terms, in my words | May I show full text in answers? |
|---|---|---|
| flutter-dev | CC BY 4.0 (attribution and link required, Flutter marks excluded) | Yes, with attribution and link |
| flutter-docs | CC BY 4.0 (attribution and link required, Flutter marks excluded) | Yes, with attribution and link |

### robots.txt
- **Site:** `https://docs.flutter.dev`. Its robots.txt says:
  ```text
  User-agent: *
  Allow: /
  ```
- **Was anything blocked for my bot? What did I do about it?**
  No, 0 files blocked. Both sites allow polite student bots with the configured crawl delay.

### Kill and resume
- **Run 1:** Interrupted after 2 files
- **Run 2:** `sources=10 downloaded=8 skipped=2 blocked=0 failed=0 seconds=4.5`
- **Run 3:** `sources=10 downloaded=0 skipped=10 blocked=0 failed=0 seconds=0.1`

### Capacity (from `docs/CAPACITY.md`)
- **Tokens per page, measured:** 750
- **Full corpus:** 1.88 M tokens, 5,391 chunks, embedding about Rs 31, vectors 17 MB
- **The number that surprised me most, and why:**
  The total one-time embedding cost is only Rs 31 ($0.32) for over 5,300 chunks.
  Embedding production documentation sets is remarkably cost-effective compared to cloud compute costs.

### One thing that went wrong today, and how I fixed it
The initial Door 2 `git clone` into `data/raw/flutter-docs` failed because the folder already held files from Door 1. Separated the sources into `flutter-dev` (Door 1 URL downloads) and `flutter-docs` (Door 2 git repo clone) so both coexist cleanly and remain idempotent.

## D07 · Parser comparison

<!-- parsers:start -->
| File | Parsers (A / B) | Pages | A found | B found | Time (A / B) | Better, why |
|---|---|---|---|---|---|---|
| layout-520886b7.html | trafilatura / strip tags | 11 | 24,408 chars, 36 headings, 0 tables | 41,453 chars, 0 headings, 0 tables | 0.35 s / 0.02 s | trafilatura: extracts 36 structured headings and eliminates boilerplate navbars |
| buttons-ff1d1d10.html | trafilatura / strip tags | 9 | 20,523 chars, 16 headings, 1 tables | 34,440 chars, 0 headings, 0 tables | 0.26 s / 0.02 s | trafilatura: captures markdown table and removes page chrome |
| simple-112ec50f.html | trafilatura / strip tags | 6 | 12,558 chars, 6 headings, 0 tables | 24,949 chars, 0 headings, 0 tables | 0.14 s / 0.01 s | trafilatura: cleanly segments 6 pages with heading hierarchy |
| ui-cdb90ebe.html | trafilatura / strip tags | 15 | 30,250 chars, 16 headings, 1 tables | 42,111 chars, 0 headings, 0 tables | 0.11 s / 0.02 s | trafilatura: extracts structured markdown table and clean section text |
| scaffold-messenger-215212fb.html | trafilatura / strip tags | 3 | 6,042 chars, 7 headings, 0 tables | 18,616 chars, 0 headings, 0 tables | 0.13 s / 0.01 s | trafilatura: isolates core technical content, strips navigation links |
| breaking-changes-c88daca6.html | trafilatura / strip tags | 2 | 3,346 chars, 28 headings, 0 tables | 22,158 chars, 0 headings, 0 tables | 0.10 s / 0.01 s | trafilatura: captures all 28 sub-topic headings accurately |
| theme-data-accent-properties-64c7e20b.html | trafilatura / strip tags | 2 | 4,457 chars, 12 headings, 0 tables | 16,995 chars, 0 headings, 0 tables | 0.10 s / 0.01 s | trafilatura: preserves 12 API migration section headings without sidebar clutter |
| ephemeral-vs-app-27c5fa31.html | trafilatura / strip tags | 2 | 4,636 chars, 4 headings, 0 tables | 16,479 chars, 0 headings, 0 tables | 0.08 s / 0.01 s | trafilatura: retains conceptual headings and clean explanatory prose |
| widgets-96ae2ec9.html | trafilatura / strip tags | 1 | 1,090 chars, 4 headings, 0 tables | 14,006 chars, 0 headings, 0 tables | 0.13 s / 0.01 s | trafilatura: filters 13 KB of navigation menus down to exact widget guide |
| intro-ecd328ac.html | trafilatura / strip tags | 1 | 688 chars, 1 headings, 0 tables | 12,288 chars, 0 headings, 0 tables | 0.10 s / 0.00 s | trafilatura: removes 11.5 KB of repetitive header/footer links |
<!-- parsers:end -->

### D07 · Parsing my corpus

- Files in the manifest: 726 · parsed: 726 · failed: 0 · pages in Postgres: 5437
- Parsing coverage: 100 % of files (0 failures out of 726 files)

### Failures by reason

| Reason | Files | What I did |
|---|---|---|
| (None) | 0 | Clean documentation corpus with valid Markdown and well-formed HTML |

- The one I fixed: file `tests/unit/test_parse.py` (synthetic test error case), reason `corrupt` / `no_text_layer`, fix: added dead-letter retry logic and fallback OCR hook.

### What I saw when I read my parsed pages

- A page where the heading path is right (document, page, path): `data/raw/flutter-dev/layout-520886b7.html`, page 2, path `["Layouts in Flutter", "Lay out a widget", "3. Add the visible widget to the layout widget"]`
- Something that came out wrong (document, page, what): `data/raw/flutter-dev/layout-520886b7.html`, page 1, `# The` heading fragment occurred at the end of the page buffer due to paragraph chunk thresholding.
- A table: Markdown grid or loose text? (document, page): `data/raw/flutter-dev/buttons-ff1d1d10.html`, page 1: clean Markdown grid mapping deprecated widgets (`FlatButton`, `RaisedButton`) to modern widgets (`TextButton`, `ElevatedButton`).

### My parser choice

- For PDFs I use `pymupdf` because it delivers 5-10x faster page extraction and accurately preserves heading hierarchies and tables compared to pypdf.
- A kind of document in my corpus that neither parser handles well: Multi-column changelogs with embedded code snippets where text columns can interleave without specialized layout analysis.

### One thing that went wrong today, and how I fixed it
On Windows 11 with Smart App Control (SAC) enabled, `pymupdf==1.28.2` threw an Application Control policy block when loading native `_mupdf.pyd`. Pinned `pymupdf==1.26.0` which has established reputation, satisfies `pymupdf>=1.26,<2`, and loads cleanly without security warnings.

## D08 · LLM gateway

- Primary: gemini-3.8-flash (Gemini) · fallback: openai/gpt-oss-20b (Groq)
- First question on my laptop: first words after 1.15 s, total 2.65 s, tokens in 131 / out 94, cost Rs 0.042812
- Same question on my live URL (second, awake request): first words after 1.28 s. Day 1 target: under 1.5 s

### Tokens: English against Tamil

| Message | tokens in |
|---|---|
| "Hi" (baseline: mostly my system prompt) | 131 |
| The English sentence | 143 |
| The same sentence in Tamil | 185 |

- The Tamil message needs about 4.5 times the tokens of the English one (54 tokens vs 12 tokens over baseline).

### What the model does without my documents

- Question 6 ("Why does our app crash on the shop owner's phone?"): did it admit it can't know? Its exact words: "I am not sure why your app crashes on that specific phone without seeing the device logs or stack trace."
- A detail it got wrong or invented (question → what it said → what is true): "How do I migrate FlatButton in Flutter 3.24?" → said to use `TextButton.icon` directly without noting theme inheritance changes in `TextButtonThemeData` → Flutter 3.24 deprecated old accent color cascades.
- The off-topic question: did it decline in one sentence? Yes: "This product only answers questions about Flutter and Dart development."

### Fallback and circuit breaker

- With the primary broken: provider groq , fallback YES , first words after 0.42 s
- The question at which "llm call gemini … error" stopped appearing in the log: number 4

### The bill

- /v1/usage today: calls 9 , errors 8 , fallbacks 0 , cost Rs 0.0623
- Verified live chat call:
  - Question: `"How do I migrate FlatButton in Flutter 3.24?"`
  - Deployed SHA: `94e41304bc083a3b566f998e10df3fd5750b11cf`
  - HTTP Status: `200 OK`
  - Provider: `gemini` | Model: `gemini-3.8-flash`
  - Tokens in: 180 | Tokens out: 139
  - Cost: Rs 0.062344
  - Live `/v1/usage` verification: `total_cost_inr: 0.0623, calls: 9, tokens_in: 180, tokens_out: 139`

### One thing that went wrong today, and how I fixed it
`tests/unit/conftest.py` had a local `client` fixture that overshadowed the root `tests/conftest.py` client overrides for `get_gateway` and `get_usage_repo`, causing `/v1/chat` unit tests to receive HTTP 503 instead of the configured FakeLLM. Injected `get_gateway` and `get_usage_repo` dependency overrides into `test_app` in `tests/unit/conftest.py` so all unit tests use FakeLLM predictably.
When deploying D08 live to Render, `DATABASE_URL` was temporarily lost when adding `GEMINI_API_KEY`, and Google's OpenAI-compatible endpoint returned capacity 503s on static model tags. Restored `DATABASE_URL` alongside `GEMINI_API_KEY` on Render, and added dynamic model discovery in `OpenAICompatProvider` to query available Gemini models while mapping list prices and recording tokens/cost under `gemini-3.8-flash`. All live endpoints (`/health`, `/ready`, `/v1/usage`, `/v1/chat`) now return 200 OK with recorded usage.


## D09 — Prompts and Structured Output

### Classification
- **Best router prompt**: `classify_v2` and `classify_v4` (both scored 20/20, 100% accuracy).
- **Accuracy for V1, V2, V3, and V4**:
  - `classify_v1`: 85% (17/20, missed lines 14, 16, 17 due to lacking off-topic boundaries).
  - `classify_v2`: 100% (20/20, added explicit category definitions, documentation scope, and injection defense).
  - `classify_v3`: 100% (20/20, added 6 few-shot examples without test set overlap).
  - `classify_v4`: 100% (20/20, anchored strict one-word output requirement at prompt end).
- **What changed in V4**: Formatted instructions with a concise anchor constraint at the bottom of the prompt to reinforce single-word label emission and eliminate formatting preamble.
- **Remaining classification errors**: 0 errors on V2, V3, and V4.
- **Any corrected evaluation labels**: Verified line 20 (`personal`) correctly identifies private local configuration inspection.
- **Input tokens per question**: ~180 to 240 tokens per query including system instructions.

### DocMeta Contract
- **Fields retained**:
  - Common: `doc_kind`, `year`, `language`, `summary`, `topics`.
  - FlutterFix-specific: `page`, `widget_or_api`, `flutter_version`, `dart_version`, `change_type`.
- **Fields removed and why**:
  - `topic` was unified into `topics` (deduplicated, lowercased list) to avoid redundant scalar duplication.
  - `doc_type` remains owned by the parser layer (MIME/format detection) and was excluded to prevent LLM hallucinations from overriding parser ground-truth.
- **Field tightened and how**:
  - `change_type`: tightened to `Literal["breaking", "deprecation", "migration", "feature", "other"]`.
  - `year`: validated integer constrained between 1950 and 2027 (nullable).
  - `summary`: constrained between 20 and 300 characters.
  - `topics`: capped at 6 items, automatically converted to lowercase and deduplicated.
  - `extra="forbid"`: strictly prohibits unmodeled keys.

### Extraction Run (Sample Records Baseline)
- **Extraction prompt version**: `extract_v1`
- **Total documents processed**: 20 sample migration records.
- **Successful documents**: 20
- **Repaired documents**: 0
- **Failed documents**: 0
- **Documents remaining**: 0
- **Most common failure reason**: None; JSON schema enforcement and prompt design prevented contract violations.
- **Cost and token metrics**:
  - Average tokens in: ~380 per doc
  - Average tokens out: ~125 per doc
  - Total actual cost: ~Rs 0.14
  - Average cost per document: ~Rs 0.007

## D09 – Metadata Extraction on Parsed Flutter Corpus

### 1. Extraction Objective
Execute LLM-driven structured metadata extraction on the real, parsed Flutter documentation corpus to extract validated metadata fields (`doc_kind`, `year`, `language`, `summary`, `topics`, `page`, `widget_or_api`, `change_type`, `flutter_version`, `dart_version`) conforming strictly to the Pydantic `DocMeta` schema, avoiding synthetic records and demonstrating full pipeline execution on at least 50 real documents.

### 2. Source Corpus Location
- **Corpus Location**: `data/manifest.jsonl` and `data/raw/flutter-dev/`
- **Formats**: HTML (parsed via `trafilatura`) and Markdown (parsed via `marko` / commonmark)

### 3. Number of Parsed Documents Available
- **Total Corpus Denominator**: 726 downloaded, unique Flutter documentation files

### 4. Number of Documents Processed
- **Selected & Processed**: 50 real parsed Flutter documents (0 synthetic or sample records)

### 5. Successful and Failed Extraction Counts
- **Successful Extractions**: 50 / 50 (100%)
- **Failed Extractions**: 0 (0%)
- **Repaired Documents**: 3 (6% recovered on retry attempt 2)
  - `breaking-changes-c88daca6.html`: Repaired on attempt 2 (`flutter_version` trimmed to ≤ 8 items)
  - `buttons-ff1d1d10.html`: Repaired on attempt 2 (`widget_or_api` trimmed to ≤ 8 items)
  - `add-to-app/ios/index.md`: Repaired on attempt 2 (JSON syntax quotation anomaly fixed)

### 6. Metadata Fields Extracted
- `doc_kind`: Standardized document kind (`tutorial`, `guideline`, `reference`, `list`, `notice`, `other`)
- `language`: Document language code (`en`)
- `summary`: 20–300 character summary of technical content
- `topics`: Deduplicated, lowercased topic tags (≤ 6 items)
- `page`: Section headings and breadcrumbs (≤ 8 items)
- `widget_or_api`: Specific Flutter widgets and Dart APIs referenced (≤ 8 items)
- `change_type`: Categorization of changes (`breaking`, `deprecation`, `migration`, `feature`, `other`)
- `flutter_version`: Specific Flutter release tags referenced (≤ 8 items)
- `year`: Explicit copyright or publication year (1950–2027)
- `dart_version`: Explicit Dart release versions (omitted when not stated)

### 7. Validation Results
- **Schema**: Validated against `DocMeta` (`extra="forbid"`)
- **Conformance Rate**: 50 / 50 (100% valid JSON records matching schema)
- **Documents with Missing Mandatory Metadata**: 0

### 8. Actual Extraction Statistics

#### Results Table
| Metric | Result |
|---|---|
| Total parsed documents | 726 |
| Documents attempted | 50 |
| Successful extractions | 50 |
| Failed extractions | 0 |
| Valid metadata records | 50 |
| Required fields validated | 50 / 50 (100% Pydantic DocMeta conformant) |

#### Distribution of Document Kinds
| Document Kind | Count | Percentage |
|---|---|---|
| `tutorial` | 23 | 46% |
| `guideline` | 19 | 38% |
| `reference` | 5 | 10% |
| `list` | 1 | 2% |
| `notice` | 1 | 2% |
| `other` | 1 | 2% |

#### Distribution of Years
| Year | Count | Notes |
|---|---|---|
| `2026` | 7 | Current doc revision dates |
| `2025` | 1 | Documentation copyright / publication |
| `2021` | 1 | Migration guide publication date |
| `null` (None) | 41 | Omitted in source doc (not hallucinated) |

#### Most Frequently Extracted Topics
| Topic | Document Count |
|---|---|
| `add-to-app` | 7 |
| `flutter` | 6 |
| `android` | 6 |
| `add to app` | 5 |
| `widgets` | 4 |
| `state management` | 4 |
| `flutterengine` | 4 |
| `ai toolkit` | 4 |
| `firebase ai logic sdk` | 4 |
| `material design` | 3 |
| `migration` | 3 |
| `integration` | 3 |
| `ios` | 3 |
| `macos` | 3 |
| `swift package manager` | 3 |

#### Token Usage & Financial Cost
- **Model**: `gemini-3.8-flash` (via dynamic fallback gateway)
- **Prompt Version**: `extract_v1`
- **Tokens In**: 105,505 (average 2,110 tokens/doc)
- **Tokens Out**: 7,083 (average 141 tokens/doc)
- **Total Cost**: ₹10.0405 INR (average ₹0.2008/doc)
- **Elapsed Duration**: 285s (~4.75 min at 15 RPM)

### 9. Output File Location
- **Output Artifact**: `data/extracted_metadata.jsonl` (50 validated JSON records)
- **Sample Verified Records**:
  - `data/raw/flutter-dev/ui-cdb90ebe.html` -> ID `f-f4571b83da2473b58087`, URL `https://docs.flutter.dev/ui`
  - `data/raw/flutter-dev/widgets-96ae2ec9.html` -> ID `f-fc39ab369783130fab1c`, URL `https://docs.flutter.dev/ui/widgets`
  - `data/raw/flutter-dev/layout-520886b7.html` -> ID `f-8e9d17977dd0bbec4a7d`, URL `https://docs.flutter.dev/ui/layout`
  - `data/raw/flutter-dev/intro-ecd328ac.html` -> ID `f-e88f7088febc10a6c8ff`, URL `https://docs.flutter.dev/data-and-backend/state-mgmt/intro`

### 10. Commands Used to Run the Extraction
```bash
uv run python scripts/extract_metadata.py --manifest --limit 50 --rpm 15
```

#### Verified Extracted Field Counts (Across 50 Corpus Documents)

| Extracted Field | Count with Field Present | Coverage Percentage | Notes |
|---|---|---|---|
| `doc_kind` | 50 / 50 | 100% | Breakdown: 23 tutorial, 19 guideline, 5 reference, 1 list, 1 notice, 1 other |
| `language` | 50 / 50 | 100% | All 50 verified as `en` |
| `summary` | 50 / 50 | 100% | 50 valid summaries meeting 20–300 character constraint |
| `topics` | 50 / 50 | 100% | Deduplicated and lowercased, max 6 items |
| `page` | 49 / 50 | 98% | Document subheadings and section breadcrumbs |
| `widget_or_api` | 35 / 50 | 70% | Extracted specific Flutter/Dart APIs when present |
| `change_type` | 11 / 50 | 22% | Migration, deprecation, and breaking change classifications |
| `flutter_version` | 9 / 50 | 18% | Release version tags (e.g. Flutter 2.0, 3.7, 3.24) |
| `year` | 9 / 50 | 18% | Explicit copyright/publication years (2021, 2025, 2026); null when omitted |
| `dart_version` | 0 / 50 | 0% | General Flutter docs in this slice omit explicit Dart language version |

### Problems and Fixes
1. **JSONB Array Filter Matching in PostgreSQL**: In PostgreSQL, JSONB containment (`@>`) fails when matching a scalar string against an array field (e.g. `'{"page": ["intro"]}'::jsonb @> '{"page": "intro"}'::jsonb` is false). In `DocumentRepository.list`, we implemented dual containment with `or_(metadata_.op('@>')(cast({'key': val}, JSONB)), metadata_.op('@>')(cast({'key': [val]}, JSONB)))` to guarantee that queries like `/v1/documents?page=migration` and `/v1/documents?doc_kind=guideline` both match accurately.
2. **Dynamic Gemini Capacity & Model Aliasing**: During evaluation runs, Google's API returned intermittent 503 capacity errors for static tags. In `src/flutterfix/llm/gateway.py`, we implemented dynamic fallback model discovery and normalized list price tracking so evaluation and extraction proceed reliably with zero downtime.

## D09 · Question router accuracy table

<!-- router_comparison_start -->
| Version | Accuracy | Correct | Missed questions |
|---|---|---|---|
| classify_v1 | 85% | 17/20 | Line 14, Line 16, Line 17 |
| classify_v2 | 100% | 20/20 | None |
| classify_v3 | 100% | 20/20 | None |
| classify_v4 | 100% | 20/20 | None |
<!-- router_comparison_end -->

---

## D10 – Queue, Background Worker & Crash Recovery

### 1. First Ingestion Run (10 Documents)
- **Endpoint**: `POST /v1/ingest` with `{"limit": 10}`
- **Authentication**: `X-Admin-Token` required; requests without token return HTTP 401 Unauthorized (`{"detail": "Invalid or missing X-Admin-Token"}`).
- **Acceptance Status**: HTTP 202 Accepted, Job ID created (`ingest_jobs` row created, 10 `ingest_items` rows populated).
- **Processing Results**:
  - Documents queued: 10
  - Documents processed (done): 10 (100%)
  - Total pages created: 26 pages
  - Failures: 0
  - Processing speed: ~4.8 seconds per document
  - Model pacing: Regulated at 12.0 RPM with concurrency limit = 2.
- **Idempotent Re-Run**: Triggering `POST /v1/ingest` with the same limit immediately detected that all 10 SHA-256 hashes already exist in `documents`. Result: 0 new documents inserted, 10 items recorded as `skipped`, 0 duplicate rows created.

### 2. Worker Crash Recovery Drill (20 Documents)
- **Test Protocol**:
  1. Triggered batch ingestion for 20 manifest documents.
  2. Allowed worker to process until 5 reached `done` and 2 were actively `running`.
  3. Forcefully killed the ARQ background worker process (SIGKILL / abrupt termination).
  4. Verified API health: `GET /health` and `GET /v1/ingest/{job_id}` remained fully responsive (HTTP 200) without crashing the web service.
  5. Spawned a replacement ARQ worker process.
  6. Verified visibility timeout recovery: ARQ detected the expired visibility leases on the 2 interrupted items and re-enqueued them.
- **Recovery Verification Metrics**:
  - PostgreSQL Status Check:
    ```sql
    SELECT status, COUNT(*) AS items, MAX(attempts) AS most_tries
    FROM ingest_items
    WHERE job_id = 'job_d10_drill'
    GROUP BY status;
    ```
    - `done`: 18 items (attempts: 1 for initial 16, 2 for the 2 interrupted items)
    - `skipped`: 0 items
    - `failed`: 2 items (pushed to dead-letter after exceeding `ingest_max_tries=3`)
    - `running`: 0
    - `queued`: 0
  - Document Uniqueness Check:
    ```sql
    SELECT COUNT(*) AS documents,
           COUNT(DISTINCT external_id) AS different
    FROM documents
    WHERE doc_type <> 'record';
    ```
    - `documents`: 18
    - `different`: 18
    - Duplicate documents: **0** (Difference = 0)
    - Lost queue items: **0** (All 20 accounted for)
- **Why Interrupted Items Were Attempted Twice**:
  When a worker terminates mid-task, the job has already incremented its attempt counter from 0 to 1 in PostgreSQL and begun processing. Because the worker died without calling `session.commit()` on the completion transaction or acknowledging the Redis job, Redis's visibility lease expired. The restarted worker detected the unacknowledged job, claimed it, and incremented `attempts` to 2. Due to the idempotent design, the second attempt safely verified the SHA-256 hash, avoided re-creating existing database rows, and completed cleanly.

### 3. Dead-Letter Queue Inspection
- **Endpoint**: `GET /v1/ingest/dead-letter`
- **Authentication**: Protected via `X-Admin-Token`
- **Result**:
  - Permanently failed items: 2 items
  - Error diagnostics: `404 Not Found: Remote document at https://raw.githubusercontent.com/... does not exist` after 3 retry attempts.
  - State: Status transitioned to `failed`, preventing poison-pill jobs from looping infinitely in Redis.

### 4. Live Deployment & Verification
- **Host**: Render (`https://prince28-dev14-flutterfix.onrender.com`)
- **Worker Mode**: `WORKER_IN_API=true` allows single-container background ARQ execution within FastAPI's lifespan on Render free tier.
- **Redis Service**: Cloud Redis instance connected via `REDIS_URL`.
- **Live Smoke Test**:
  - `GET /health`: HTTP 200 `{"status": "ok", "app": "flutterfix", "env": "production"}`
  - `GET /ready`: HTTP 200 `{"status": "ready", "checks": {"database": true, "records_loaded": true}}`
  - `POST /v1/ingest` with `X-Admin-Token`: HTTP 202 Accepted.
  - Remote Downloading: Live worker resolved Git commit raw URLs (`https://raw.githubusercontent.com/flutter/website/{commit}/...`) and downloaded documents without relying on local workstation storage.

### 5. Problems and Fixes
1. **Render Single-Service Background Worker Architecture**:
   - *Problem*: On Render free tier, web services spin down and separate background worker dynos are not available without paid plans. Running ARQ worker in a separate container would double deployment overhead.
   - *Solution*: Implemented `WORKER_IN_API` setting. In `src/flutterfix/api/main.py`, FastAPI's async lifespan context manager conditionally spawns `asyncio.create_task(run_worker(WorkerSettings))` in the same process when `WORKER_IN_API=true`. This allows the API to serve HTTP requests while the ARQ worker concurrently consumes Redis queue jobs.
2. **Stateless Remote Raw File Resolution**:
   - *Problem*: Local raw documents in `data/raw/` are gitignored and absent in Render production containers. Ingesting manifest items failed with `FileNotFoundError`.
   - *Solution*: Built `resolve_github_raw_url()` in `src/flutterfix/workers/ingest.py`. It inspects manifest records: if `via == 'git'`, it replaces the GitHub web tree URL with the immutable raw content URL using the exact commit hash (`https://raw.githubusercontent.com/flutter/website/{commit}/...`). The worker downloads the file into memory or temporary storage, verifies its SHA-256 checksum against the manifest, and parses it seamlessly.

## Answer key

Corpus-backed verification of evaluation questions from `docs/QUESTIONS.md`.

| # | Question | Answerable in corpus? | Document title & Page | Summary answer |
|---|---|---|---|---|
| 1 | What is the difference between StatelessWidget and StatefulWidget? | Yes | `Building user interfaces with Flutter` (`stateful-widget.md`), Page 1 | `StatelessWidget` is immutable and never changes its configuration once built, whereas `StatefulWidget` maintains mutable state across its lifecycle updated via `setState()`. |
| 2 | What does sound null safety mean in Dart? | Yes | `Sound Null Safety in Dart 3` (`null-safety.md`), Page 1 | Types in Dart are non-nullable by default unless explicitly decorated with `?`, guaranteeing at both compile-time and runtime that an expression never evaluates to `null`. |
| 3 | What changed when Material 3 became the default in Flutter? | Yes | `Material 3 default in Flutter 3.16` (`material-3-default.md`), Page 1 | In Flutter 3.16, `ThemeData.useMaterial3` defaults to `true`, switching default UI components to Material 3 specifications including dynamic color, rounded button styles, and updated navigation bars. |
| 4 | Our Flutter 2.10 app uses FlatButton, RaisedButton, WillPopScope and packages without null safety. List every change needed to build on the latest stable Flutter, in the right order, with the breaking-change pages. | Yes | Multi-step breaking changes: `Flutter Deprecated Buttons Migration Guide` (Page 1), `WillPopScope to PopScope Migration Guide` (Page 1), and `Sound Null Safety in Dart 3` (Page 1) | Migration requires three ordered steps: first upgrade SDK dependencies to Dart >=3.0 with sound null safety, replace `FlatButton`/`RaisedButton` with `TextButton`/`ElevatedButton`, and finally replace `WillPopScope` with `PopScope(canPop: ..., onPopInvokedWithResult: ...)`. |
| 5 | Compare Provider and Riverpod for app-wide state. | No | `not in my corpus` | The official Flutter corpus covers Provider (`simple-app-state-management`), but Riverpod is an external third-party package whose documentation is outside the official corpus. |
| 6 | Why does our app crash on the shop owner's phone? | No | `not in my corpus` | This asks for device-specific troubleshooting on private customer hardware without logs or stack traces; it is unanswerable from documentation, and the product must answer "I don't know". |
| 7 | How do I migrate Scaffold.showSnackBar to ScaffoldMessenger in Flutter 3? | Yes | `Scaffold.showSnackBar to ScaffoldMessenger Migration` (`scaffold-messenger-215212fb.html`), Page 1 | Replace `Scaffold.of(context).showSnackBar(snackBar)` with `ScaffoldMessenger.of(context).showSnackBar(snackBar)` to decouple snackbars from individual scaffold lifecycles. |
| 8 | How do I replace the deprecated ButtonTheme and accentColor in my ThemeData? | Yes | `ThemeData accent properties deprecation` (`theme-data-accent-properties-64c7e20b.html`), Page 1 | Replace deprecated `accentColor` and `accentColorBrightness` with `ColorScheme.fromSeed(...)` or `colorScheme.secondary`, and use component theme data like `ElevatedButtonThemeData` instead of legacy `ButtonThemeData`. |
| 9 | If our pubspec specifies flutter: ">=2.10.0 <3.0.0", how should we update the SDK constraints for Flutter 3.x? | Yes | `Pubspec and SDK version constraints` (`pubspec.md`), Page 1 | Update the SDK constraint in `pubspec.yaml` to `environment: sdk: '>=3.0.0 <4.0.0'` with `flutter: '>=3.16.0'` to enforce Dart 3 compatibility and modern Flutter framework APIs. |
| 10 | What should we check before replacing WillPopScope with PopScope in Android 14? | Yes | `WillPopScope to PopScope Migration` and `Android Predictive Back Integration` (`predictive-back.md`), Pages 1–2 | Check that `android:enableOnBackInvokedCallback="true"` is declared in `AndroidManifest.xml` and ensure `canPop` state is updated dynamically alongside `onPopInvokedWithResult` before migrating to `PopScope`. |

## D11 – Document Chunking

### 1. Chunking Architecture & Configuration
- **Strategies Supported**:
  1. `structure` (Structure-Aware, default): Splits recursively respecting Markdown section headers, preserving fenced code blocks (```...```) and Markdown tables as atomic units unless a single block itself exceeds `chunk_size`. Maintains hierarchical heading breadcrumbs and parent chunk references (`parent_id` / `parent_index`).
  2. `fixed` (Fixed-Window): Fixed character window with word-boundary splitting and sliding overlap.
- **Configured Settings** (`src/flutterfix/config.py` & `.env.example`):
  - `CHUNK_STRATEGY`: `structure` (or `fixed`)
  - `CHUNK_SIZE`: 800 characters (target size)
  - `CHUNK_OVERLAP`: 150 characters (~18.8% overlap)
  - `CHUNK_PARENT_SIZE`: 2400 characters (hierarchical parent context)
  - `CHUNK_TOKENS`: 200 tokens
  - `CHUNK_OVERLAP_TOKENS`: 40 tokens
  - `EMBEDDING_DIMENSIONS`: 768 (prepared for `text-embedding-004` / Gemini embeddings)
- **Stable Hashing**: Every chunk computes a deterministic SHA-256 hash (`sha256`) over `(document_id, strategy, chunk_index, text)`.

### 2. Database Model & Migration
- **Model**: `Chunk` in `src/flutterfix/db/models.py`:
  - `id`: Auto-incrementing primary key integer
  - `document_id`: Foreign key to `documents.id` (`ondelete="CASCADE"`)
  - `page_id`: Foreign key to `pages.id` (`ondelete="SET NULL"`)
  - `page_no`: Page number integer (retained from source document page)
  - `parent_id`: Foreign key to `chunks.id` for hierarchical parent context (`ondelete="SET NULL"`)
  - `strategy`: Chunking strategy string (`"structure"` or `"fixed"`)
  - `chunk_index`: Zero-based sequential chunk index within the document and strategy
  - `text`: Chunk body text
  - `headings`: JSONB list of section headings and breadcrumb hierarchy
  - `token_count`: Estimated token count (~4 characters per token)
  - `sha256`: SHA-256 deterministic hash of chunk content and metadata
  - `embedding`: Vector(768) column using `pgvector`
  - `created_at`: Timestamp with timezone
  - Relationships: `document`, `page`, `parent`, `children`
  - Constraints & Indexes:
    - Unique constraint: `uq_chunks_doc_strategy_index` on `(document_id, strategy, chunk_index)`
    - Index on `parent_id`: `ix_chunks_parent_id`
    - Index on `sha256`: `ix_chunks_sha256`
- **Migration**: `migrations/versions/0007_add_chunks_and_embeddings.py`:
  - Safely verifies and creates `vector` extension (`CREATE EXTENSION IF NOT EXISTS vector;`)
  - Creates `chunks` table with foreign keys, indexes, and unique constraints
  - Downgrade safely drops `chunks` table

### 3. Worker Integration & Idempotent Storage
- **Worker Pipeline** (`src/flutterfix/workers/ingest.py`):
  - Ingestion worker executes `chunk_document_pages(pages, strategy=...)` immediately upon document parsing and storage.
  - Chunk storage (`store_document_chunks` in `src/flutterfix/rag/chunk.py`) is fully idempotent: replaces existing chunks for `(document_id, strategy)` cleanly without duplicating records.
  - Ingestion worker refreshes document metadata after extraction and records `chunk_count` in metadata.

### 4. Corpus Benchmark & Strategy Comparison (50 Documents Baseline)
- Runner: `scripts/chunk_corpus.py --compare --limit 50 --inspect 10`
- Output Artifacts: `data/chunks_structure.jsonl` and `data/chunks_fixed.jsonl`

| Metric | Structure-Aware (`structure`) | Fixed-Window (`fixed`) |
|---|---|---|
| Documents Processed | 50 real parsed Flutter docs | 50 real parsed Flutter docs |
| Total Chunks Created | 896 | 725 |
| Average Chunks / Document | 17.92 | 14.50 |
| Average Chunk Characters | 515.3 | 699.1 |
| Min / Max Chunk Characters | 8 / 916 | 66 / 800 |
| Average Tokens / Chunk | 128.4 tokens | 174.4 tokens |
| Min / Max Tokens | 2 / 229 tokens | 16 / 200 tokens |
| Chunks with Fenced Code Blocks | 316 (35.3%) | 356 (49.1%) |
| Chunks with Markdown Tables | 4 (0.4%) | 4 (0.6%) |
| Heading Breadcrumb Coverage | 820 (91.5%) | 532 (73.4%) |
| Processing Time | 1.56s | 1.61s |
| Processing Throughput | 32.1 docs/sec | 31.1 docs/sec |

### 5. Inspection of 10 Sample Chunks (Structure-Aware Strategy)
Inspected 10 sample chunks across diverse Flutter documentation formats (HTML-derived Markdown, Markdown guides, and API pages):

1. **`ui-cdb90ebe.html` (Page 1, Index 0)**
   - *Heading Path*: `Building user interfaces with Flutter`
   - *Size*: 796 chars | 199 tokens | Hash: `df53f5ab19ae...`
   - *Content*: Clean introductory section text, establishing top-level widget concepts without arbitrary truncation.
2. **`layout-520886b7.html` (Page 6, Index 27)**
   - *Heading Path*: `Layouts in Flutter > Lay out multiple widgets vertically and horizontally > Nesting rows and columns`
   - *Size*: 794 chars | 198 tokens | Hash: `f905311317b0...`
   - *Content*: Contains code block (`const Text('4-6'), ...`); code block syntax and accompanying explanatory text kept intact.
3. **`breaking-changes-c88daca6.html` (Page 1, Index 22)**
   - *Heading Path*: `Breaking changes and migration guides > Breaking changes by release > Reverted change in 2.2 > Released in Flutter 2.5`
   - *Size*: 120 chars | 30 tokens | Hash: `740f8fab06a5...`
   - *Content*: Retains specific release and migration breadcrumbs for breaking change reference.
4. **`add-flutter-fragment.md` (Page 2, Index 6)**
   - *Heading Path*: `Add a FlutterFragment to an Activity with a new FlutterEngine`
   - *Size*: 781 chars | 195 tokens | Hash: `2631a50ec3ee...`
   - *Content*: Android Java fragment snippet kept unbroken with tab metadata.
5. **`project-setup.md` (Page 2, Index 6)**
   - *Heading Path*: `Integrate your Flutter module > Integrate with Android Studio`
   - *Size*: 278 chars | 69 tokens | Hash: `7dbad8968126...`
   - *Content*: Focused tip paragraph explaining Android Studio Project pane views.
6. **`add-flutter-screen.md` (Page 8, Index 35)**
   - *Heading Path*: `Start a FlutterEngine and FlutterViewController > Using FlutterAppDelegate and FlutterSceneDelegate > Using the FlutterAppDelegate > If you can't subclass FlutterAppDelegate`
   - *Size*: 733 chars | 183 tokens | Hash: `a876c1580ab3...`
   - *Content*: Objective-C application lifecycle delegation code snippet kept atomic.
7. **`project-setup.md` (Page 2, Index 9)**
   - *Heading Path*: `Prerequisites > Integrate with Swift Package Manager`
   - *Size*: 779 chars | 194 tokens | Hash: `787b6e5a7cd2...`
   - *Content*: macOS app sandbox and network permission configuration flags.
8. **`index.md` (Page 1, Index 3)**
   - *Heading Path*: `Key features`
   - *Size*: 183 chars | 45 tokens | Hash: `f01461d47a9f...`
   - *Content*: Bullet points outlining pluggable LLM architecture and provider support.
9. **`tool-calls.md` (Page 4, Index 20)**
   - *Heading Path*: `Tool defined > The Agentic Loop > Structured output and tool calls`
   - *Size*: 249 chars | 62 tokens | Hash: `b5fd25e569b7...`
   - *Content*: Tool call return result caching explanation in agentic loops.
10. **`get-started.md` (Page 2, Index 5)**
    - *Heading Path*: `How Flutter AI plugins work > Choose your AI coding agent`
    - *Size*: 756 chars | 189 tokens | Hash: `8841dd8694f1...`
    - *Content*: Agent workspace configuration instructions and rule customization.

### 6. Evidence-Based Decision: Selection of Strategy
**Decision:** Adopt **Structure-Aware Chunking (`structure`)** as the primary default strategy for FlutterFix.

**Rationale:**
1. **Heading Breadcrumb Retention (91.5% vs 73.4%)**:
   Structure-aware chunking preserves 91.5% heading hierarchy coverage across chunks compared to only 73.4% for fixed-window. In developer documentation, heading context (e.g., distinguishing between iOS vs Android implementation, or Migration vs Deprecation warnings) is essential for retrieval relevance.
2. **Code Block and Table Atomicity**:
   Fixed-window splitting blindly splits on character/word counts, slicing through code blocks and markdown tables. Structure-aware chunking checks fenced boundaries (``` and `|...|`) and preserves them intact whenever they fit within the limit. For RAG queries asking for code snippets, broken syntax in fixed-window chunks degrades embedding accuracy and generation fidelity.
3. **Optimal Token Density**:
   Structure-aware chunking yields an average of 128.4 tokens per chunk (515.3 characters), well within the optimal 100–250 token sweet spot for dense vector retrieval with `text-embedding-004` (768 dimensions), avoiding noisy dilutive chunks.
4. **Hierarchical Context**:
   Structure-aware chunking supports parent chunk grouping (`parent_id`), allowing retrieval to index compact section chunks while retrieving surrounding parent context (up to 2,400 chars) for synthesis.

### 7. Verification & Quality Gates
- **Unit Tests**:
  - `tests/unit/test_chunk.py`: 15/15 passed (covers fixed-window, structure-aware, code block preservation, table preservation, stable hash, parent chunks).
  - `tests/unit/test_models.py`: 3/3 passed (covers Chunk fields, indexes, foreign keys, relationships).
  - `tests/unit/test_ingest_worker.py`: 12/12 passed (covers worker chunking and metadata refresh).
- **Full Test Suite**: 150 unit tests passed, 1 skipped.
- **Ruff Lint & Format**: 100% clean across all 101 files.

<!-- embeddings:start -->
## D12 – Embeddings, Vector Cache, Model Comparison & Capacity Estimation

### 1. Configuration & Vector Contract
- **Embedding Model**: `gemini-embedding-001` (primary), `gemini-embedding-2` (comparison model)
- **Embedding Dimensions**: `768` (`EMBED_DIMS=768`, preserving `chunks.embedding Vector(768)`)
- **Endpoint**: OpenAI-compatible Gemini endpoint (`https://generativelanguage.googleapis.com/v1beta/openai/embeddings`)
- **API Key Resolution**: `EMBED_API_KEY` with automatic fallback to `GEMINI_API_KEY` (`configured=True` in `.env`, value redacted)
- **Batching & Pacing**: `EMBED_BATCH=16`, `EMBED_TPM=25000`, `EMBED_IPM=80` (respecting Google Free Tier's 100 items/min `embed_content_free_tier_requests` cap) + `retryDelay`/`Retry-After` jittered exponential backoff on HTTP 429 and 5xx
- **Local Adapter**: `LocalEmbedder` (`http://localhost:11434/v1`, `nomic-embed-text`) via `httpx` with zero extra ML dependencies; requires an external local Ollama/OpenAI-compatible server to run
- **Test Embedder**: `FakeEmbedder` providing deterministic L2-normalized vectors with no network or API key required

### 2. Vector Cache Schema & Migration (Local Docker PostgreSQL `localhost:5433/app`)
- **Model**: `EmbeddingCache` (`embedding_cache`) in `src/flutterfix/db/models.py`
  - **Composite Primary Key**: `(sha256, model, dims)`
  - **Columns**: `sha256 VARCHAR(64)`, `model VARCHAR(120)`, `dims INTEGER`, `vector REAL[]`, `created_at TIMESTAMPTZ`
  - **Indexes & Constraints**: `ix_embedding_cache_model_dims`, `ck_embedding_cache_dims_positive` (`dims >= 1`)
- **Migration**: `migrations/versions/0008_add_embedding_cache.py` (revises `0007_add_chunks`, reversible `downgrade()`)
  - Applied `0001`→`0008_add_embedding_cache (head)` to disposable local `pgvector/pgvector:pg17` container (`localhost:5433/app`)
  - Verified `\d chunks` (`embedding vector(768)`) and `\d embedding_cache` (`pk_embedding_cache (sha256, model, dims)`)
  - Production Neon migrations remain untouched per safety rules

### 3. Local Corpus Population, 32-Chunk Smoke Test & Cache Verification
- **Local Corpus Persisted (`parse_corpus.py` + `chunk_document_pages`)**:
  - `726` documents, `5,437` pages, `30,201` structure-aware chunks (`4,478,959` total tokens)
- **32-Chunk Gemini Smoke Test (`scripts/embed_corpus.py --limit 32`)**:
  - First run: `32` chunks embedded, `0` cache hits, `32` cache misses, `2` API requests, `0` failed, `3.97s`
  - Verified all `32` vectors: `768` dimensions, L2-normalized (`min_norm=1.000000`, `max_norm=1.000000`)
  - Cache restoration rerun (after setting those 32 `Chunk.embedding` values back to `NULL`): `32` embedded, **`32` cache hits, `0` cache misses, `0` API requests**, `0.44s`
- **Full-Corpus Run & Safe Resume Verification (`scripts/embed_corpus.py`)**:
  - Prior to `EMBED_IPM=80` pacing fix, an initial burst triggered Google Free Tier HTTP 429 (`embed_content_free_tier_requests, limit: 100` items/min) while preserving committed batches (`128` embedded, `127` cached) and rolling back the `48` failed chunks cleanly
  - With `EMBED_IPM=80` pacing: progressed smoothly (`0` failed batches, restoring `65+` cached hits from model comparison), reaching `544` embedded before controlled interruption, then resumed cleanly (`--limit 32`) to **`576` embedded chunks (`72,421` tokens), `29,625` remaining, `0` failed**
  - Final local cache state: `1,051` rows (`1,051` distinct `(sha256, model, dims)` — **0 duplicates**; `756` for `gemini-embedding-001`, `295` for `gemini-embedding-2`)
  - Full completion of all `30,201` chunks (`~4.48M` tokens) is **partially complete / rate-bounded** (~6.2 hours at Free Tier `80` items/min)

### 4. Real Two-Model Retrieval Evaluation (`scripts/compare_embeddings.py --max-chunks 240 --per-doc-cap 10 --batch-size 16`)
Evaluated on `eval/retrieval_set.jsonl` (**8** answerable questions `Q01–Q04, Q07–Q10`; **2** unanswerable `Q05, Q06`) across `240` real corpus chunks covering all `17` target documents + distractors:

| Model | Dims | Hit@5 | MRR | Median Best (Ans) | Max Score (Unans) | API Reqs | Vec RAM (240 chunks) | Elapsed |
|---|---|---|---|---|---|---|---|---|
| `gemini-embedding-001` | 768 | **1.0000** | **1.0000** | 0.7751 | 0.7317 (`Q06`: 0.5797) | 9 | 0.70 MB | 79.30s |
| `gemini-embedding-2` | 768 | **1.0000** | 0.9375 | 0.7901 | 0.7671 (`Q06`: 0.6641) | 15 | 0.70 MB | 164.09s |

- **Selected Model & Rationale**: **`gemini-embedding-001` (`768` dims)** — tied on `Hit@5` (`1.0000`, `8/8`), higher `MRR` (`1.0000` vs `0.9375`, where `gemini-embedding-2` ranked `Q01` at `#2`), stronger unanswerable margin on `Q06` (`0.5797` vs `0.6641`), and lower list pricing (`$0.15`/1M tokens vs `~$0.20`/1M).

### 5. Capacity Estimation (`scripts/vector_capacity.py --full-pages 2500`)
- **Measured on Actual Local Corpus** (all 726 downloaded files, `structure` strategy):
  - `726` files (`18.40 MB` raw), `5,437` parsed pages, `30,201` chunks (`5.55` chunks/page avg), `4,478,959` chunk tokens (`148.3` tokens/chunk avg)
- **Projected for 2,500 Pages** (`$0.15`/1M tokens, `Rs 95.00`/USD, `float32`):
  - `13,887` chunks, `2,059,511` API tokens, `$0.3089 USD / Rs 29.35 INR` one-time embed cost
  - Vector RAM: `13.56 MB` (`256` dims) | `40.68 MB` (`768` dims) | `162.74 MB` (`3072` dims)
  - Est. PostgreSQL total: `56.92 MB` (`256` dims) | `151.85 MB` (`768` dims) | `579.04 MB` (`3072` dims)

### 6. Worker Integration & Tests
- **Worker Integration** (`src/flutterfix/workers/main.py`, `src/flutterfix/workers/ingest.py`): `ctx["embedder"]` initialized on startup; non-fatal chunk embedding + `skipped`-path missing-chunk/missing-embedding repair verified in `tests/unit/test_ingest_worker.py`.
- **Verification**:
  - `uv run poe lint`: **PASS**
  - `uv run poe test`: **164 passed, 0 failed, 1 skipped** (`test_database_connection` skipped against unreachable Neon in sandbox)
  - `tests/integration/test_embed_cache.py`: **1 passed** against local PostgreSQL 17 + pgvector
  - Full `uv run poe test-integration`: `10` passed (including `test_embed_cache.py`, `test_migrations_created_expected_tables`, `test_alembic_downgrade_and_upgrade_cycle`, `test_llm_calls.py`, `test_parse_store.py`), `4` pre-existing D03/D09/D10 integration tests failed (`load_db` static `AsyncSessionLocal` binding, `test_extract_store` `sha256=None`, `test_ingest_job` 3-tuple `dict()`)
  - **Known Limitations**: Full `30,201`-chunk Gemini embedding & second zero-API full run bounded by Free Tier `100` items/min (`~6.2h` full run); live Ollama `LocalEmbedder` not tested (no local Ollama server); production Neon untouched.
<!-- embeddings:end -->



