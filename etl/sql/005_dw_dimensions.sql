-- 005: dimension มาตรฐานของระบบประปา
--
-- ลำดับชั้นสินทรัพย์: เขตจ่ายน้ำ (service area) → DMA → สถานีสูบจ่าย → เครื่องสูบ
-- DMA = District Metered Area พื้นที่จ่ายน้ำที่ปิดล้อมและมีมาตรวัดน้ำหลักที่ทางเข้า
-- เป็นหน่วยพื้นฐานที่ใช้คิด water balance และหาน้ำสูญเสียของการประปาทั่วโลก

CREATE TABLE IF NOT EXISTS dw.dim_service_area (
    area_sk      SERIAL      PRIMARY KEY,
    area_code    TEXT        NOT NULL UNIQUE,
    area_name    TEXT        NOT NULL,
    province     TEXT,
    region       TEXT,
    timezone     TEXT        NOT NULL DEFAULT 'Asia/Bangkok',
    energy_tariff_thb_kwh DOUBLE PRECISION NOT NULL DEFAULT 4.20,
    -- ต้นทุนผลิตน้ำต่อ 1 m3 (ไม่รวมค่าไฟสูบจ่าย) ใช้ตีมูลค่าน้ำสูญเสีย
    production_cost_thb_m3 DOUBLE PRECISION NOT NULL DEFAULT 9.50,
    -- ค่าน้ำที่เรียกเก็บเฉลี่ยต่อ 1 m3 ใช้ตีรายได้ที่หายไปจาก NRW
    tariff_thb_m3 DOUBLE PRECISION NOT NULL DEFAULT 14.00,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dw.dim_dma (
    dma_sk            SERIAL      PRIMARY KEY,
    dma_code          TEXT        NOT NULL UNIQUE,
    dma_name          TEXT        NOT NULL,
    area_sk           INTEGER     NOT NULL REFERENCES dw.dim_service_area(area_sk),
    -- ลักษณะผู้ใช้น้ำ ใช้อธิบายรูปแบบการใช้น้ำรายวัน
    customer_profile  TEXT,                    -- RESIDENTIAL | DENSE_URBAN | COMMERCIAL | SUBURBAN
    connection_count  INTEGER     NOT NULL DEFAULT 0,
    population_served INTEGER,
    -- ตัวแปรที่จำเป็นต่อการคำนวณ UARL และ ILI ตามมาตรฐาน IWA
    mains_length_km   DOUBLE PRECISION NOT NULL DEFAULT 0,
    service_line_length_km DOUBLE PRECISION NOT NULL DEFAULT 0,
    avg_pipe_age_years DOUBLE PRECISION,
    ground_elevation_m DOUBLE PRECISION,
    -- เกณฑ์ระดับบริการ
    service_min_pressure_bar DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    service_max_pressure_bar DOUBLE PRECISION NOT NULL DEFAULT 5.5,
    -- การใช้น้ำกลางคืนที่ถือว่าปกติ ต่อ 1 รายต่อชั่วโมง ใช้แยกน้ำรั่วออกจาก MNF
    legit_night_use_l_conn_h DOUBLE PRECISION NOT NULL DEFAULT 1.7,
    nrw_target_pct    DOUBLE PRECISION NOT NULL DEFAULT 15.0,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dw.dim_station (
    station_sk    SERIAL      PRIMARY KEY,
    station_code  TEXT        NOT NULL UNIQUE,
    station_name  TEXT        NOT NULL,
    dma_sk        INTEGER     REFERENCES dw.dim_dma(dma_sk),
    area_sk       INTEGER     NOT NULL REFERENCES dw.dim_service_area(area_sk),
    station_type  TEXT        NOT NULL DEFAULT 'BOOSTER',  -- BOOSTER | INTAKE | DISTRIBUTION
    reservoir_code TEXT,
    reservoir_capacity_m3 DOUBLE PRECISION,
    reservoir_height_m    DOUBLE PRECISION,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- SCD Type 2: คุณสมบัติเครื่องสูบเปลี่ยนตามเวลา (เปลี่ยนพิกัด, โอเวอร์ฮอล, แก้เกณฑ์ alarm)
CREATE TABLE IF NOT EXISTS dw.dim_device (
    device_sk       SERIAL      PRIMARY KEY,
    device_code     TEXT        NOT NULL,
    device_name     TEXT,
    station_sk      INTEGER     REFERENCES dw.dim_station(station_sk),
    dma_sk          INTEGER     REFERENCES dw.dim_dma(dma_sk),
    area_sk         INTEGER     REFERENCES dw.dim_service_area(area_sk),
    manufacturer    TEXT,
    model           TEXT,
    criticality     TEXT,                       -- ระดับความสำคัญ A | B | C
    rated_power_kw  DOUBLE PRECISION,
    rated_flow_m3h  DOUBLE PRECISION,
    rated_head_bar  DOUBLE PRECISION,
    install_date    DATE,
    overhaul_date   DATE,
    -- เก็บเกณฑ์ alarm ไว้บน dimension เพื่อให้ warehouse อธิบายตัวเองได้
    temp_warn_c     DOUBLE PRECISION NOT NULL DEFAULT 75,
    temp_alarm_c    DOUBLE PRECISION NOT NULL DEFAULT 90,
    -- ค่า default คือเกณฑ์ ISO 10816-7:2009 ของ Category 2 กำลัง ≤ 200 kW
    -- ซึ่งเป็นกรณีของเครื่องสูบจ่ายน้ำทั่วไป ค่าจริงของแต่ละเครื่องคำนวณจาก
    -- dw.iso10816_7_vib_warn_mms() / dw.iso10816_7_vib_alarm_mms() ใน 012_helpers.sql
    vib_warn_mms    DOUBLE PRECISION NOT NULL DEFAULT 5.1,
    vib_alarm_mms   DOUBLE PRECISION NOT NULL DEFAULT 8.5,
    current_warn_a  DOUBLE PRECISION NOT NULL DEFAULT 18,
    suction_min_bar DOUBLE PRECISION NOT NULL DEFAULT 0.3,
    -- คอลัมน์สำหรับติดตามเวอร์ชันแบบ SCD2
    valid_from      TIMESTAMPTZ NOT NULL DEFAULT now(),
    valid_to        TIMESTAMPTZ NOT NULL DEFAULT 'infinity',
    is_current      BOOLEAN     NOT NULL DEFAULT TRUE,
    row_hash        TEXT        NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS dim_device_current_uq
    ON dw.dim_device (device_code) WHERE is_current;
CREATE INDEX IF NOT EXISTS dim_device_code_idx ON dw.dim_device (device_code, valid_from DESC);

-- มาตรน้ำผู้ใช้ ขนาดมาตรสำคัญเพราะมาตรเล็กที่ไหลช้าจะอ่านค่าได้ต่ำกว่าจริง (apparent loss)
CREATE TABLE IF NOT EXISTS dw.dim_customer_meter (
    meter_sk        SERIAL      PRIMARY KEY,
    meter_code      TEXT        NOT NULL UNIQUE,
    dma_sk          INTEGER     REFERENCES dw.dim_dma(dma_sk),
    area_sk         INTEGER     REFERENCES dw.dim_service_area(area_sk),
    customer_type   TEXT,                       -- RESIDENTIAL | COMMERCIAL | GOVERNMENT
    meter_size_mm   INTEGER,
    meter_brand     TEXT,
    install_date    DATE,
    -- ค่าความคลาดเคลื่อนของมาตร ติดลบ = อ่านได้ต่ำกว่าน้ำที่ไหลจริง
    accuracy_error_pct DOUBLE PRECISION NOT NULL DEFAULT 0,
    is_active       BOOLEAN     NOT NULL DEFAULT TRUE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- จุดเก็บตัวอย่างน้ำ ระยะทางจากสถานีเป็นตัวอธิบายคลอรีนคงเหลือที่ลดลง
CREATE TABLE IF NOT EXISTS dw.dim_sample_point (
    point_sk        SERIAL      PRIMARY KEY,
    point_code      TEXT        NOT NULL UNIQUE,
    point_name      TEXT,
    dma_sk          INTEGER     REFERENCES dw.dim_dma(dma_sk),
    area_sk         INTEGER     REFERENCES dw.dim_service_area(area_sk),
    point_type      TEXT        NOT NULL DEFAULT 'NETWORK',  -- OUTLET | NETWORK | FAR_POINT
    distance_from_station_km DOUBLE PRECISION,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dw.dim_alarm (
    alarm_sk       SERIAL      PRIMARY KEY,
    alarm_code     TEXT        NOT NULL UNIQUE,
    alarm_name     TEXT        NOT NULL,
    severity       TEXT        NOT NULL,       -- ระดับ NONE | INFO | WARNING | CRITICAL
    category       TEXT,                       -- หมวด MECHANICAL | ELECTRICAL | HYDRAULIC | WATER_QUALITY | LOSS | SENSOR
    asset_kind     TEXT,                       -- PUMP | DMA | RESERVOIR | SAMPLE_POINT | METER
    failure_mode   TEXT,
    is_downtime    BOOLEAN     NOT NULL DEFAULT FALSE,
    affects_service BOOLEAN    NOT NULL DEFAULT FALSE,  -- กระทบผู้ใช้น้ำโดยตรงหรือไม่
    recommended_action TEXT
);

-- dim_alarm มีอยู่ก่อนแล้วจากเวอร์ชันแรกของ project ซึ่งยังไม่มีสองคอลัมน์นี้
-- ใช้ ALTER แบบ IF NOT EXISTS เพื่อให้ migration เดินหน้าได้ทั้งฐานข้อมูลใหม่และฐานข้อมูลเดิม
ALTER TABLE dw.dim_alarm ADD COLUMN IF NOT EXISTS asset_kind TEXT;
ALTER TABLE dw.dim_alarm ADD COLUMN IF NOT EXISTS affects_service BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS dw.dim_date (
    date_sk        INTEGER     PRIMARY KEY,     -- รูปแบบ yyyymmdd
    full_date      DATE        NOT NULL UNIQUE,
    year           SMALLINT    NOT NULL,
    quarter        SMALLINT    NOT NULL,
    month          SMALLINT    NOT NULL,
    month_name     TEXT        NOT NULL,
    week_of_year   SMALLINT    NOT NULL,
    day_of_month   SMALLINT    NOT NULL,
    day_of_week    SMALLINT    NOT NULL,
    day_name       TEXT        NOT NULL,
    is_weekend     BOOLEAN     NOT NULL,
    year_month     TEXT        NOT NULL
);

-- กะเดินเครื่องของพนักงานสถานีสูบจ่าย
CREATE TABLE IF NOT EXISTS dw.dim_shift (
    shift_sk       SERIAL      PRIMARY KEY,
    shift_code     TEXT        NOT NULL UNIQUE,
    shift_name     TEXT        NOT NULL,
    start_hour     SMALLINT    NOT NULL,
    end_hour       SMALLINT    NOT NULL,
    planned_minutes INTEGER    NOT NULL DEFAULT 480
);
