# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Water-utility (ประปา) ETL/ELT stack. Simulated field signals → MQTT → Node-RED → TimescaleDB,
where a Python ETL service lifts them `raw` → `stg` → `dw` (star schema) → `mart`, with Grafana
on top. Domain KPIs: IWA water balance, NRW %, ILI, MNF, service pressure, water quality
compliance, pump health / maintenance ranking.

Everything runs under Docker Compose. There is no host-level Python/Node install step.

**Code comments, docstrings and all docs are written in Thai.** Keep new code in the same
language and tone as the file you are editing.

## Commands

`make` with no target lists everything. Most used:

```bash
make up                 # build + start all services
make logs-etl           # follow Python ETL log
make status             # pipeline health + job status + row counts per layer + stuck cursors
make psql               # psql into TimescaleDB
```

ETL work:

```bash
make migrate                            # run SQL migrations only (idempotent)
make jobs                               # list job names
make etl-job j=build_core_marts         # run one job
make etl-once                           # run every job once, in pipeline order
make parity                             # correctness gate for the stg transforms (see below)
make parity args=synthetic              # synthetic cases only, does not touch the DB
make reset-watermarks                   # reprocess all remaining raw from scratch
make rebuild-marts                      # recompute marts now instead of waiting 5 min
make restart s=etl                      # pick up edited Python (source is bind-mounted)
```

Schema / data inspection: `make schema`, `make tables`, `make chunks`, `make db` (pgweb),
`make dq`, `make nrw`, `make leaks`, `make marts`, `make quality`.

Orchestrator swap: `make prefect` / `make prefect-down`. Dashboards: `make dashboards`.
`make nuke` deletes the TimescaleDB data directory (asks for confirmation).

ETL source is mounted read-only into the container (`./etl/etl:/app/etl`), so editing Python
needs only `make restart s=etl` — not `make build`. The simulator is **not** mounted; changing
`simulator/` needs `make build` (or `make up`, which rebuilds).

### There is no unit test suite

`make parity` is the correctness gate. `etl/etl/transform/quality.py` (`clean()`, row-at-a-time) is the
**reference implementation** of every row-level rule; `etl/etl/transform/transforms.py` is the pandas
whole-batch version that actually runs. `etl/etl/transform/parity.py` compares the two on real rows and
synthetic cases, column by column, including the *order* of `dq_flags`. Any change to row-level
rules must land in both files and pass `make parity` (exit code 1 on the first difference).

## Architecture

### Layer ownership — do not blur these lines

| Component | Owns | Must not |
|---|---|---|
| `simulator/` (Node.js) | realistic field signals, including bad data | compute any KPI |
| `node-red-data/flows.json` | MQTT → `INSERT` into `raw` verbatim; master-data form → `raw.manual_master` | transform, validate, join, or write `dw.dim_*` |
| `etl/` (Python) | all transforms: DQ, SCD2, facts, water balance, marts, risk ranking | ingest data |
| `grafana/` | render from schema `mart` | hold business logic in panels |

Thresholds belong in Python/SQL, never in a Node-RED function node — otherwise they can't be
reviewed in Git, tested, or replayed. Because `raw` keeps the whole payload, any logic change can
be replayed with `make reset-watermarks`.

### Transform language per layer (deliberate)

- `raw → stg` — **pandas**: per-row JSON interpretation, bounded by `batch_size` (~5k rows).
  One `INSERT ... SELECT FROM unnest(...)` per batch via `etl/etl/core/bulkload.py`; never row-by-row
  INSERT (that was a measured 1,792 s / 723k calls regression).
- `stg → dw` — **set-based SQL** (`jobs/dw/facts/`): dimension lookups, window functions and
  multi-million-row upserts run next to the data. Python only owns the time window and run log.
- `dw → mart` — SQL in `jobs/mart/core_marts/` for grouping work; **Python** in `jobs/mart/insights/` for
  the two marts needing regression + weighted ranking (`leakage_candidates`,
  `maintenance_priority`).

### Schemas

`raw` (append-only JSONB hypertables) → `stg` (typed + `dq_flags`/`dq_score`/`is_valid`/`raw_id`,
dedup on `(msg_id, event_ts)`) → `dw` (star schema; `dim_device` is SCD2, the other dimensions
SCD1; 12 continuous aggregates) → `mart` (tables + `v_*` realtime views) → `ops` (`watermark`,
`etl_run`, `dq_result`, `dead_letter`).

Minute/5-minute caggs have real-time aggregation on; hourly caggs have it **off on purpose** —
real-time on an hourly bucket rescans hundreds of thousands of raw rows per query.

### Job model

`etl/etl/jobs/__init__.py` holds `JOBS`, the single registry; its dict order is the real data-flow
order and what `make etl-once` follows. Adding or re-timing a job means touching **three** places
that must stay consistent:

1. `jobs/__init__.py` — `JOBS`
2. `orchestration/scheduler.py` — `schedule_all()` plan (APScheduler, the default)
3. `orchestration/flows.py` — `JOB_INTERVALS` (Prefect, `ORCHESTRATOR=prefect`)

