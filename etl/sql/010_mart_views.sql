-- 010: view สำหรับเสิร์ฟข้อมูลเรียลไทม์ Grafana เรียกจากตรงนี้โดยตรง

-- หนึ่งแถวต่อหนึ่งเครื่องสูบปัจจุบัน พร้อมค่าอ่านล่าสุดและสถานะการสื่อสาร
CREATE OR REPLACE VIEW mart.v_pump_live AS
SELECT
    d.device_code,
    d.device_name,
    s.station_code,
    s.station_name,
    dma.dma_code,
    dma.dma_name,
    a.area_code,
    a.area_name,
    d.criticality,
    d.model,
    d.rated_power_kw,
    d.rated_flow_m3h,
    f.event_ts,
    EXTRACT(EPOCH FROM (now() - f.event_ts))      AS data_age_seconds,
    CASE
        WHEN f.event_ts IS NULL                          THEN 'OFFLINE'
        WHEN now() - f.event_ts > INTERVAL '120 seconds' THEN 'STALE'
        ELSE 'LIVE'
    END                                            AS comm_state,
    COALESCE(f.status, 'UNKNOWN')                  AS status,
    COALESCE(al.alarm_code, 'NONE')                AS alarm_code,
    al.alarm_name,
    COALESCE(al.severity, 'NONE')                  AS severity,
    al.recommended_action,
    f.suction_bar,
    f.discharge_bar,
    f.head_bar,
    f.flow_m3h,
    f.motor_temp_c,
    f.current_amp,
    f.voltage_v,
    f.power_kw,
    f.vibration_mms,
    f.rpm,
    f.runtime_hours,
    f.efficiency_pct,
    f.specific_energy_kwh_m3,
    f.health_index,
    f.temp_margin_c,
    f.vib_margin_mms,
    f.is_running,
    f.is_anomaly,
    f.anomaly_reasons,
    f.dq_score,
    d.temp_alarm_c,
    d.vib_alarm_mms,
    d.current_warn_a,
    dma.connection_count
FROM dw.dim_device d
JOIN dw.dim_service_area a   ON a.area_sk    = d.area_sk
LEFT JOIN dw.dim_station s   ON s.station_sk = d.station_sk
LEFT JOIN dw.dim_dma dma     ON dma.dma_sk   = d.dma_sk
LEFT JOIN LATERAL (
    SELECT ft.*
    FROM dw.fact_pump_telemetry ft
    WHERE ft.device_sk = d.device_sk
      AND ft.event_ts > now() - INTERVAL '6 hours'
    ORDER BY ft.event_ts DESC
    LIMIT 1
) f ON TRUE
LEFT JOIN dw.dim_alarm al ON al.alarm_sk = f.alarm_sk
WHERE d.is_current;

-- สถานะปัจจุบันของแต่ละ DMA: น้ำเข้าโซน แรงดัน ระดับน้ำในถัง และคุณภาพน้ำ
CREATE OR REPLACE VIEW mart.v_dma_live AS
SELECT
    dma.dma_code,
    dma.dma_name,
    a.area_code,
    a.area_name,
    dma.customer_profile,
    dma.connection_count,
    dma.population_served,
    dma.mains_length_km,
    dma.service_min_pressure_bar,
    dma.nrw_target_pct,
    fl.event_ts,
    EXTRACT(EPOCH FROM (now() - fl.event_ts))  AS data_age_seconds,
    CASE
        WHEN fl.event_ts IS NULL                         THEN 'OFFLINE'
        WHEN now() - fl.event_ts > INTERVAL '120 seconds' THEN 'STALE'
        ELSE 'LIVE'
    END                                         AS comm_state,
    fl.inlet_flow_m3h,
    fl.zone_pressure_bar,
    fl.min_pressure_bar,
    fl.is_pressure_ok,
    fl.pressure_margin_bar,
    fl.anomaly_reasons,
    res.pct_full                                AS reservoir_pct_full,
    res.level_m                                 AS reservoir_level_m,
    res.hours_of_storage                        AS reservoir_hours_of_storage,
    res.is_low                                  AS reservoir_is_low,
    wq.chlorine_mg_l,
    wq.turbidity_ntu,
    wq.ph,
    wq.all_params_ok                            AS quality_ok,
    wq.violation_codes                          AS quality_violations,
    pumps.pumps_running,
    pumps.pumps_total,
    pumps.total_power_kw,
    -- NRW ของวันล่าสุดที่คำนวณไว้แล้ว ใช้แสดงคู่กับค่าสด
    nrw.nrw_pct                                 AS last_nrw_pct,
    nrw.ili                                     AS last_ili,
    nrw.full_date                               AS nrw_as_of
