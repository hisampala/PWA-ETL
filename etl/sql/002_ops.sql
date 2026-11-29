-- 002: ชั้นควบคุม ETL
CREATE TABLE IF NOT EXISTS ops.etl_run (
    run_id        BIGSERIAL PRIMARY KEY,
    job_name      TEXT        NOT NULL,
    status        TEXT        NOT NULL DEFAULT 'RUNNING',  -- RUNNING | SUCCESS | FAILED | SKIPPED
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    duration_ms   INTEGER,
    rows_read     BIGINT      NOT NULL DEFAULT 0,
    rows_written  BIGINT      NOT NULL DEFAULT 0,
    rows_rejected BIGINT      NOT NULL DEFAULT 0,
    watermark_from TIMESTAMPTZ,
    watermark_to   TIMESTAMPTZ,
    error_message TEXT,
    metrics       JSONB       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS etl_run_job_started_idx ON ops.etl_run (job_name, started_at DESC);

-- watermark แยกตาม job เพื่อประมวลผลแบบ incremental ไม่ต้องอ่าน raw ใหม่ทั้งหมด
CREATE TABLE IF NOT EXISTS ops.watermark (
    job_name      TEXT        PRIMARY KEY,
    last_value    TIMESTAMPTZ NOT NULL,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.dq_result (
    dq_id         BIGSERIAL PRIMARY KEY,
    run_id        BIGINT      REFERENCES ops.etl_run(run_id) ON DELETE CASCADE,
    checked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    layer         TEXT        NOT NULL,
    table_name    TEXT        NOT NULL,
    check_name    TEXT        NOT NULL,
    dimension     TEXT        NOT NULL,  -- completeness | validity | uniqueness | timeliness | consistency
    severity      TEXT        NOT NULL,  -- info | warning | critical
    passed        BOOLEAN     NOT NULL,
    rows_total    BIGINT      NOT NULL DEFAULT 0,
    rows_failed   BIGINT      NOT NULL DEFAULT 0,
    fail_ratio    DOUBLE PRECISION GENERATED ALWAYS AS
                  (CASE WHEN rows_total = 0 THEN 0 ELSE rows_failed::double precision / rows_total END) STORED,
    threshold     DOUBLE PRECISION,
    details       JSONB       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS dq_result_checked_idx ON ops.dq_result (checked_at DESC);
CREATE INDEX IF NOT EXISTS dq_result_check_idx   ON ops.dq_result (check_name, checked_at DESC);

-- แถวที่ยกจาก raw ขึ้นชั้นถัดไปไม่ได้ เก็บไว้เพื่อ replay และสืบย้อนสาเหตุ
CREATE TABLE IF NOT EXISTS ops.dead_letter (
    dl_id         BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_layer  TEXT        NOT NULL,
    source_id     BIGINT,
    topic         TEXT,
    reason        TEXT        NOT NULL,
    payload       JSONB
);
CREATE INDEX IF NOT EXISTS dead_letter_created_idx ON ops.dead_letter (created_at DESC);
