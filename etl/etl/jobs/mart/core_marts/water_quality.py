"""mart.water_quality_daily: compliance คุณภาพน้ำรายวัน
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# mart.water_quality_daily
# ---------------------------------------------------------------------------
WATER_QUALITY_SQL = """
WITH daily AS (
    SELECT q.date_sk, q.point_sk, q.dma_sk, q.area_sk,
           count(*)                                      AS sample_count,
           avg(q.chlorine_mg_l)                          AS avg_chlorine,
           min(q.chlorine_mg_l)                          AS min_chlorine,
           avg(q.turbidity_ntu)                          AS avg_turbidity,
           max(q.turbidity_ntu)                          AS max_turbidity,
           avg(q.ph)                                     AS avg_ph,
           min(q.ph)                                     AS min_ph,
           max(q.ph)                                     AS max_ph,
           avg(q.conductivity_us_cm)                     AS avg_conductivity,
           count(*) FILTER (WHERE q.chlorine_ok)         AS chlorine_ok_n,
           count(*) FILTER (WHERE q.chlorine_ok IS NOT NULL) AS chlorine_n,
           count(*) FILTER (WHERE q.turbidity_ok)        AS turbidity_ok_n,
           count(*) FILTER (WHERE q.turbidity_ok IS NOT NULL) AS turbidity_n,
           count(*) FILTER (WHERE q.ph_ok)               AS ph_ok_n,
           count(*) FILTER (WHERE q.ph_ok IS NOT NULL)   AS ph_n,
           count(*) FILTER (WHERE q.all_params_ok)       AS all_ok_n,
           count(*) FILTER (WHERE NOT q.all_params_ok)   AS violation_count,
           mode() WITHIN GROUP (ORDER BY v.code)         AS worst_violation
      FROM dw.fact_water_quality q
      LEFT JOIN LATERAL unnest(q.violation_codes) AS v(code) ON TRUE
     WHERE q.event_ts >= %(lo)s
     GROUP BY q.date_sk, q.point_sk, q.dma_sk, q.area_sk
)
INSERT INTO mart.water_quality_daily (
    date_sk, full_date, point_code, point_name, point_type, dma_code, area_code,
    distance_from_station_km, sample_count, avg_chlorine_mg_l, min_chlorine_mg_l,
    avg_turbidity_ntu, max_turbidity_ntu, avg_ph, min_ph, max_ph,
    avg_conductivity_us_cm, chlorine_compliance_pct, turbidity_compliance_pct,
    ph_compliance_pct, overall_compliance_pct, violation_count, worst_violation,
    compliance_band, built_at)
SELECT
    d.date_sk, dd.full_date, sp.point_code, sp.point_name, sp.point_type,
    dma.dma_code, a.area_code, sp.distance_from_station_km,
    d.sample_count,
    round(d.avg_chlorine::numeric, 3),
    round(d.min_chlorine::numeric, 3),
    round(d.avg_turbidity::numeric, 3),
    round(d.max_turbidity::numeric, 3),
    round(d.avg_ph::numeric, 2),
    round(d.min_ph::numeric, 2),
    round(d.max_ph::numeric, 2),
    round(d.avg_conductivity::numeric, 1),
    round((100.0 * d.chlorine_ok_n  / NULLIF(d.chlorine_n, 0))::numeric, 2),
    round((100.0 * d.turbidity_ok_n / NULLIF(d.turbidity_n, 0))::numeric, 2),
    round((100.0 * d.ph_ok_n        / NULLIF(d.ph_n, 0))::numeric, 2),
    round((100.0 * d.all_ok_n       / NULLIF(d.sample_count, 0))::numeric, 2),
    d.violation_count,
    d.worst_violation,
    CASE
        WHEN d.sample_count = 0                                       THEN 'NO_DATA'
        WHEN d.all_ok_n::float / d.sample_count >= 0.99               THEN 'COMPLIANT'
        WHEN d.all_ok_n::float / d.sample_count >= 0.95               THEN 'MINOR_DEVIATION'
        WHEN d.all_ok_n::float / d.sample_count >= 0.80               THEN 'NON_COMPLIANT'
        ELSE 'CRITICAL'
    END,
    now()
  FROM daily d
  JOIN dw.dim_date dd          ON dd.date_sk = d.date_sk
  JOIN dw.dim_sample_point sp  ON sp.point_sk = d.point_sk
  JOIN dw.dim_service_area a   ON a.area_sk   = d.area_sk
  LEFT JOIN dw.dim_dma dma     ON dma.dma_sk  = d.dma_sk
ON CONFLICT (date_sk, point_code) DO UPDATE SET
    sample_count             = EXCLUDED.sample_count,
    avg_chlorine_mg_l        = EXCLUDED.avg_chlorine_mg_l,
    min_chlorine_mg_l        = EXCLUDED.min_chlorine_mg_l,
    avg_turbidity_ntu        = EXCLUDED.avg_turbidity_ntu,
    max_turbidity_ntu        = EXCLUDED.max_turbidity_ntu,
    avg_ph                   = EXCLUDED.avg_ph,
    min_ph                   = EXCLUDED.min_ph,
    max_ph                   = EXCLUDED.max_ph,
    avg_conductivity_us_cm   = EXCLUDED.avg_conductivity_us_cm,
    chlorine_compliance_pct  = EXCLUDED.chlorine_compliance_pct,
    turbidity_compliance_pct = EXCLUDED.turbidity_compliance_pct,
    ph_compliance_pct        = EXCLUDED.ph_compliance_pct,
    overall_compliance_pct   = EXCLUDED.overall_compliance_pct,
    violation_count          = EXCLUDED.violation_count,
    worst_violation          = EXCLUDED.worst_violation,
    compliance_band          = EXCLUDED.compliance_band,
    built_at                 = now()
"""
