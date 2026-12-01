"""mart ความน่าเชื่อถือ: MTBF / MTTR ของเครื่องสูบ
"""

from __future__ import annotations

RELIABILITY_SQL = """
-- รวมตาม device_code ด้วยเหตุผลเดียวกับ DEVICE_HEALTH_SQL
-- (dim_device เป็น SCD Type 2 ดูคำอธิบายที่ DEVICE_HEALTH_SQL)
WITH failures AS (
    SELECT to_char(ep.started_at, 'YYYY-MM') AS year_month, dv.device_code,
           count(*) FILTER (WHERE ep.is_downtime) AS failure_count,
           sum(CASE WHEN ep.is_downtime
                    THEN COALESCE(ep.duration_seconds,
                         EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0
                    ELSE 0 END) AS downtime_minutes
      FROM dw.fact_alarm_episode ep
      JOIN dw.dim_device dv ON dv.device_sk = ep.device_sk
     WHERE ep.started_at >= date_trunc('month', now()) - INTERVAL '2 months'
       AND ep.asset_kind = 'PUMP' AND ep.device_sk IS NOT NULL
     GROUP BY 1, 2
), uptime AS (
    -- ใช้ sum(dt_seconds) ไม่ใช่ count(*) คูณคาบคงที่
    --
    -- dt_seconds คือช่วงเวลาที่แถวนั้นแทนจริง นับจากค่าวัดก่อนหน้า (ดู facts.py)
    -- ถ้าใช้ count(*) * 2.0 เท่ากับสมมติว่าทุกแถวห่างกัน 2 วินาทีเสมอ
    -- ซึ่งผิดทันทีที่คาบส่งข้อมูลเปลี่ยน หรือมีช่วงที่ข้อมูลขาด
    --
    -- อ่านจาก cagg รายชั่วโมง เพราะหน้าต่าง 2 เดือนบน fact ดิบคือหลายสิบล้านแถว
    -- (ดู etl/sql/019_pump_hourly_rollup_cagg.sql)
    SELECT to_char(c.bucket, 'YYYY-MM') AS year_month, dv.device_code,
           sum(c.running_seconds) / 60.0 AS uptime_minutes
      FROM dw.cagg_pump_1h_roll c
      JOIN dw.dim_device dv ON dv.device_sk = c.device_sk
     WHERE c.bucket >= date_trunc('month', now()) - INTERVAL '2 months'
     GROUP BY 1, 2
), wo AS (
    SELECT to_char(w.opened_at, 'YYYY-MM') AS year_month, dv.device_code,
           count(*) AS wo_count, sum(COALESCE(w.total_cost_thb, 0)) AS cost
      FROM dw.fact_work_order w
      JOIN dw.dim_device dv ON dv.device_sk = w.device_sk
     WHERE w.opened_at >= date_trunc('month', now()) - INTERVAL '2 months'
       AND w.device_sk IS NOT NULL
     GROUP BY 1, 2
)
INSERT INTO mart.reliability_monthly (
    year_month, area_code, device_code, criticality, failure_count,
    downtime_minutes, uptime_minutes, mtbf_hours, mttr_hours,
    availability_pct, wo_count, maintenance_cost_thb, built_at)
SELECT
    COALESCE(f.year_month, u.year_month, w.year_month),
    a.area_code, COALESCE(u.device_code, f.device_code, w.device_code), d.criticality,
    COALESCE(f.failure_count, 0),
    round(COALESCE(f.downtime_minutes, 0)::numeric, 2),
    round(COALESCE(u.uptime_minutes, 0)::numeric, 2),
    round((COALESCE(u.uptime_minutes, 0) / 60.0 / NULLIF(f.failure_count, 0))::numeric, 2),
    round((COALESCE(f.downtime_minutes, 0) / 60.0 / NULLIF(f.failure_count, 0))::numeric, 2),
    round((100.0 * COALESCE(u.uptime_minutes, 0)
          / NULLIF(COALESCE(u.uptime_minutes, 0) + COALESCE(f.downtime_minutes, 0), 0))::numeric, 2),
    COALESCE(w.wo_count, 0),
    round(COALESCE(w.cost, 0)::numeric, 2),
    now()
  FROM uptime u
  FULL JOIN failures f ON f.device_code = u.device_code AND f.year_month = u.year_month
  FULL JOIN wo w       ON w.device_code = COALESCE(u.device_code, f.device_code)
                      AND w.year_month = COALESCE(u.year_month, f.year_month)
  JOIN dw.dim_device d       ON d.device_code = COALESCE(u.device_code, f.device_code, w.device_code)
                            AND d.is_current
  JOIN dw.dim_service_area a ON a.area_sk   = d.area_sk
ON CONFLICT (year_month, device_code) DO UPDATE SET
    failure_count        = EXCLUDED.failure_count,
    downtime_minutes     = EXCLUDED.downtime_minutes,
    uptime_minutes       = EXCLUDED.uptime_minutes,
    mtbf_hours           = EXCLUDED.mtbf_hours,
    mttr_hours           = EXCLUDED.mttr_hours,
    availability_pct     = EXCLUDED.availability_pct,
    wo_count             = EXCLUDED.wo_count,
    maintenance_cost_thb = EXCLUDED.maintenance_cost_thb,
    built_at             = now()
"""
