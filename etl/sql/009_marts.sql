-- 009: data mart ของการประปา เป็นตารางจริง สร้างใหม่โดย Python ETL

-- Non-Revenue Water ตามโครงสร้าง water balance ของ IWA
--   System Input Volume = Billed Authorized + Unbilled Authorized + Water Losses
--   Water Losses        = Apparent Losses (มาตรคลาด/ใช้น้ำไม่ผ่านมาตร) + Real Losses (รั่ว)
--   NRW %               = (System Input - Billed Authorized) / System Input
CREATE TABLE IF NOT EXISTS mart.nrw_daily (
    date_sk          INTEGER NOT NULL,
    full_date        DATE    NOT NULL,
    dma_code         TEXT    NOT NULL,
    dma_name         TEXT,
    area_code        TEXT    NOT NULL,
    customer_profile TEXT,
    connection_count INTEGER,
    mains_length_km  DOUBLE PRECISION,
    -- water balance (m3/วัน)
    system_input_m3  DOUBLE PRECISION NOT NULL DEFAULT 0,
    billed_m3        DOUBLE PRECISION NOT NULL DEFAULT 0,
    unbilled_authorized_m3 DOUBLE PRECISION NOT NULL DEFAULT 0,
    water_loss_m3    DOUBLE PRECISION,
    apparent_loss_m3 DOUBLE PRECISION,
    real_loss_m3     DOUBLE PRECISION,
    nrw_m3           DOUBLE PRECISION,
    nrw_pct          DOUBLE PRECISION,
    -- ตัวชี้วัดที่เทียบระหว่าง DMA ได้ (normalised)
    real_loss_l_conn_day  DOUBLE PRECISION,
    real_loss_m3_km_day   DOUBLE PRECISION,
    uarl_l_day       DOUBLE PRECISION,   -- Unavoidable Annual Real Losses
    carl_l_day       DOUBLE PRECISION,   -- Current Annual Real Losses
    ili              DOUBLE PRECISION,   -- Infrastructure Leakage Index = CARL / UARL
    -- Minimum Night Flow
    mnf_m3h          DOUBLE PRECISION,
    legit_night_use_m3h DOUBLE PRECISION,
    net_night_flow_m3h  DOUBLE PRECISION,
    leakage_from_mnf_m3_day DOUBLE PRECISION,
    avg_pressure_bar DOUBLE PRECISION,
    -- มูลค่าความสูญเสีย
    energy_kwh       DOUBLE PRECISION,
    specific_energy_kwh_m3 DOUBLE PRECISION,
    energy_lost_kwh  DOUBLE PRECISION,
    water_value_lost_thb DOUBLE PRECISION,
    energy_cost_lost_thb DOUBLE PRECISION,
    total_loss_cost_thb  DOUBLE PRECISION,
    -- เทียบเป้า
    nrw_target_pct   DOUBLE PRECISION,
    vs_target_pp     DOUBLE PRECISION,   -- ส่วนต่างเป็น percentage point
    performance_band TEXT,               -- GOOD | ACCEPTABLE | POOR | CRITICAL
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date_sk, dma_code)
);

-- ระดับบริการที่ผู้ใช้น้ำรู้สึกได้: แรงดันพอไหม น้ำไหลต่อเนื่องไหม
CREATE TABLE IF NOT EXISTS mart.service_level_daily (
    date_sk          INTEGER NOT NULL,
    full_date        DATE    NOT NULL,
    dma_code         TEXT    NOT NULL,
    area_code        TEXT    NOT NULL,
    connection_count INTEGER,
    pressure_samples INTEGER NOT NULL DEFAULT 0,
    pressure_ok_samples INTEGER NOT NULL DEFAULT 0,
    pressure_compliance_pct DOUBLE PRECISION,
    avg_pressure_bar DOUBLE PRECISION,
    min_pressure_bar DOUBLE PRECISION,
    max_pressure_bar DOUBLE PRECISION,
    service_min_pressure_bar DOUBLE PRECISION,
    low_pressure_minutes DOUBLE PRECISION NOT NULL DEFAULT 0,
    -- ชั่วโมงที่จ่ายน้ำได้ตามเกณฑ์ เทียบ 24 ชั่วโมง
    supply_hours     DOUBLE PRECISION,
    continuity_pct   DOUBLE PRECISION,
    interruption_count INTEGER NOT NULL DEFAULT 0,
    connection_hours_lost DOUBLE PRECISION NOT NULL DEFAULT 0,
    reservoir_min_pct_full DOUBLE PRECISION,
    reservoir_min_hours_storage DOUBLE PRECISION,
    service_alarm_count INTEGER NOT NULL DEFAULT 0,
    service_band     TEXT,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date_sk, dma_code)
);

