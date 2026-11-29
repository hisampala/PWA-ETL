-- 004: ชั้นเตรียมข้อมูล แปลงชนิด ล้าง ตัดซ้ำ และติด flag คุณภาพ

-- เครื่องสูบน้ำในสถานีสูบจ่าย
CREATE TABLE IF NOT EXISTS stg.pump_telemetry (
    msg_id          UUID         NOT NULL,
    event_ts        TIMESTAMPTZ  NOT NULL,
    ingest_ts       TIMESTAMPTZ  NOT NULL,
    device_code     TEXT         NOT NULL,
    station_code    TEXT,
    dma_code        TEXT,
    area_code       TEXT,
    status          TEXT,
    alarm_code      TEXT,
    suction_bar     DOUBLE PRECISION,
    discharge_bar   DOUBLE PRECISION,
    flow_m3h        DOUBLE PRECISION,
    motor_temp_c    DOUBLE PRECISION,
    current_amp     DOUBLE PRECISION,
    voltage_v       DOUBLE PRECISION,
    power_kw        DOUBLE PRECISION,
    vibration_mms   DOUBLE PRECISION,
    rpm             DOUBLE PRECISION,
    runtime_hours   DOUBLE PRECISION,
    -- การสืบย้อนต้นทางและคุณภาพข้อมูล
    raw_id          BIGINT,
    lag_seconds     DOUBLE PRECISION,
    is_late         BOOLEAN      NOT NULL DEFAULT FALSE,
    dq_flags        TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    is_valid        BOOLEAN      NOT NULL DEFAULT TRUE,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (msg_id, event_ts)
);
SELECT create_hypertable('stg.pump_telemetry', 'event_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS stg_pump_device_idx  ON stg.pump_telemetry (device_code, event_ts DESC);
CREATE INDEX IF NOT EXISTS stg_pump_loaded_idx  ON stg.pump_telemetry (loaded_at DESC);
CREATE INDEX IF NOT EXISTS stg_pump_invalid_idx ON stg.pump_telemetry (event_ts DESC) WHERE NOT is_valid;

-- มาตรวัดน้ำหลักที่ทางเข้า DMA + แรงดันในโซนจ่ายน้ำ
CREATE TABLE IF NOT EXISTS stg.dma_flow (
    msg_id          UUID         NOT NULL,
    event_ts        TIMESTAMPTZ  NOT NULL,
    ingest_ts       TIMESTAMPTZ  NOT NULL,
    dma_code        TEXT         NOT NULL,
    area_code       TEXT,
    inlet_flow_m3h  DOUBLE PRECISION,
    inlet_total_m3  DOUBLE PRECISION,
    zone_pressure_bar DOUBLE PRECISION,
    min_pressure_bar  DOUBLE PRECISION,
    valve_position_pct DOUBLE PRECISION,
    raw_id          BIGINT,
    lag_seconds     DOUBLE PRECISION,
    is_late         BOOLEAN      NOT NULL DEFAULT FALSE,
    dq_flags        TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    is_valid        BOOLEAN      NOT NULL DEFAULT TRUE,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (msg_id, event_ts)
);
SELECT create_hypertable('stg.dma_flow', 'event_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS stg_dma_flow_dma_idx    ON stg.dma_flow (dma_code, event_ts DESC);
CREATE INDEX IF NOT EXISTS stg_dma_flow_loaded_idx ON stg.dma_flow (loaded_at DESC);

-- ถังเก็บน้ำใส
CREATE TABLE IF NOT EXISTS stg.reservoir (
    msg_id          UUID         NOT NULL,
    event_ts        TIMESTAMPTZ  NOT NULL,
    ingest_ts       TIMESTAMPTZ  NOT NULL,
    reservoir_code  TEXT         NOT NULL,
    dma_code        TEXT,
    level_m         DOUBLE PRECISION,
    volume_m3       DOUBLE PRECISION,
    pct_full        DOUBLE PRECISION,
    inflow_m3h      DOUBLE PRECISION,
    outflow_m3h     DOUBLE PRECISION,
    raw_id          BIGINT,
    lag_seconds     DOUBLE PRECISION,
    is_late         BOOLEAN      NOT NULL DEFAULT FALSE,
    dq_flags        TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    is_valid        BOOLEAN      NOT NULL DEFAULT TRUE,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (msg_id, event_ts)
);
SELECT create_hypertable('stg.reservoir', 'event_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS stg_reservoir_loaded_idx ON stg.reservoir (loaded_at DESC);

-- คุณภาพน้ำตามจุดเก็บตัวอย่าง
CREATE TABLE IF NOT EXISTS stg.water_quality (
    msg_id          UUID         NOT NULL,
    event_ts        TIMESTAMPTZ  NOT NULL,
    ingest_ts       TIMESTAMPTZ  NOT NULL,
    point_code      TEXT         NOT NULL,
    dma_code        TEXT,
    area_code       TEXT,
    chlorine_mg_l   DOUBLE PRECISION,
    turbidity_ntu   DOUBLE PRECISION,
    ph              DOUBLE PRECISION,
    conductivity_us_cm DOUBLE PRECISION,
    water_temp_c    DOUBLE PRECISION,
    raw_id          BIGINT,
    lag_seconds     DOUBLE PRECISION,
    is_late         BOOLEAN      NOT NULL DEFAULT FALSE,
    dq_flags        TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    is_valid        BOOLEAN      NOT NULL DEFAULT TRUE,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (msg_id, event_ts)
);
SELECT create_hypertable('stg.water_quality', 'event_ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS stg_wq_point_idx  ON stg.water_quality (point_code, event_ts DESC);
CREATE INDEX IF NOT EXISTS stg_wq_loaded_idx ON stg.water_quality (loaded_at DESC);

-- มาตรน้ำครัวเรือน อ่านอัตโนมัติรายชั่วโมง
CREATE TABLE IF NOT EXISTS stg.ami_reading (
    msg_id          UUID         NOT NULL,
    event_ts        TIMESTAMPTZ  NOT NULL,
    ingest_ts       TIMESTAMPTZ  NOT NULL,
    meter_code      TEXT         NOT NULL,
    dma_code        TEXT,
    customer_type   TEXT,
    index_m3        DOUBLE PRECISION,   -- ตัวเลขหน้ามาตรแบบสะสม
    consumption_m3  DOUBLE PRECISION,   -- ปริมาณใช้ในชั่วโมงนั้น
    flow_lph        DOUBLE PRECISION,
    battery_pct     DOUBLE PRECISION,
    meter_flags     TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    raw_id          BIGINT,
    lag_seconds     DOUBLE PRECISION,
    is_late         BOOLEAN      NOT NULL DEFAULT FALSE,
    dq_flags        TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    is_valid        BOOLEAN      NOT NULL DEFAULT TRUE,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (msg_id, event_ts)
);
SELECT create_hypertable('stg.ami_reading', 'event_ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS stg_ami_meter_idx  ON stg.ami_reading (meter_code, event_ts DESC);
CREATE INDEX IF NOT EXISTS stg_ami_loaded_idx ON stg.ami_reading (loaded_at DESC);

-- ปริมาณน้ำที่ออกใบแจ้งหนี้ได้ รวมทั้ง DMA (มาจากระบบ billing ไม่ใช่จากมาตรทีละตัว)
CREATE TABLE IF NOT EXISTS stg.dma_billing (
    billing_id      UUID         PRIMARY KEY,
    event_ts        TIMESTAMPTZ  NOT NULL,
    dma_code        TEXT         NOT NULL,
    billed_m3       DOUBLE PRECISION NOT NULL DEFAULT 0,
    unbilled_authorized_m3 DOUBLE PRECISION NOT NULL DEFAULT 0,
    active_connections INTEGER,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS stg_dma_billing_ts_idx ON stg.dma_billing (event_ts DESC);

CREATE TABLE IF NOT EXISTS stg.device_event (
    event_id        UUID         PRIMARY KEY,
    event_ts        TIMESTAMPTZ  NOT NULL,
    device_code     TEXT         NOT NULL,
    asset_kind      TEXT         NOT NULL DEFAULT 'PUMP',  -- PUMP | DMA | RESERVOIR | SAMPLE_POINT | METER
    event_type      TEXT         NOT NULL,   -- ALARM_RAISED | ALARM_CLEARED | STATE_CHANGE | MAINT_START | MAINT_END
    alarm_code      TEXT,
    severity        TEXT,
    from_status     TEXT,
    to_status       TEXT,
    detail          JSONB        NOT NULL DEFAULT '{}'::jsonb,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS stg_device_event_ts_idx  ON stg.device_event (event_ts DESC);
CREATE INDEX IF NOT EXISTS stg_device_event_dev_idx ON stg.device_event (device_code, event_ts);
CREATE INDEX IF NOT EXISTS stg_device_event_loaded_idx ON stg.device_event (loaded_at DESC);

CREATE TABLE IF NOT EXISTS stg.work_order (
    wo_number       TEXT         PRIMARY KEY,
    asset_code      TEXT         NOT NULL,
    asset_kind      TEXT         NOT NULL DEFAULT 'PUMP',
    dma_code        TEXT,
    wo_type         TEXT         NOT NULL,   -- PREVENTIVE | CORRECTIVE | PREDICTIVE | LEAK_REPAIR
    priority        TEXT,
    alarm_code      TEXT,
    opened_at       TIMESTAMPTZ  NOT NULL,
    started_at      TIMESTAMPTZ,
    closed_at       TIMESTAMPTZ,
    labor_hours     DOUBLE PRECISION,
    part_cost_thb   DOUBLE PRECISION,
    labor_cost_thb  DOUBLE PRECISION,
    water_saved_m3_day DOUBLE PRECISION,     -- สำหรับงานซ่อมท่อรั่ว
    status          TEXT         NOT NULL,
    loaded_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS stg_work_order_asset_idx  ON stg.work_order (asset_code, opened_at DESC);
CREATE INDEX IF NOT EXISTS stg_work_order_loaded_idx ON stg.work_order (loaded_at DESC);
