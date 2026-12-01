"""mart.service_level_daily: ระดับบริการที่ผู้ใช้น้ำได้รับ (แรงดัน น้ำไม่ไหล)
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# mart.service_level_daily — ระดับบริการที่ผู้ใช้น้ำรู้สึกได้
# ---------------------------------------------------------------------------
SERVICE_LEVEL_SQL = """
WITH hourly AS (
    SELECT h.date_sk, h.dma_sk, h.area_sk,
           count(*)                                   AS hours_covered,
           sum(h.pressure_samples)                    AS pressure_samples,
           sum(h.pressure_ok_samples)                 AS pressure_ok_samples,
           avg(h.avg_pressure_bar)                    AS avg_pressure_bar,
           min(h.min_pressure_bar)                    AS min_pressure_bar,
           max(h.avg_pressure_bar)                    AS max_pressure_bar,
           -- ชั่วโมงที่ถือว่า "จ่ายน้ำได้ตามเกณฑ์" คือชั่วโมงที่แรงดันผ่านเกณฑ์เกินร้อยละ 90 ของเวลา
           count(*) FILTER (
               WHERE h.pressure_samples > 0
                 AND h.pressure_ok_samples::float / h.pressure_samples >= 0.9
           )                                          AS good_hours
      FROM dw.fact_dma_hourly h
     WHERE h.hour_ts >= %(lo)s
     GROUP BY h.date_sk, h.dma_sk, h.area_sk
), interruptions AS (
    SELECT dw.date_sk_at(ep.started_at) AS date_sk,
           ep.dma_sk,
           count(*)                     AS interruption_count,
           sum(COALESCE(ep.duration_seconds,
                        EXTRACT(EPOCH FROM (now() - ep.started_at))) / 3600.0
               * ep.connections_affected) AS connection_hours_lost,
           count(*) FILTER (WHERE ep.affects_service) AS service_alarm_count
      FROM dw.fact_alarm_episode ep
     WHERE ep.started_at >= %(lo)s AND ep.affects_service
     GROUP BY 1, 2
), reservoir AS (
    SELECT r.date_sk, r.dma_sk,
           min(r.pct_full)         AS min_pct_full,
           min(r.hours_of_storage) AS min_hours_storage
      FROM dw.fact_reservoir r
     WHERE r.event_ts >= %(lo)s AND r.dma_sk IS NOT NULL
     GROUP BY 1, 2
)
INSERT INTO mart.service_level_daily (
    date_sk, full_date, dma_code, area_code, connection_count,
    pressure_samples, pressure_ok_samples, pressure_compliance_pct,
    avg_pressure_bar, min_pressure_bar, max_pressure_bar, service_min_pressure_bar,
    low_pressure_minutes, supply_hours, continuity_pct, interruption_count,
    connection_hours_lost, reservoir_min_pct_full, reservoir_min_hours_storage,
    service_alarm_count, service_band, built_at)
SELECT
    h.date_sk, dd.full_date, dma.dma_code, a.area_code, dma.connection_count,
    h.pressure_samples, h.pressure_ok_samples,
    round((100.0 * h.pressure_ok_samples / NULLIF(h.pressure_samples, 0))::numeric, 2),
    round(h.avg_pressure_bar::numeric, 2),
    round(h.min_pressure_bar::numeric, 2),
    round(h.max_pressure_bar::numeric, 2),
    dma.service_min_pressure_bar,
    -- นาทีที่แรงดันต่ำกว่าเกณฑ์ ประเมินจากสัดส่วนตัวอย่างที่ไม่ผ่านคูณเวลาที่มีข้อมูล
    round(((1 - h.pressure_ok_samples::float / NULLIF(h.pressure_samples, 0))
           * h.hours_covered * 60)::numeric, 1),
    h.good_hours,
    round((100.0 * h.good_hours / NULLIF(h.hours_covered, 0))::numeric, 2),
    COALESCE(i.interruption_count, 0),
    round(COALESCE(i.connection_hours_lost, 0)::numeric, 1),
    round(r.min_pct_full::numeric, 1),
    round(r.min_hours_storage::numeric, 2),
    COALESCE(i.service_alarm_count, 0),
    CASE
        WHEN h.pressure_samples = 0                                              THEN 'NO_DATA'
        WHEN h.pressure_ok_samples::float / h.pressure_samples >= 0.99           THEN 'EXCELLENT'
        WHEN h.pressure_ok_samples::float / h.pressure_samples >= 0.95           THEN 'GOOD'
        WHEN h.pressure_ok_samples::float / h.pressure_samples >= 0.85           THEN 'MARGINAL'
        ELSE 'POOR'
    END,
    now()
  FROM hourly h
  JOIN dw.dim_date dd        ON dd.date_sk = h.date_sk
  JOIN dw.dim_dma dma        ON dma.dma_sk = h.dma_sk
  JOIN dw.dim_service_area a ON a.area_sk  = h.area_sk
  LEFT JOIN interruptions i  ON i.date_sk = h.date_sk AND i.dma_sk = h.dma_sk
  LEFT JOIN reservoir r      ON r.date_sk = h.date_sk AND r.dma_sk = h.dma_sk
ON CONFLICT (date_sk, dma_code) DO UPDATE SET
    pressure_samples            = EXCLUDED.pressure_samples,
    pressure_ok_samples         = EXCLUDED.pressure_ok_samples,
    pressure_compliance_pct     = EXCLUDED.pressure_compliance_pct,
    avg_pressure_bar            = EXCLUDED.avg_pressure_bar,
    min_pressure_bar            = EXCLUDED.min_pressure_bar,
    max_pressure_bar            = EXCLUDED.max_pressure_bar,
    low_pressure_minutes        = EXCLUDED.low_pressure_minutes,
    supply_hours                = EXCLUDED.supply_hours,
    continuity_pct              = EXCLUDED.continuity_pct,
    interruption_count          = EXCLUDED.interruption_count,
    connection_hours_lost       = EXCLUDED.connection_hours_lost,
    reservoir_min_pct_full      = EXCLUDED.reservoir_min_pct_full,
    reservoir_min_hours_storage = EXCLUDED.reservoir_min_hours_storage,
    service_alarm_count         = EXCLUDED.service_alarm_count,
    service_band                = EXCLUDED.service_band,
    built_at                    = now()
"""