FROM dw.dim_dma dma
JOIN dw.dim_service_area a ON a.area_sk = dma.area_sk
LEFT JOIN LATERAL (
    SELECT f.* FROM dw.fact_dma_flow f
    WHERE f.dma_sk = dma.dma_sk AND f.event_ts > now() - INTERVAL '6 hours'
    ORDER BY f.event_ts DESC LIMIT 1
) fl ON TRUE
LEFT JOIN LATERAL (
    SELECT r.* FROM dw.fact_reservoir r
    WHERE r.dma_sk = dma.dma_sk AND r.event_ts > now() - INTERVAL '6 hours'
    ORDER BY r.event_ts DESC LIMIT 1
) res ON TRUE
LEFT JOIN LATERAL (
    SELECT q.* FROM dw.fact_water_quality q
    JOIN dw.dim_sample_point sp ON sp.point_sk = q.point_sk
    WHERE q.dma_sk = dma.dma_sk
      AND sp.point_type = 'FAR_POINT'
      AND q.event_ts > now() - INTERVAL '6 hours'
    ORDER BY q.event_ts DESC LIMIT 1
) wq ON TRUE
LEFT JOIN LATERAL (
    SELECT count(*) FILTER (WHERE p.is_running) AS pumps_running,
           count(*)                             AS pumps_total,
           round(sum(p.power_kw)::numeric, 2)   AS total_power_kw
    FROM mart.v_pump_live p
    WHERE p.dma_code = dma.dma_code
) pumps ON TRUE
LEFT JOIN LATERAL (
    SELECT n.nrw_pct, n.ili, n.full_date FROM mart.nrw_daily n
    WHERE n.dma_code = dma.dma_code
    ORDER BY n.full_date DESC LIMIT 1
) nrw ON TRUE;

-- สรุป KPI ระดับเขตจ่ายน้ำ คำนวณใหม่ทุกครั้งที่ dashboard refresh
CREATE OR REPLACE VIEW mart.v_area_live_kpi AS
SELECT
    area_code,
    area_name,
    count(*)                                              AS dma_count,
    sum(connection_count)                                 AS connections,
    count(*) FILTER (WHERE comm_state = 'LIVE')           AS dma_live,
    count(*) FILTER (WHERE comm_state <> 'LIVE')          AS dma_offline,
    count(*) FILTER (WHERE NOT COALESCE(is_pressure_ok, TRUE)) AS dma_low_pressure,
    count(*) FILTER (WHERE NOT COALESCE(quality_ok, TRUE))     AS dma_quality_issue,
    count(*) FILTER (WHERE COALESCE(reservoir_is_low, FALSE))  AS dma_reservoir_low,
    round(sum(inlet_flow_m3h)::numeric, 1)                AS total_inflow_m3h,
    round(avg(zone_pressure_bar)::numeric, 2)             AS avg_pressure_bar,
    round(min(zone_pressure_bar)::numeric, 2)             AS min_pressure_bar,
    round(avg(chlorine_mg_l)::numeric, 2)                 AS avg_chlorine_mg_l,
    round(min(chlorine_mg_l)::numeric, 2)                 AS min_chlorine_mg_l,
    round(max(turbidity_ntu)::numeric, 2)                 AS max_turbidity_ntu,
    round(avg(reservoir_pct_full)::numeric, 1)            AS avg_reservoir_pct,
    round(min(reservoir_hours_of_storage)::numeric, 1)    AS min_hours_storage,
    sum(pumps_running)                                    AS pumps_running,
    sum(pumps_total)                                      AS pumps_total,
    round(sum(total_power_kw)::numeric, 2)                AS total_power_kw,
    round(avg(last_nrw_pct)::numeric, 1)                  AS avg_nrw_pct