Both orchestrators call the same callables with the same periods and write the same
`ops.etl_run` / `ops.watermark` rows. Prefect is a scheduler and a UI, **not** ETL state — if it
disappears, APScheduler resumes from the same watermarks.

Every job is idempotent and watermark-driven (`etl/etl/core/runlog.py`): `job_run()` context manager
opens/closes the `ops.etl_run` row, `read_window()` rewinds by a late-arrival grace, and
`set_watermark()` only ever moves forward (`GREATEST`).

**Batches are bounded by a timestamp ceiling, never by `LIMIT` on row count.** `batch_bound()`
exists because `LIMIT` can cut through a group of rows sharing one timestamp, which freezes the
cursor while every run still reports SUCCESS (observed: 12.6 h stall on
`load_fact_pump_telemetry`). If the ceiling would not clear the current watermark, it advances to
the next distinct timestamp and takes every row at it, even if that exceeds `batch_size`.

`make status` has a `flag = 'ค้าง'` column specifically to catch that failure mode.

### Pipeline step contract (`etl/etl/transform/pipeline.py`)

A step takes a DataFrame and returns a DataFrame and **must not drop rows**. Rejection means
writing a reason into the `_reject` column; `Pipeline.run` splits rejected rows out once at the
end. A step that changes the row count raises. This keeps row counts verifiable and dead-letter
reasons complete.

### Migrations (`etl/sql/`, `etl/etl/core/migrate.py`)

All `*.sql` files run in filename order on every service start — there is no migration state
table, so **every statement must be rerunnable** (`IF NOT EXISTS` / `ON CONFLICT`). New schema
work goes in a new numbered file; don't edit history in place unless the edit is still idempotent.
Statements are split on `;` while respecting `$$ ... $$` blocks, run on an autocommit connection
(TimescaleDB cagg/policy DDL can't be transactional), and errors matching `migrate._IGNORABLE` are
skipped. `_bootstrap_caggs()` backfills a cagg only when it has no rows (`LIMIT 1`, never
`count(*)` — that scans the whole underlying fact).

Skip migrations while iterating on a single job: `--no-migrate` or `RUN_MIGRATIONS=false`.

### Generated vs hand-edited

- `grafana/dashboards/*.json` is **generated** — edit `grafana/build_dashboards.py`, then
  `make dashboards`. Never hand-edit the JSON.
- `node-red-data/flows.json` is the **source of truth**, hand-edited in the Node-RED editor. No
  generator writes it.

### Master data from the form

The Node-RED form writes to `raw.manual_master` (append-only log); `load_dimensions` validates and
applies it to `dw.dim_*` and writes the outcome to `ops.manual_master_result`. Never let a UI
write `dw.dim_*` directly — the log is the audit trail, the rules live in one place, and the log
can be replayed when rules change. `UPSERT` must be re-applied **every cycle**, because the
`asset/master` feed resends every minute and would otherwise overwrite manual values within a
minute. `mart.v_manual_master_override` lists what is currently pinned.

## Conventions

- Configuration is env-only, centralized in `etl/etl/core/config.py` (`Settings`, plus `*_RANGES`
  validity bounds and `QUALITY_LIMITS`). Add a knob there with an env default; don't hardcode
  thresholds in job code. `.env.example` documents every variable.
- A missing sensor value means **"unknown", not "failing"** — NULLs are excluded from compliance
  denominators rather than counted as violations. Likewise `MNF`/`ILI` stay `NULL` rather than `0`
  when there isn't enough coverage.
- Rows lacking an asset code, `ts` or `msg_id` go to `ops.dead_letter` for replay, never silently
  dropped.
- Comments in this repo carry measurements and dates (e.g. "วัดเมื่อ 2026-11-29") explaining why a
  setting is what it is. Preserve them; add the same kind of note when you change a tuning value.
- pgweb is read-only by design — manual table edits make marts silently disagree with facts.
- `timescaledb_data/` is the live Postgres data directory; `data/`, `log/` and
  `node-red-data/.config.*` are runtime state. Don't read or edit them as source.
- `legacy/` is the first-generation generator, kept for reference only. The former
  manufacturing-domain model (OEE, good/scrap units) was wrong for a water utility and is dropped
  by `etl/sql/000_drop_legacy_manufacturing.sql`.

## Code layout

`etl/etl/` is `core/` (config, db, runlog, migrate) · `transform/` (row-level quality rules, parity) ·
`orchestration/` (scheduler, Prefect flows) · `jobs/` (one folder per layer, one file per job:
`stage/`, `dw/dimensions/`, `dw/facts/`, `mart/core_marts/`, `mart/insights/`, `quality/`).
`core/` must not import from `jobs/`. Full guide: `etl/README.md`.

## Docs map

`docs/README.md` (executive summary) · `docs/references/` (where each number comes from, and
which have a standard behind them) · `docs/architecture/` · `docs/datalake/` ·
`docs/datawarehouse/` (star schema, every mart, formulas, querying) · `docs/planning/` incl.
`adr/0001`–`0005` (raw landing zone, Python owns transform, master data via log, batch ingest,
what must not be configurable). Read the relevant ADR before changing a boundary above.
