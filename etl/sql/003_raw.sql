-- 003: ชั้นรับข้อมูลดิบ Node-RED เขียนลงที่นี่ที่เดียว ไม่เขียนชั้นอื่น
--
-- แหล่งข้อมูลของระบบประปา 7 สาย:
--   pump_telemetry  เครื่องสูบน้ำในสถานีสูบจ่าย (ทุก 2 วินาที)
--   device_event    เหตุการณ์เปลี่ยนสถานะ / alarm
--   dma_flow        มาตรวัดน้ำหลักที่ทางเข้า DMA + แรงดันในโซน (ทุก 2 วินาที)
--   reservoir       ระดับน้ำในถังเก็บน้ำใส (ทุก 10 วินาที)
--   water_quality   คลอรีนคงเหลือ ความขุ่น pH conductivity ตามจุดเก็บตัวอย่าง
--   ami_reading     มาตรน้ำครัวเรือนแบบอ่านอัตโนมัติ (รายชั่วโมง)
--   dma_billing     ปริมาณน้ำที่ออกใบแจ้งหนี้ได้ รวมทั้ง DMA (รายชั่วโมง)

CREATE TABLE IF NOT EXISTS raw.pump_telemetry (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    source       TEXT         NOT NULL DEFAULT 'node-red',
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.pump_telemetry', 'ingest_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS raw_pump_telemetry_ingest_idx
    ON raw.pump_telemetry (ingest_ts DESC);

CREATE TABLE IF NOT EXISTS raw.device_event (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.device_event', 'ingest_ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS raw.dma_flow (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.dma_flow', 'ingest_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS raw.reservoir (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.reservoir', 'ingest_ts',
       chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS raw.water_quality (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.water_quality', 'ingest_ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS raw.ami_reading (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.ami_reading', 'ingest_ts',
       chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS raw.dma_billing (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.dma_billing', 'ingest_ts',
       chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS raw.work_order (
    raw_id       BIGSERIAL    NOT NULL,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL,
    PRIMARY KEY (raw_id, ingest_ts)
);
SELECT create_hypertable('raw.work_order', 'ingest_ts',
       chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);

-- ข้อมูลหลักของสินทรัพย์และ DMA มาเป็น feed ที่เปลี่ยนช้า ไม่ใช่ข้อมูลวัด
CREATE TABLE IF NOT EXISTS raw.asset_master (
    raw_id       BIGSERIAL    PRIMARY KEY,
    ingest_ts    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    topic        TEXT         NOT NULL,
    payload      JSONB        NOT NULL
);
CREATE INDEX IF NOT EXISTS raw_asset_master_ingest_idx
    ON raw.asset_master (ingest_ts DESC);