FROM mart.v_dma_live
GROUP BY area_code, area_name;

-- alarm ที่ยังไม่ถูกเคลียร์ ครอบทุกชนิดสินทรัพย์ ไม่ใช่แค่เครื่องสูบ
CREATE OR REPLACE VIEW mart.v_alarm_active AS
SELECT
    e.episode_id,
    e.asset_kind,
    e.asset_code,
    dma.dma_code,
    dma.dma_name,
    a.area_code,
    al.alarm_code,
    al.alarm_name,
    al.severity,
    al.category,
    al.failure_mode,
    al.recommended_action,
    e.started_at,
    EXTRACT(EPOCH FROM (now() - e.started_at)) / 60.0 AS open_minutes,
    e.is_downtime,
    e.affects_service,
    e.connections_affected,
    e.peak_temp_c,
    e.peak_vib_mms,
    e.peak_current_amp,
    e.sample_count
FROM dw.fact_alarm_episode e
JOIN dw.dim_service_area a ON a.area_sk = e.area_sk
LEFT JOIN dw.dim_dma dma   ON dma.dma_sk = e.dma_sk
JOIN dw.dim_alarm al       ON al.alarm_sk = e.alarm_sk
WHERE e.is_open
ORDER BY
    CASE al.severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 ELSE 2 END,
    e.affects_service DESC,
    e.started_at;

-- ความผิดปกติที่ ETL ตรวจพบ เรียงใหม่สุดก่อน รวมทั้งฝั่งเครื่องสูบและฝั่งโซนจ่ายน้ำ
CREATE OR REPLACE VIEW mart.v_anomaly_recent AS
SELECT
    f.event_ts,
    'PUMP'                   AS asset_kind,
    d.device_code            AS asset_code,
    dma.dma_code,
    a.area_code,
    f.status,
    al.alarm_code,
    f.anomaly_reasons,
    f.motor_temp_c           AS metric_1,
    f.vibration_mms          AS metric_2,
    f.flow_m3h               AS metric_3,
    f.health_index
FROM dw.fact_pump_telemetry f
JOIN dw.dim_device d        ON d.device_sk = f.device_sk
JOIN dw.dim_service_area a  ON a.area_sk   = f.area_sk
LEFT JOIN dw.dim_dma dma    ON dma.dma_sk  = f.dma_sk
JOIN dw.dim_alarm al        ON al.alarm_sk = f.alarm_sk
WHERE f.is_anomaly AND f.event_ts > now() - INTERVAL '24 hours'
UNION ALL
SELECT
    f.event_ts,
    'DMA'                    AS asset_kind,
    dma.dma_code             AS asset_code,
    dma.dma_code,
    a.area_code,
    NULL                     AS status,
    NULL                     AS alarm_code,
    f.anomaly_reasons,
    f.zone_pressure_bar      AS metric_1,
    f.inlet_flow_m3h         AS metric_2,
    f.pressure_margin_bar    AS metric_3,
    NULL                     AS health_index
FROM dw.fact_dma_flow f
JOIN dw.dim_service_area a ON a.area_sk = f.area_sk
JOIN dw.dim_dma dma        ON dma.dma_sk = f.dma_sk
WHERE f.is_anomaly AND f.event_ts > now() - INTERVAL '24 hours'
ORDER BY event_ts DESC;

