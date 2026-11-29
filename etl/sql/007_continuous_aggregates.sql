-- 007: continuous aggregate ของ TimescaleDB
-- ตัวนี้คือหัวใจของ dashboard เรียลไทม์
--
-- หมายเหตุ 2026-11-27: TimescaleDB รุ่นใหม่ตั้ง materialized_only = true เป็นค่าปริยาย
-- cagg ทุกตัวในไฟล์นี้จึงถูกสร้างแบบ "อ่านเฉพาะที่ materialise แล้ว"
-- ซึ่งตรงข้ามกับที่คอมเมนต์เดิมเขียนไว้
--
-- migration 015 เปิด real-time ให้ตัวที่ bucket เป็นรายนาที (ช่วงท้ายสั้น)
-- ส่วนตัวที่ bucket เป็นรายชั่วโมงคงไว้แบบเดิมโดยตั้งใจ
-- เพราะการเปิด real-time จะทำให้ query ต้องสแกนข้อมูลดิบถึงหนึ่งชั่วโมงทุกครั้ง

CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_pump_1m
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 minute', event_ts) AS bucket,
    device_sk,
    station_sk,
    dma_sk,
    area_sk,
    count(*)                       AS sample_count,
    avg(suction_bar)               AS avg_suction_bar,
    avg(discharge_bar)             AS avg_discharge_bar,
    avg(flow_m3h)                  AS avg_flow_m3h,
    sum(volume_m3)                 AS volume_m3,
    avg(motor_temp_c)              AS avg_temp_c,
    max(motor_temp_c)              AS max_temp_c,
    avg(current_amp)               AS avg_current_amp,
    max(current_amp)               AS max_current_amp,
    avg(power_kw)                  AS avg_power_kw,
    sum(energy_kwh)                AS energy_kwh,
    avg(vibration_mms)             AS avg_vib_mms,
    max(vibration_mms)             AS max_vib_mms,
    avg(efficiency_pct)            AS avg_efficiency_pct,
    avg(specific_energy_kwh_m3)    AS avg_specific_energy,
    avg(health_index)              AS avg_health_index,
    min(health_index)              AS min_health_index,
    count(*) FILTER (WHERE is_running) AS running_samples,
    count(*) FILTER (WHERE is_anomaly) AS anomaly_samples,
    avg(dq_score)                  AS avg_dq_score
FROM dw.fact_pump_telemetry
GROUP BY bucket, device_sk, station_sk, dma_sk, area_sk
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_pump_1m',
    start_offset => INTERVAL '2 hours',
    end_offset   => INTERVAL '1 minute',
    schedule_interval => INTERVAL '1 minute',
    if_not_exists => TRUE);

CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_pump_1h
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 hour', event_ts) AS bucket,
    device_sk,
    dma_sk,
    area_sk,
    count(*)                       AS sample_count,
    avg(flow_m3h)                  AS avg_flow_m3h,
    sum(volume_m3)                 AS volume_m3,
    avg(motor_temp_c)              AS avg_temp_c,
    max(motor_temp_c)              AS max_temp_c,
    avg(current_amp)               AS avg_current_amp,
    avg(power_kw)                  AS avg_power_kw,
    sum(energy_kwh)                AS energy_kwh,
    avg(vibration_mms)             AS avg_vib_mms,
    max(vibration_mms)             AS max_vib_mms,
    avg(efficiency_pct)            AS avg_efficiency_pct,
    avg(specific_energy_kwh_m3)    AS avg_specific_energy,
    avg(health_index)              AS avg_health_index,
    count(*) FILTER (WHERE is_running) AS running_samples,
    count(*) FILTER (WHERE is_anomaly) AS anomaly_samples
FROM dw.fact_pump_telemetry
GROUP BY bucket, device_sk, dma_sk, area_sk
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_pump_1h',
    start_offset => INTERVAL '3 days',
    end_offset   => INTERVAL '1 hour',
    schedule_interval => INTERVAL '10 minutes',
    if_not_exists => TRUE);