-- คุณภาพน้ำเทียบเกณฑ์น้ำประปาดื่มได้
CREATE TABLE IF NOT EXISTS mart.water_quality_daily (
    date_sk          INTEGER NOT NULL,
    full_date        DATE    NOT NULL,
    point_code       TEXT    NOT NULL,
    point_name       TEXT,
    point_type       TEXT,
    dma_code         TEXT,
    area_code        TEXT    NOT NULL,
    distance_from_station_km DOUBLE PRECISION,
    sample_count     BIGINT  NOT NULL DEFAULT 0,
    avg_chlorine_mg_l DOUBLE PRECISION,
    min_chlorine_mg_l DOUBLE PRECISION,
    avg_turbidity_ntu DOUBLE PRECISION,
    max_turbidity_ntu DOUBLE PRECISION,
    avg_ph           DOUBLE PRECISION,
    min_ph           DOUBLE PRECISION,
    max_ph           DOUBLE PRECISION,
    avg_conductivity_us_cm DOUBLE PRECISION,
    chlorine_compliance_pct DOUBLE PRECISION,
    turbidity_compliance_pct DOUBLE PRECISION,
    ph_compliance_pct DOUBLE PRECISION,
    overall_compliance_pct DOUBLE PRECISION,
    violation_count  BIGINT  NOT NULL DEFAULT 0,
    worst_violation  TEXT,
    compliance_band  TEXT,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date_sk, point_code)
);

-- DMA ที่ควรส่งทีมสำรวจหาท่อรั่วก่อน พร้อมประมาณน้ำและเงินที่กู้คืนได้
CREATE TABLE IF NOT EXISTS mart.leakage_candidates (
    dma_code         TEXT    PRIMARY KEY,
    dma_name         TEXT,
    area_code        TEXT    NOT NULL,
    connection_count INTEGER,
    mains_length_km  DOUBLE PRECISION,
    nrw_pct          DOUBLE PRECISION,
    ili              DOUBLE PRECISION,
    real_loss_m3_day DOUBLE PRECISION,
    real_loss_l_conn_day DOUBLE PRECISION,
    real_loss_m3_km_day  DOUBLE PRECISION,
    mnf_m3h          DOUBLE PRECISION,
    net_night_flow_m3h DOUBLE PRECISION,
    -- ความชันของ MNF ต่อวัน บวกมากคือรั่วกำลังโตขึ้น
    mnf_slope_m3h_day DOUBLE PRECISION,
    burst_suspected  BOOLEAN NOT NULL DEFAULT FALSE,
    days_since_last_repair INTEGER,
    open_leak_wo_count INTEGER NOT NULL DEFAULT 0,
    avg_pressure_bar DOUBLE PRECISION,
    -- ประเมินผลตอบแทนถ้าเข้าซ่อม
    recoverable_m3_day DOUBLE PRECISION,
    recoverable_thb_year DOUBLE PRECISION,
    priority_score   DOUBLE PRECISION,
    priority_band    TEXT,
    recommended_action TEXT,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- สุขภาพเครื่องสูบรายวัน
CREATE TABLE IF NOT EXISTS mart.device_health_daily (
    date_sk          INTEGER NOT NULL,
    full_date        DATE    NOT NULL,
    device_code      TEXT    NOT NULL,
    device_name      TEXT,
    station_code     TEXT,
    dma_code         TEXT,
    area_code        TEXT    NOT NULL,
    criticality      TEXT,
    sample_count     BIGINT  NOT NULL DEFAULT 0,
    running_minutes  DOUBLE PRECISION NOT NULL DEFAULT 0,
    availability_pct DOUBLE PRECISION,
    avg_health_index DOUBLE PRECISION,
    min_health_index DOUBLE PRECISION,
    health_trend_7d  DOUBLE PRECISION,
    avg_temp_c       DOUBLE PRECISION,
    max_temp_c       DOUBLE PRECISION,
    avg_vib_mms      DOUBLE PRECISION,
    max_vib_mms      DOUBLE PRECISION,
    avg_efficiency_pct DOUBLE PRECISION,
    volume_m3        DOUBLE PRECISION,
    energy_kwh       DOUBLE PRECISION,
    specific_energy_kwh_m3 DOUBLE PRECISION,
    alarm_count      BIGINT  NOT NULL DEFAULT 0,
    downtime_minutes DOUBLE PRECISION NOT NULL DEFAULT 0,
    anomaly_count    BIGINT  NOT NULL DEFAULT 0,
    risk_score       DOUBLE PRECISION,
    risk_band        TEXT,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date_sk, device_code)
);