-- มอนิเตอร์ pipeline: จำนวนแถวแต่ละชั้น และงานที่ยังค้างรอประมวลผล
CREATE OR REPLACE VIEW mart.v_pipeline_health AS
WITH landed AS (
    SELECT count(*) AS n FROM raw.pump_telemetry WHERE ingest_ts > now() - INTERVAL '5 minutes'
), staged AS (
    SELECT count(*) AS n,
           avg(lag_seconds) AS avg_lag,
           max(lag_seconds) AS max_lag,
           count(*) FILTER (WHERE NOT is_valid) AS invalid,
           count(*) FILTER (WHERE is_late)      AS late
    FROM stg.pump_telemetry WHERE event_ts > now() - INTERVAL '5 minutes'
), warehoused AS (
    SELECT count(*) AS n FROM dw.fact_pump_telemetry WHERE event_ts > now() - INTERVAL '5 minutes'
), dma_rows AS (
    SELECT count(*) AS n FROM dw.fact_dma_flow WHERE event_ts > now() - INTERVAL '5 minutes'
), quality_rows AS (
    SELECT count(*) AS n FROM dw.fact_water_quality WHERE event_ts > now() - INTERVAL '5 minutes'
), backlog AS (
    SELECT count(*) AS n FROM raw.pump_telemetry r
    WHERE r.ingest_ts > COALESCE(
        (SELECT last_value FROM ops.watermark WHERE job_name = 'stage_pump_telemetry'), '-infinity')
)
SELECT
    landed.n                          AS rows_landed_5m,
    staged.n                          AS rows_staged_5m,
    warehoused.n                      AS rows_warehoused_5m,
    dma_rows.n                        AS dma_rows_5m,
    quality_rows.n                    AS quality_rows_5m,
    staged.invalid                    AS invalid_rows_5m,
    staged.late                       AS late_rows_5m,
    backlog.n                         AS raw_backlog_rows,
    round(staged.avg_lag::numeric, 2) AS avg_lag_seconds,
    round(staged.max_lag::numeric, 2) AS max_lag_seconds,
    (SELECT count(*) FROM ops.dead_letter WHERE created_at > now() - INTERVAL '1 hour') AS dead_letter_1h
FROM landed, staged, warehoused, dma_rows, quality_rows, backlog;

CREATE OR REPLACE VIEW mart.v_etl_job_status AS
SELECT DISTINCT ON (job_name)
    job_name,
    status,
    started_at,
    finished_at,
    duration_ms,
    rows_read,
    rows_written,
    rows_rejected,
    EXTRACT(EPOCH FROM (now() - started_at)) AS seconds_since_start,
    error_message,
    metrics
FROM ops.etl_run
ORDER BY job_name, started_at DESC;

-- แนวโน้มระดับนาที พร้อมชื่อที่อ่านง่าย ใช้กับ time series ใน Grafana
CREATE OR REPLACE VIEW mart.v_pump_trend_1m AS
SELECT
    c.bucket            AS event_ts,
    d.device_code,
    s.station_code,
    dma.dma_code,
    a.area_code,
    c.sample_count,
    c.avg_suction_bar,
    c.avg_discharge_bar,
    c.avg_flow_m3h,
    c.volume_m3,
    c.avg_temp_c,
    c.max_temp_c,
    c.avg_current_amp,
    c.avg_power_kw,
    c.energy_kwh,
    c.avg_vib_mms,
    c.max_vib_mms,
    c.avg_efficiency_pct,
    c.avg_specific_energy,
    c.avg_health_index,
    c.running_samples,
    c.anomaly_samples
FROM dw.cagg_pump_1m c
JOIN dw.dim_device d        ON d.device_sk  = c.device_sk
JOIN dw.dim_service_area a  ON a.area_sk    = c.area_sk
LEFT JOIN dw.dim_station s  ON s.station_sk = c.station_sk
LEFT JOIN dw.dim_dma dma    ON dma.dma_sk   = c.dma_sk;

