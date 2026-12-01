"""mart สุขภาพเครื่องสูบ: ค่าปัจจุบันและแนวโน้ม
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# mart.device_health_daily — สุขภาพเครื่องสูบ
# ---------------------------------------------------------------------------
DEVICE_HEALTH_SQL = """
-- รวมตาม device_code ไม่ใช่ตาม device_sk
--
-- dim_device เป็น SCD Type 2 วันที่ข้อมูลหลักของอุปกรณ์เปลี่ยน จะมี device_sk
-- สองตัวที่ device_code เดียวกัน และทั้งสองตัวมีข้อมูลในวันเดียวกัน
-- การ GROUP BY device_sk จึงให้สองแถวต่อ (date_sk, device_code)
-- แล้ว ON CONFLICT (date_sk, device_code) ล้มด้วย
--   CardinalityViolation: ON CONFLICT DO UPDATE command cannot affect row a second time
-- ซึ่งทำให้ build_core_marts ล้มทั้งวัน (พบจริงเมื่อ 2026-11-28)
--
-- ค่าเฉลี่ยคิดจากผลรวมหารจำนวน ไม่ใช่เฉลี่ยของเฉลี่ย เพราะแต่ละเวอร์ชัน
-- มีจำนวนตัวอย่างไม่เท่ากัน และบางค่าเป็น NULL ได้
-- อ่านจาก continuous aggregate รายชั่วโมง ไม่ใช่ fact ดิบ
-- fact ดิบของหน้าต่าง 7 วันคือ 3.6 ล้านแถว (70,378 ms)
-- cagg รายชั่วโมงคือ ~50,400 แถว เหตุผลเต็มอยู่ใน
-- etl/sql/019_pump_hourly_rollup_cagg.sql
WITH tele AS (
    SELECT dw.date_sk_at(c.bucket) AS date_sk, dv.device_code,
           sum(c.sample_count)     AS sample_count,
           sum(c.running_samples)  AS running_samples,
           sum(c.total_seconds)    AS total_seconds,
           sum(c.running_seconds)  AS running_seconds,
           sum(c.health_sum)       AS health_sum,
           sum(c.health_n)         AS health_n,
           min(c.min_health)       AS min_health,
           sum(c.temp_sum)         AS temp_sum,
           sum(c.temp_n)           AS temp_n,
           max(c.max_temp)         AS max_temp,
           sum(c.vib_sum)          AS vib_sum,
           sum(c.vib_n)            AS vib_n,
           max(c.max_vib)          AS max_vib,
           sum(c.eff_sum)          AS eff_sum,
           sum(c.eff_n)            AS eff_n,
           sum(c.volume_m3)        AS volume_m3,
           sum(c.energy_kwh)       AS energy_kwh,
           sum(c.anomaly_samples)  AS anomaly_count
      FROM dw.cagg_pump_1h_roll c
      JOIN dw.dim_device dv ON dv.device_sk = c.device_sk
     WHERE c.bucket >= %(lo)s
     GROUP BY 1, 2
), episodes AS (
    SELECT dw.date_sk_at(ep.started_at) AS date_sk, dv.device_code,
           count(*) AS alarm_count,
           sum(CASE WHEN ep.is_downtime
                    THEN COALESCE(ep.duration_seconds,
                                  EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0
                    ELSE 0 END) AS downtime_minutes
      FROM dw.fact_alarm_episode ep
      JOIN dw.dim_device dv ON dv.device_sk = ep.device_sk
     WHERE ep.started_at >= %(lo)s AND ep.asset_kind = 'PUMP' AND ep.device_sk IS NOT NULL
     GROUP BY 1, 2
)
INSERT INTO mart.device_health_daily (
    date_sk, full_date, device_code, device_name, station_code, dma_code, area_code,
    criticality, sample_count, running_minutes, availability_pct, avg_health_index,
    min_health_index, avg_temp_c, max_temp_c, avg_vib_mms, max_vib_mms,
    avg_efficiency_pct, volume_m3, energy_kwh, specific_energy_kwh_m3,
    alarm_count, downtime_minutes, anomaly_count, built_at)
SELECT
    t.date_sk, dd.full_date, t.device_code, d.device_name, s.station_code,
    dma.dma_code, a.area_code, d.criticality,
    t.sample_count,
    -- เวลาเดินเครื่องคิดจาก dt_seconds จริง ไม่ใช่จำนวนตัวอย่างคูณ 2 วินาที
    -- คาบการส่งจริงไม่คงที่ การคูณ 2 ทำให้ตัวเลขเพี้ยนเมื่อคาบเปลี่ยน
    round((COALESCE(t.running_seconds, 0) / 60.0)::numeric, 2),
    -- ความพร้อมใช้คิดตามเวลา ไม่ใช่ตามสัดส่วนจำนวนตัวอย่าง ด้วยเหตุผลเดียวกัน
    round((100.0 * COALESCE(t.running_seconds, 0) / NULLIF(t.total_seconds, 0))::numeric, 2),
    round((t.health_sum / NULLIF(t.health_n, 0))::numeric, 2),
    round(t.min_health::numeric, 2),
    round((t.temp_sum / NULLIF(t.temp_n, 0))::numeric, 2),
    round(t.max_temp::numeric, 2),
    round((t.vib_sum / NULLIF(t.vib_n, 0))::numeric, 3),
    round(t.max_vib::numeric, 3),
    round((t.eff_sum / NULLIF(t.eff_n, 0))::numeric, 2),
    round(t.volume_m3::numeric, 2),
    round(t.energy_kwh::numeric, 3),
    round((t.energy_kwh / NULLIF(t.volume_m3, 0))::numeric, 4),
    COALESCE(e.alarm_count, 0),
    round(COALESCE(e.downtime_minutes, 0)::numeric, 2),
    t.anomaly_count,
    now()
  FROM tele t
  -- ข้อมูลหลักเอาจากเวอร์ชันปัจจุบันของอุปกรณ์ ไม่ใช่เวอร์ชันที่ติดมากับ fact
  JOIN dw.dim_device d         ON d.device_code = t.device_code AND d.is_current
  JOIN dw.dim_service_area a   ON a.area_sk   = d.area_sk
  LEFT JOIN dw.dim_station s   ON s.station_sk = d.station_sk
  LEFT JOIN dw.dim_dma dma     ON dma.dma_sk  = d.dma_sk
  JOIN dw.dim_date dd          ON dd.date_sk  = t.date_sk
  LEFT JOIN episodes e         ON e.date_sk = t.date_sk AND e.device_code = t.device_code
ON CONFLICT (date_sk, device_code) DO UPDATE SET
    sample_count           = EXCLUDED.sample_count,
    running_minutes        = EXCLUDED.running_minutes,
    availability_pct       = EXCLUDED.availability_pct,
    avg_health_index       = EXCLUDED.avg_health_index,
    min_health_index       = EXCLUDED.min_health_index,
    avg_temp_c             = EXCLUDED.avg_temp_c,
    max_temp_c             = EXCLUDED.max_temp_c,
    avg_vib_mms            = EXCLUDED.avg_vib_mms,
    max_vib_mms            = EXCLUDED.max_vib_mms,
    avg_efficiency_pct     = EXCLUDED.avg_efficiency_pct,
    volume_m3              = EXCLUDED.volume_m3,
    energy_kwh             = EXCLUDED.energy_kwh,
    specific_energy_kwh_m3 = EXCLUDED.specific_energy_kwh_m3,
    alarm_count            = EXCLUDED.alarm_count,
    downtime_minutes       = EXCLUDED.downtime_minutes,
    anomaly_count          = EXCLUDED.anomaly_count,
    built_at               = now()
"""

# ความชันของ health ย้อนหลัง 7 วัน และระดับความเสี่ยง คำนวณหลังจากมีแถวรายวันแล้ว
DEVICE_HEALTH_TREND_SQL = """
WITH trend AS (
    SELECT date_sk, device_code,
           avg_health_index
             - lag(avg_health_index, 7) OVER (PARTITION BY device_code ORDER BY date_sk) AS delta7
      FROM mart.device_health_daily
)
UPDATE mart.device_health_daily m
   SET health_trend_7d = round(t.delta7::numeric, 2),
       risk_score = round(LEAST(100, GREATEST(0,
             (100 - COALESCE(m.avg_health_index, 100)) * 0.55
           + LEAST(25, m.alarm_count * 5) * 0.20
           + LEAST(25, m.downtime_minutes / 6.0) * 0.15
           + GREATEST(0, -COALESCE(t.delta7, 0)) * 0.10))::numeric, 1),
       risk_band = CASE
            WHEN COALESCE(m.avg_health_index, 100) < 40 OR m.downtime_minutes > 120 THEN 'CRITICAL'
            WHEN COALESCE(m.avg_health_index, 100) < 60 OR m.alarm_count >= 4       THEN 'HIGH'
            WHEN COALESCE(m.avg_health_index, 100) < 80 OR m.alarm_count >= 1       THEN 'MEDIUM'
            ELSE 'LOW' END
  FROM trend t
 WHERE m.date_sk = t.date_sk AND m.device_code = t.device_code
   AND m.full_date >= %(lo_date)s
"""
