-- 006: ตาราง fact ของระบบประปา

-- fact ระดับรายการ: หนึ่งแถวต่อหนึ่งเครื่องสูบต่อหนึ่งจังหวะ telemetry
CREATE TABLE IF NOT EXISTS dw.fact_pump_telemetry (
    event_ts        TIMESTAMPTZ  NOT NULL,
    device_sk       INTEGER      NOT NULL,
    station_sk      INTEGER,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    alarm_sk        INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    shift_sk        INTEGER,
    status          TEXT         NOT NULL,
    suction_bar     DOUBLE PRECISION,
    discharge_bar   DOUBLE PRECISION,
    head_bar        DOUBLE PRECISION,
    flow_m3h        DOUBLE PRECISION,
    motor_temp_c    DOUBLE PRECISION,
    current_amp     DOUBLE PRECISION,
    voltage_v       DOUBLE PRECISION,
    power_kw        DOUBLE PRECISION,
    vibration_mms   DOUBLE PRECISION,
    rpm             DOUBLE PRECISION,
    runtime_hours   DOUBLE PRECISION,
    -- ค่าที่ ETL คำนวณเพิ่ม ไม่ใช่ค่าที่อุปกรณ์หน้างานส่งมา
    -- dt_seconds คือระยะเวลาที่แถวนี้ "แทน" นับจากค่าวัดก่อนหน้า
    -- จำเป็นต่อการแปลงอัตรา (m3/h, kW) เป็นปริมาณ (m3, kWh) และต่อการรู้ว่า
    -- ชั่วโมงหนึ่งมีข้อมูลครอบคลุมจริงกี่วินาที ซึ่งเป็นตัวหารของทุก KPI รายวัน
    dt_seconds      DOUBLE PRECISION,
    volume_m3       DOUBLE PRECISION,
    energy_kwh      DOUBLE PRECISION,
    -- kWh ต่อน้ำ 1 m3 คือ KPI หลักด้านพลังงานของการประปา
    specific_energy_kwh_m3 DOUBLE PRECISION,
    hydraulic_kw    DOUBLE PRECISION,
    efficiency_pct  DOUBLE PRECISION,
    temp_margin_c   DOUBLE PRECISION,
    vib_margin_mms  DOUBLE PRECISION,
    health_index    DOUBLE PRECISION,
    is_running      BOOLEAN      NOT NULL DEFAULT FALSE,
    is_anomaly      BOOLEAN      NOT NULL DEFAULT FALSE,
    anomaly_reasons TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    msg_id          UUID         NOT NULL,
    PRIMARY KEY (device_sk, event_ts, msg_id)
);
SELECT create_hypertable('dw.fact_pump_telemetry', 'event_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_pump_ts_idx      ON dw.fact_pump_telemetry (event_ts DESC);
CREATE INDEX IF NOT EXISTS fact_pump_alarm_idx   ON dw.fact_pump_telemetry (alarm_sk, event_ts DESC);
CREATE INDEX IF NOT EXISTS fact_pump_anomaly_idx ON dw.fact_pump_telemetry (event_ts DESC) WHERE is_anomaly;

-- fact ระดับรายการของ DMA: น้ำเข้า DMA และแรงดันบริการ
CREATE TABLE IF NOT EXISTS dw.fact_dma_flow (
    event_ts        TIMESTAMPTZ  NOT NULL,
    dma_sk          INTEGER      NOT NULL,
    area_sk         INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    shift_sk        INTEGER,
    inlet_flow_m3h  DOUBLE PRECISION,
    inlet_total_m3  DOUBLE PRECISION,
    dt_seconds      DOUBLE PRECISION,
    volume_m3       DOUBLE PRECISION,
    zone_pressure_bar DOUBLE PRECISION,
    min_pressure_bar  DOUBLE PRECISION,
    -- แรงดันต่ำกว่าเกณฑ์บริการหรือไม่ เป็นฐานของ pressure compliance
    is_pressure_ok  BOOLEAN      NOT NULL DEFAULT TRUE,
    pressure_margin_bar DOUBLE PRECISION,
    -- ปริมาณน้ำรั่วที่ประเมินจากแรงดัน ตามหลัก FAVAD (leak ∝ P^N1)
    is_anomaly      BOOLEAN      NOT NULL DEFAULT FALSE,
    anomaly_reasons TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    msg_id          UUID         NOT NULL,
    PRIMARY KEY (dma_sk, event_ts, msg_id)
);
SELECT create_hypertable('dw.fact_dma_flow', 'event_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_dma_flow_ts_idx ON dw.fact_dma_flow (event_ts DESC);

-- fact คุณภาพน้ำ พร้อมผลเทียบเกณฑ์ที่คำนวณไว้แล้ว
CREATE TABLE IF NOT EXISTS dw.fact_water_quality (
    event_ts        TIMESTAMPTZ  NOT NULL,
    point_sk        INTEGER      NOT NULL,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    chlorine_mg_l   DOUBLE PRECISION,
    turbidity_ntu   DOUBLE PRECISION,
    ph              DOUBLE PRECISION,
    conductivity_us_cm DOUBLE PRECISION,
    water_temp_c    DOUBLE PRECISION,
    chlorine_ok     BOOLEAN,
    turbidity_ok    BOOLEAN,
    ph_ok           BOOLEAN,
    conductivity_ok BOOLEAN,
    all_params_ok   BOOLEAN,
    violation_codes TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    dq_score        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    msg_id          UUID         NOT NULL,
    PRIMARY KEY (point_sk, event_ts, msg_id)
);
SELECT create_hypertable('dw.fact_water_quality', 'event_ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_wq_ts_idx ON dw.fact_water_quality (event_ts DESC);
CREATE INDEX IF NOT EXISTS fact_wq_bad_idx ON dw.fact_water_quality (event_ts DESC) WHERE NOT all_params_ok;

-- fact ระดับน้ำในถัง ใช้ดูรอบการหมุนเวียนน้ำและความมั่นคงของการจ่ายน้ำ
CREATE TABLE IF NOT EXISTS dw.fact_reservoir (
    event_ts        TIMESTAMPTZ  NOT NULL,
    station_sk      INTEGER      NOT NULL,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    level_m         DOUBLE PRECISION,
    volume_m3       DOUBLE PRECISION,
    pct_full        DOUBLE PRECISION,
    inflow_m3h      DOUBLE PRECISION,
    outflow_m3h     DOUBLE PRECISION,
    net_m3h         DOUBLE PRECISION,
    -- ชั่วโมงที่จ่ายน้ำได้ถ้าไม่มีน้ำเข้าเพิ่ม เป็นตัวชี้ความเสี่ยงน้ำไม่ไหล
    hours_of_storage DOUBLE PRECISION,
    is_low          BOOLEAN      NOT NULL DEFAULT FALSE,
    msg_id          UUID         NOT NULL,
    PRIMARY KEY (station_sk, event_ts, msg_id)
);
SELECT create_hypertable('dw.fact_reservoir', 'event_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_reservoir_ts_idx ON dw.fact_reservoir (event_ts DESC);

-- fact การใช้น้ำรายมาตรรายชั่วโมง จาก AMI
CREATE TABLE IF NOT EXISTS dw.fact_meter_reading_hourly (
    hour_ts         TIMESTAMPTZ  NOT NULL,
    meter_sk        INTEGER      NOT NULL,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    index_m3        DOUBLE PRECISION,
    consumption_m3  DOUBLE PRECISION,
    flow_lph        DOUBLE PRECISION,
    battery_pct     DOUBLE PRECISION,
    -- ความผิดปกติฝั่งผู้ใช้น้ำ: ไหลต่อเนื่องคือสัญญาณท่อในบ้านรั่ว
    is_continuous_flow BOOLEAN   NOT NULL DEFAULT FALSE,
    is_zero_consumption BOOLEAN  NOT NULL DEFAULT FALSE,
    is_reverse_flow BOOLEAN      NOT NULL DEFAULT FALSE,
    is_spike        BOOLEAN      NOT NULL DEFAULT FALSE,
    meter_flags     TEXT[]       NOT NULL DEFAULT ARRAY[]::TEXT[],
    PRIMARY KEY (meter_sk, hour_ts)
);
SELECT create_hypertable('dw.fact_meter_reading_hourly', 'hour_ts',
       chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_meter_hour_idx ON dw.fact_meter_reading_hourly (hour_ts DESC);

-- fact water balance รายชั่วโมงต่อ DMA — หัวใจของการคิดน้ำสูญเสีย
CREATE TABLE IF NOT EXISTS dw.fact_dma_hourly (
    hour_ts         TIMESTAMPTZ  NOT NULL,
    dma_sk          INTEGER      NOT NULL,
    area_sk         INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    shift_sk        INTEGER,
    -- ด้านน้ำเข้า
    system_input_m3 DOUBLE PRECISION NOT NULL DEFAULT 0,
    -- ด้านการใช้น้ำที่ถูกต้อง
    billed_m3       DOUBLE PRECISION NOT NULL DEFAULT 0,
    unbilled_authorized_m3 DOUBLE PRECISION NOT NULL DEFAULT 0,
    ami_metered_m3  DOUBLE PRECISION NOT NULL DEFAULT 0,
    -- น้ำสูญเสีย
    water_loss_m3   DOUBLE PRECISION,
    nrw_m3          DOUBLE PRECISION,
    -- แรงดันและการบริการ
    avg_pressure_bar DOUBLE PRECISION,
    min_pressure_bar DOUBLE PRECISION,
    pressure_ok_samples INTEGER   NOT NULL DEFAULT 0,
    pressure_samples INTEGER      NOT NULL DEFAULT 0,
    -- พลังงานที่ใช้สูบน้ำเข้า DMA นี้
    energy_kwh      DOUBLE PRECISION NOT NULL DEFAULT 0,
    -- จำนวนวินาทีที่ชั่วโมงนั้นมีข้อมูลจริง ใช้ปรับค่าให้เป็นอัตราต่อวันเต็ม
    -- ชั่วโมงที่ข้อมูลไม่ครบ (เช่นชั่วโมงปัจจุบัน หรือช่วงที่ขาดการสื่อสาร) จะได้ค่าน้อยกว่า 3600
    covered_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    -- flow ต่ำสุดในชั่วโมงนั้น ใช้ประกอบการหา MNF
    min_flow_m3h    DOUBLE PRECISION,
    avg_flow_m3h    DOUBLE PRECISION,
    PRIMARY KEY (dma_sk, hour_ts)
);
SELECT create_hypertable('dw.fact_dma_hourly', 'hour_ts',
       chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_dma_hourly_idx ON dw.fact_dma_hourly (hour_ts DESC);

-- fact พลังงานรายชั่วโมงต่อเครื่องสูบ
CREATE TABLE IF NOT EXISTS dw.fact_energy_hourly (
    hour_ts         TIMESTAMPTZ  NOT NULL,
    device_sk       INTEGER      NOT NULL,
    station_sk      INTEGER,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    shift_sk        INTEGER,
    energy_kwh      DOUBLE PRECISION NOT NULL DEFAULT 0,
    energy_cost_thb DOUBLE PRECISION NOT NULL DEFAULT 0,
    volume_m3       DOUBLE PRECISION NOT NULL DEFAULT 0,
    specific_energy_kwh_m3 DOUBLE PRECISION,
    running_seconds BIGINT       NOT NULL DEFAULT 0,
    avg_power_kw    DOUBLE PRECISION,
    avg_efficiency_pct DOUBLE PRECISION,
    PRIMARY KEY (device_sk, hour_ts)
);
SELECT create_hypertable('dw.fact_energy_hourly', 'hour_ts',
       chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS fact_energy_hour_idx ON dw.fact_energy_hourly (hour_ts DESC);

-- fact แบบ accumulating snapshot: หนึ่งแถวต่อหนึ่งช่วง alarm ปิดแถวเมื่อ alarm หาย
CREATE TABLE IF NOT EXISTS dw.fact_alarm_episode (
    episode_id      BIGSERIAL    PRIMARY KEY,
    asset_kind      TEXT         NOT NULL DEFAULT 'PUMP',
    asset_code      TEXT         NOT NULL,
    device_sk       INTEGER,
    station_sk      INTEGER,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    alarm_sk        INTEGER      NOT NULL,
    date_sk         INTEGER      NOT NULL,
    shift_sk        INTEGER,
    started_at      TIMESTAMPTZ  NOT NULL,
    ended_at        TIMESTAMPTZ,
    duration_seconds DOUBLE PRECISION,
    is_open         BOOLEAN      NOT NULL DEFAULT TRUE,
    is_downtime     BOOLEAN      NOT NULL DEFAULT FALSE,
    affects_service BOOLEAN      NOT NULL DEFAULT FALSE,
    -- จำนวนผู้ใช้น้ำที่ได้รับผลกระทบ ถ้า alarm นั้นกระทบการจ่ายน้ำ
    connections_affected INTEGER NOT NULL DEFAULT 0,
    peak_temp_c     DOUBLE PRECISION,
    peak_vib_mms    DOUBLE PRECISION,
    peak_current_amp DOUBLE PRECISION,
    sample_count    INTEGER      NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS fact_alarm_episode_open_uq
    ON dw.fact_alarm_episode (asset_code, alarm_sk) WHERE is_open;
CREATE INDEX IF NOT EXISTS fact_alarm_episode_start_idx ON dw.fact_alarm_episode (started_at DESC);

CREATE TABLE IF NOT EXISTS dw.fact_work_order (
    wo_number       TEXT         PRIMARY KEY,
    asset_kind      TEXT         NOT NULL DEFAULT 'PUMP',
    asset_code      TEXT         NOT NULL,
    device_sk       INTEGER,
    dma_sk          INTEGER,
    area_sk         INTEGER      NOT NULL,
    alarm_sk        INTEGER,
    date_sk         INTEGER      NOT NULL,
    wo_type         TEXT         NOT NULL,
    priority        TEXT,
    opened_at       TIMESTAMPTZ  NOT NULL,
    started_at      TIMESTAMPTZ,
    closed_at       TIMESTAMPTZ,
    response_minutes DOUBLE PRECISION,
    repair_minutes  DOUBLE PRECISION,
    labor_hours     DOUBLE PRECISION,
    part_cost_thb   DOUBLE PRECISION,
    labor_cost_thb  DOUBLE PRECISION,
    total_cost_thb  DOUBLE PRECISION,
    -- งานซ่อมท่อรั่วให้ผลเป็นน้ำที่กู้คืนได้ ใช้คิดความคุ้มค่าของงาน
    water_saved_m3_day DOUBLE PRECISION,
    water_value_thb_year DOUBLE PRECISION,
    status          TEXT         NOT NULL
);
CREATE INDEX IF NOT EXISTS fact_work_order_asset_idx ON dw.fact_work_order (asset_code, opened_at DESC);
CREATE INDEX IF NOT EXISTS fact_work_order_dma_idx   ON dw.fact_work_order (dma_sk, opened_at DESC);

-- คอลัมน์ที่เพิ่มภายหลัง ใช้ ALTER แบบ IF NOT EXISTS เพื่อให้ migration เดินได้กับฐานข้อมูลเดิม
ALTER TABLE dw.fact_pump_telemetry ADD COLUMN IF NOT EXISTS dt_seconds DOUBLE PRECISION;
ALTER TABLE dw.fact_dma_flow       ADD COLUMN IF NOT EXISTS dt_seconds DOUBLE PRECISION;
ALTER TABLE dw.fact_dma_hourly     ADD COLUMN IF NOT EXISTS covered_seconds DOUBLE PRECISION NOT NULL DEFAULT 0;