-- พลังงานและต้นทุนการสูบจ่าย แยกตามเครื่องสูบ
CREATE TABLE IF NOT EXISTS mart.energy_performance_daily (
    date_sk          INTEGER NOT NULL,
    full_date        DATE    NOT NULL,
    device_code      TEXT    NOT NULL,
    station_code     TEXT,
    dma_code         TEXT,
    area_code        TEXT    NOT NULL,
    energy_kwh       DOUBLE PRECISION NOT NULL DEFAULT 0,
    energy_cost_thb  DOUBLE PRECISION NOT NULL DEFAULT 0,
    volume_m3        DOUBLE PRECISION NOT NULL DEFAULT 0,
    specific_energy_kwh_m3 DOUBLE PRECISION,
    benchmark_kwh_m3 DOUBLE PRECISION,
    excess_kwh       DOUBLE PRECISION,
    excess_cost_thb  DOUBLE PRECISION,
    avg_efficiency_pct DOUBLE PRECISION,
    running_hours    DOUBLE PRECISION,
    -- kWh ต่อน้ำ 1 m3 ที่ขายได้จริง สูงกว่า specific_energy เพราะมีน้ำสูญเสีย
    kwh_per_billed_m3 DOUBLE PRECISION,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date_sk, device_code)
);

CREATE TABLE IF NOT EXISTS mart.alarm_pareto (
    window_days      INTEGER NOT NULL,
    area_code        TEXT    NOT NULL,
    alarm_code       TEXT    NOT NULL,
    alarm_name       TEXT,
    severity         TEXT,
    category         TEXT,
    asset_kind       TEXT,
    episode_count    BIGINT  NOT NULL DEFAULT 0,
    total_minutes    DOUBLE PRECISION NOT NULL DEFAULT 0,
    avg_minutes      DOUBLE PRECISION,
    affected_assets  INTEGER NOT NULL DEFAULT 0,
    downtime_minutes DOUBLE PRECISION NOT NULL DEFAULT 0,
    connection_hours_affected DOUBLE PRECISION NOT NULL DEFAULT 0,
    pct_of_total     DOUBLE PRECISION,
    cum_pct          DOUBLE PRECISION,
    pareto_rank      INTEGER,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (window_days, area_code, alarm_code)
);

CREATE TABLE IF NOT EXISTS mart.reliability_monthly (
    year_month       TEXT    NOT NULL,
    area_code        TEXT    NOT NULL,
    device_code      TEXT    NOT NULL,
    criticality      TEXT,
    failure_count    BIGINT  NOT NULL DEFAULT 0,
    downtime_minutes DOUBLE PRECISION NOT NULL DEFAULT 0,
    uptime_minutes   DOUBLE PRECISION NOT NULL DEFAULT 0,
    mtbf_hours       DOUBLE PRECISION,
    mttr_hours       DOUBLE PRECISION,
    availability_pct DOUBLE PRECISION,
    wo_count         BIGINT  NOT NULL DEFAULT 0,
    maintenance_cost_thb DOUBLE PRECISION NOT NULL DEFAULT 0,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (year_month, device_code)
);