CREATE OR REPLACE VIEW mart.v_pump_trend_1h AS
SELECT
    c.bucket            AS event_ts,
    d.device_code,
    dma.dma_code,
    a.area_code,
    c.sample_count,
    c.avg_flow_m3h,
    c.volume_m3,
    c.avg_temp_c,
    c.max_temp_c,
    c.avg_current_amp,
    c.avg_power_kw,
    c.energy_kwh,
    c.avg_vib_mms,
    c.max_vib_mms,
    c.avg_efficiency_pct,
    c.avg_specific_energy,
    c.avg_health_index,
    c.running_samples,
    c.anomaly_samples
FROM dw.cagg_pump_1h c
JOIN dw.dim_device d       ON d.device_sk = c.device_sk
JOIN dw.dim_service_area a ON a.area_sk   = c.area_sk
LEFT JOIN dw.dim_dma dma   ON dma.dma_sk  = c.dma_sk;

CREATE OR REPLACE VIEW mart.v_dma_trend_1m AS
SELECT
    c.bucket            AS event_ts,
    dma.dma_code,
    dma.dma_name,
    a.area_code,
    dma.service_min_pressure_bar,
    c.sample_count,
    c.avg_flow_m3h,
    c.min_flow_m3h,
    c.max_flow_m3h,
    c.volume_m3,
    c.avg_pressure_bar,
    c.min_pressure_bar,
    c.pressure_ok_samples,
    c.anomaly_samples,
    round((100.0 * c.pressure_ok_samples / NULLIF(c.sample_count, 0))::numeric, 1) AS pressure_ok_pct
FROM dw.cagg_dma_flow_1m c
JOIN dw.dim_dma dma        ON dma.dma_sk = c.dma_sk
JOIN dw.dim_service_area a ON a.area_sk  = c.area_sk;

CREATE OR REPLACE VIEW mart.v_dma_trend_1h AS
SELECT
    c.bucket            AS event_ts,
    dma.dma_code,
    dma.dma_name,
    a.area_code,
    dma.connection_count,
    dma.legit_night_use_l_conn_h,
    c.sample_count,
    c.avg_flow_m3h,
    c.min_flow_m3h,
    c.volume_m3,
    c.avg_pressure_bar,
    c.min_pressure_bar,
    -- flow ต่ำสุดในชั่วโมงนั้น หักการใช้น้ำกลางคืนที่ถือว่าปกติ = ประมาณน้ำรั่ว
    c.min_flow_m3h - (dma.connection_count * dma.legit_night_use_l_conn_h / 1000.0) AS net_night_flow_m3h
FROM dw.cagg_dma_flow_1h c
JOIN dw.dim_dma dma        ON dma.dma_sk = c.dma_sk
JOIN dw.dim_service_area a ON a.area_sk  = c.area_sk;

CREATE OR REPLACE VIEW mart.v_quality_trend_1h AS
SELECT
    c.bucket            AS event_ts,
    sp.point_code,
    sp.point_name,
    sp.point_type,
    sp.distance_from_station_km,
    dma.dma_code,
    a.area_code,
    c.sample_count,
    c.avg_chlorine,
    c.min_chlorine,
    c.avg_turbidity,
    c.max_turbidity,
    c.avg_ph,
    c.avg_conductivity,
    round((100.0 * c.compliant_samples / NULLIF(c.sample_count, 0))::numeric, 1) AS compliance_pct,
    c.chlorine_violations,
    c.turbidity_violations,
    c.ph_violations
FROM dw.cagg_quality_1h c
JOIN dw.dim_sample_point sp ON sp.point_sk = c.point_sk
JOIN dw.dim_service_area a  ON a.area_sk   = c.area_sk
LEFT JOIN dw.dim_dma dma    ON dma.dma_sk  = c.dma_sk;