-- น้ำเข้า DMA และแรงดันรายนาที เป็นชุดข้อมูลที่หน้าควบคุมเครือข่ายใช้มากที่สุด
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_dma_flow_1m
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 minute', event_ts) AS bucket,
    dma_sk,
    area_sk,
    count(*)                               AS sample_count,
    avg(inlet_flow_m3h)                    AS avg_flow_m3h,
    min(inlet_flow_m3h)                    AS min_flow_m3h,
    max(inlet_flow_m3h)                    AS max_flow_m3h,
    sum(volume_m3)                         AS volume_m3,
    avg(zone_pressure_bar)                 AS avg_pressure_bar,
    min(zone_pressure_bar)                 AS min_pressure_bar,
    count(*) FILTER (WHERE is_pressure_ok) AS pressure_ok_samples,
    count(*) FILTER (WHERE is_anomaly)     AS anomaly_samples,
    avg(dq_score)                          AS avg_dq_score
FROM dw.fact_dma_flow
GROUP BY bucket, dma_sk, area_sk
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_dma_flow_1m',
    start_offset => INTERVAL '2 hours',
    end_offset   => INTERVAL '1 minute',
    schedule_interval => INTERVAL '1 minute',
    if_not_exists => TRUE);

-- ราย 1 ชั่วโมง ใช้หา Minimum Night Flow และดูแนวโน้มน้ำสูญเสีย
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_dma_flow_1h
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 hour', event_ts) AS bucket,
    dma_sk,
    area_sk,
    count(*)                               AS sample_count,
    avg(inlet_flow_m3h)                    AS avg_flow_m3h,
    min(inlet_flow_m3h)                    AS min_flow_m3h,
    sum(volume_m3)                         AS volume_m3,
    avg(zone_pressure_bar)                 AS avg_pressure_bar,
    min(zone_pressure_bar)                 AS min_pressure_bar,
    count(*) FILTER (WHERE is_pressure_ok) AS pressure_ok_samples
FROM dw.fact_dma_flow
GROUP BY bucket, dma_sk, area_sk
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_dma_flow_1h',
    start_offset => INTERVAL '3 days',
    end_offset   => INTERVAL '1 hour',
    schedule_interval => INTERVAL '10 minutes',
    if_not_exists => TRUE);

CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_quality_1h
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 hour', event_ts) AS bucket,
    point_sk,
    dma_sk,
    area_sk,
    count(*)                                  AS sample_count,
    avg(chlorine_mg_l)                        AS avg_chlorine,
    min(chlorine_mg_l)                        AS min_chlorine,
    avg(turbidity_ntu)                        AS avg_turbidity,
    max(turbidity_ntu)                        AS max_turbidity,
    avg(ph)                                   AS avg_ph,
    avg(conductivity_us_cm)                   AS avg_conductivity,
    count(*) FILTER (WHERE all_params_ok)     AS compliant_samples,
    count(*) FILTER (WHERE NOT chlorine_ok)   AS chlorine_violations,
    count(*) FILTER (WHERE NOT turbidity_ok)  AS turbidity_violations,
    count(*) FILTER (WHERE NOT ph_ok)         AS ph_violations
FROM dw.fact_water_quality
GROUP BY bucket, point_sk, dma_sk, area_sk
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_quality_1h',
    start_offset => INTERVAL '3 days',
    end_offset   => INTERVAL '1 hour',
    schedule_interval => INTERVAL '10 minutes',
    if_not_exists => TRUE);

-- มอนิเตอร์ความหน่วง: ตอนนี้ pipeline ตามหลังของจริงอยู่เท่าไร
CREATE MATERIALIZED VIEW IF NOT EXISTS stg.cagg_ingest_lag_1m
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 minute', event_ts) AS bucket,
    count(*)                                   AS rows_staged,
    avg(lag_seconds)                           AS avg_lag_seconds,
    max(lag_seconds)                           AS max_lag_seconds,
    count(*) FILTER (WHERE is_late)            AS late_rows,
    count(*) FILTER (WHERE NOT is_valid)       AS invalid_rows,
    avg(dq_score)                              AS avg_dq_score
FROM stg.pump_telemetry
GROUP BY bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy('stg.cagg_ingest_lag_1m',
    start_offset => INTERVAL '2 hours',
    end_offset   => INTERVAL '1 minute',
    schedule_interval => INTERVAL '1 minute',
    if_not_exists => TRUE);