-- จัดอันดับงานบำรุงรักษาเชิงพยากรณ์ของเครื่องสูบ
CREATE TABLE IF NOT EXISTS mart.maintenance_priority (
    device_code      TEXT    PRIMARY KEY,
    device_name      TEXT,
    station_code     TEXT,
    dma_code         TEXT,
    area_code        TEXT    NOT NULL,
    criticality      TEXT,
    health_index     DOUBLE PRECISION,
    health_slope_per_day DOUBLE PRECISION,
    days_to_threshold DOUBLE PRECISION,
    vib_slope_per_day DOUBLE PRECISION,
    temp_slope_per_day DOUBLE PRECISION,
    specific_energy_slope DOUBLE PRECISION,
    alarms_7d        BIGINT  NOT NULL DEFAULT 0,
    downtime_minutes_7d DOUBLE PRECISION NOT NULL DEFAULT 0,
    runtime_hours    DOUBLE PRECISION,
    days_since_overhaul INTEGER,
    open_wo_count    INTEGER NOT NULL DEFAULT 0,
    -- จำนวนผู้ใช้น้ำที่เครื่องนี้รับผิดชอบ ทำให้ความเสี่ยงสะท้อนผลกระทบจริง
    connections_at_risk INTEGER,
    risk_score       DOUBLE PRECISION,
    risk_band        TEXT,
    recommended_action TEXT,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ความผิดปกติฝั่งผู้ใช้น้ำ จากข้อมูล AMI รายชั่วโมง
CREATE TABLE IF NOT EXISTS mart.customer_meter_insight (
    meter_code       TEXT    PRIMARY KEY,
    dma_code         TEXT,
    area_code        TEXT    NOT NULL,
    customer_type    TEXT,
    meter_size_mm    INTEGER,
    days_observed    INTEGER NOT NULL DEFAULT 0,
    total_m3_7d      DOUBLE PRECISION NOT NULL DEFAULT 0,
    avg_m3_day       DOUBLE PRECISION,
    -- จำนวนชั่วโมงที่มีน้ำไหลตลอดใน 7 วัน สัญญาณของท่อหรือชักโครกรั่วในบ้าน
    continuous_flow_hours BIGINT NOT NULL DEFAULT 0,
    zero_hours       BIGINT  NOT NULL DEFAULT 0,
    reverse_flow_hours BIGINT NOT NULL DEFAULT 0,
    spike_hours      BIGINT  NOT NULL DEFAULT 0,
    min_night_flow_lph DOUBLE PRECISION,
    estimated_leak_m3_day DOUBLE PRECISION,
    estimated_bill_impact_thb_month DOUBLE PRECISION,
    battery_pct      DOUBLE PRECISION,
    issue_code       TEXT,       -- CUSTOMER_SIDE_LEAK | NO_CONSUMPTION | REVERSE_FLOW | METER_BATTERY_LOW | OK
    issue_band       TEXT,
    recommended_action TEXT,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mart.dq_daily (
    date_sk          INTEGER NOT NULL,
    full_date        DATE    NOT NULL,
    rows_landed      BIGINT  NOT NULL DEFAULT 0,
    rows_staged      BIGINT  NOT NULL DEFAULT 0,
    rows_warehoused  BIGINT  NOT NULL DEFAULT 0,
    rows_rejected    BIGINT  NOT NULL DEFAULT 0,
    duplicate_rows   BIGINT  NOT NULL DEFAULT 0,
    late_rows        BIGINT  NOT NULL DEFAULT 0,
    invalid_rows     BIGINT  NOT NULL DEFAULT 0,
    null_measure_rows BIGINT NOT NULL DEFAULT 0,
    out_of_range_rows BIGINT NOT NULL DEFAULT 0,
    avg_dq_score     DOUBLE PRECISION,
    avg_lag_seconds  DOUBLE PRECISION,
    max_lag_seconds  DOUBLE PRECISION,
    completeness_pct DOUBLE PRECISION,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date_sk)
);
