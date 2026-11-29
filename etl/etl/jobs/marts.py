"""dw -> mart: ตารางสรุปสำหรับฝ่ายธุรกิจและฝ่ายปฏิบัติการ

mart ถูกสร้างทับใหม่ทั้งช่วงแบบ rolling window ไม่ใช่เขียนต่อท้าย
ข้อมูลที่มาช้าและ dimension ที่ถูกแก้ไขจึงไปถึง dashboard เสมอ
สำคัญมากกับงานประปา เพราะข้อมูล billing และข้อมูลมาตรวัดน้ำผู้ใช้มาช้ากว่าข้อมูลมาตรวัดน้ำเข้า DMA

ไฟล์นี้เก็บ mart ที่รูปงานเป็นการ group ข้อมูล ส่วน mart ที่ต้องใช้แบบจำลอง
(หาความชันของแนวโน้ม จัดลำดับความเสี่ยง ประเมินผลตอบแทน) อยู่ที่ `insights.py`
"""

from __future__ import annotations

from datetime import date, timedelta

from .. import db, runlog
from ..config import settings
from ..logging_setup import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# mart.nrw_daily — น้ำสูญเสียตามโครงสร้าง water balance ของ IWA
# ---------------------------------------------------------------------------
# สองตัวเลขที่ต้องแยกให้ชัด เพราะวิธีแก้ต่างกันคนละเรื่อง:
#   น้ำสูญเสียทางธุรกิจ (apparent loss) = น้ำที่ผู้ใช้น้ำใช้จริงแต่เก็บเงินไม่ได้ (มาตรอ่านต่ำ, ใช้น้ำไม่ผ่านมาตร)
#                   แก้ด้วยการเปลี่ยนมาตรและตรวจการลักใช้น้ำ
#   น้ำสูญเสียทางกายภาพ     = น้ำรั่วออกจากเส้นท่อจริง แก้ด้วยการซ่อมท่อและคุมแรงดัน
#
# น้ำสูญเสียทางธุรกิจ (apparent loss) ประเมินจากความคลาดเคลื่อนของมาตรที่บันทึกไว้ใน dim_customer_meter
# ไม่ได้ใช้ตัวเลขสมมติ และบวกส่วนการใช้น้ำที่ไม่ได้รับอนุญาตตามอัตราที่ตั้งไว้
NRW_DAILY_SQL = """
WITH hourly AS (
    SELECT h.*,
           EXTRACT(HOUR FROM h.hour_ts AT TIME ZONE %(tz)s) AS local_hour
      FROM dw.fact_dma_hourly h
     WHERE h.hour_ts >= %(lo)s
       -- ตัดชั่วโมงที่ยังไม่จบออก เพราะข้อมูล billing มาเป็นรอบและตามหลังข้อมูลมาตรวัดน้ำเข้า DMA
       -- ถ้าเอาชั่วโมงปัจจุบันมาคิด NRW จะดูสูงเกินจริงตลอด
       -- (ถ้ายังไม่มีชั่วโมงที่จบเลย ตัวเรียกจะส่ง cutoff เป็นอนาคตเพื่อให้ demo เห็นตัวเลขได้)
       AND h.hour_ts < %(hour_cutoff)s
), daily AS (
    SELECT h.date_sk,
           h.dma_sk,
           h.area_sk,
           count(*)                                   AS hour_buckets,
           -- ตัวหารที่ถูกต้องคือเวลาที่มีข้อมูลจริง ไม่ใช่จำนวน bucket
           -- bucket ของชั่วโมงปัจจุบันมีข้อมูลไม่ครบ 3600 วินาที
           sum(h.covered_seconds)                     AS covered_seconds,
           sum(h.system_input_m3)                     AS system_input_m3,
           sum(h.billed_m3)                           AS billed_m3,
           sum(h.unbilled_authorized_m3)              AS unbilled_authorized_m3,
           sum(h.energy_kwh)                          AS energy_kwh,
           avg(h.avg_pressure_bar)                    AS avg_pressure_bar,
           -- Minimum Night Flow: flow ต่ำสุดในช่วงกลางคืนที่คนแทบไม่ใช้น้ำ
           -- ส่วนที่เหลืออยู่ในช่วงนั้นคือน้ำรั่วเกือบทั้งหมด
           min(h.min_flow_m3h) FILTER (
               WHERE h.local_hour >= %(mnf_start)s AND h.local_hour < %(mnf_end)s
           )                                          AS mnf_m3h
      FROM hourly h
     GROUP BY h.date_sk, h.dma_sk, h.area_sk
), meter_error AS (
    -- ความคลาดเคลื่อนเฉลี่ยของมาตรใน DMA นั้น ใช้ประเมินน้ำสูญเสียทางธุรกิจ (apparent loss) จากการวัด
    SELECT m.dma_sk, avg(abs(m.accuracy_error_pct)) AS avg_abs_error_pct
      FROM dw.dim_customer_meter m
     WHERE m.is_active
     GROUP BY m.dma_sk
), enriched AS (
    SELECT d.*,
           dd.full_date,
           dma.dma_code, dma.dma_name, dma.customer_profile, dma.connection_count,
           dma.mains_length_km, dma.service_line_length_km,
           dma.legit_night_use_l_conn_h, dma.nrw_target_pct,
           a.area_code, a.tariff_thb_m3, a.production_cost_thb_m3, a.energy_tariff_thb_kwh,
           COALESCE(me.avg_abs_error_pct, 2.0) AS avg_abs_error_pct
      FROM daily d
      JOIN dw.dim_date dd        ON dd.date_sk = d.date_sk
      JOIN dw.dim_dma dma        ON dma.dma_sk = d.dma_sk
      JOIN dw.dim_service_area a ON a.area_sk  = d.area_sk
      LEFT JOIN meter_error me   ON me.dma_sk  = d.dma_sk
     WHERE d.system_input_m3 > 0
), computed AS (
    SELECT e.*,
           e.system_input_m3 - e.billed_m3 - e.unbilled_authorized_m3 AS water_loss_m3,
           e.system_input_m3 - e.billed_m3                            AS nrw_m3,
           -- น้ำสูญเสียทางธุรกิจ (apparent loss) = ส่วนที่มาตรอ่านต่ำกว่าจริง + ส่วนที่ใช้โดยไม่ได้รับอนุญาต
           e.billed_m3 * (e.avg_abs_error_pct / 100.0)
             + e.system_input_m3 * %(unauthorized_pct)s / 100.0       AS apparent_loss_m3,
           e.connection_count * e.legit_night_use_l_conn_h / 1000.0   AS legit_night_use_m3h,
           CASE WHEN e.system_input_m3 > 0 THEN e.energy_kwh / e.system_input_m3 END
                                                                       AS specific_energy_kwh_m3
      FROM enriched e
), final AS (
    SELECT c.*,
           GREATEST(0, c.water_loss_m3 - c.apparent_loss_m3)          AS real_loss_m3,
           100.0 * c.nrw_m3 / NULLIF(c.system_input_m3, 0)            AS nrw_pct,
           -- ตัวคูณแปลงค่าของช่วงที่มีข้อมูล ให้เป็นอัตราต่อวันเต็ม 86400 วินาที
           -- ต้องมีข้อมูลอย่างน้อย 15 นาที ถึงจะปรับเป็นอัตราต่อวันได้อย่างมีความหมาย
           -- น้อยกว่านั้นตัวคูณจะใหญ่มากและทำให้ CARL กับ ILI เพี้ยนไปหลายสิบเท่า
           CASE WHEN c.covered_seconds >= 900 THEN 86400.0 / c.covered_seconds END AS day_scale,
           -- ถ้ายังไม่มีข้อมูลในช่วงกลางคืน ให้เป็น NULL ไม่ใช่ 0
           -- เพราะ 0 หมายถึง "วัดแล้วไม่มีน้ำรั่ว" ซึ่งคนละเรื่องกับ "ยังไม่ได้วัด"
           CASE WHEN c.mnf_m3h IS NULL THEN NULL
                ELSE GREATEST(0, c.mnf_m3h - c.legit_night_use_m3h) END AS net_night_flow_m3h
      FROM computed c
)
INSERT INTO mart.nrw_daily (
    date_sk, full_date, dma_code, dma_name, area_code, customer_profile,
    connection_count, mains_length_km, system_input_m3, billed_m3,
    unbilled_authorized_m3, water_loss_m3, apparent_loss_m3, real_loss_m3, nrw_m3, nrw_pct,
    real_loss_l_conn_day, real_loss_m3_km_day, uarl_l_day, carl_l_day, ili,
    mnf_m3h, legit_night_use_m3h, net_night_flow_m3h, leakage_from_mnf_m3_day,
    avg_pressure_bar, energy_kwh, specific_energy_kwh_m3, energy_lost_kwh,
    water_value_lost_thb, energy_cost_lost_thb, total_loss_cost_thb,
    nrw_target_pct, vs_target_pp, performance_band, built_at)
SELECT
    f.date_sk, f.full_date, f.dma_code, f.dma_name, f.area_code, f.customer_profile,
    f.connection_count,
    round(f.mains_length_km::numeric, 2),
    round(f.system_input_m3::numeric, 2),
    round(f.billed_m3::numeric, 2),
    round(f.unbilled_authorized_m3::numeric, 2),
    round(f.water_loss_m3::numeric, 2),
    round(f.apparent_loss_m3::numeric, 2),
    round(f.real_loss_m3::numeric, 2),
    round(f.nrw_m3::numeric, 2),
    round(f.nrw_pct::numeric, 2),
    -- ตัวชี้วัดที่เทียบระหว่าง DMA ได้ ต้องปรับให้เป็นวันเต็มก่อน
    -- ไม่อย่างนั้นวันที่ข้อมูลยังไม่ครบ 24 ชั่วโมงจะดูดีเกินจริง
    round((f.real_loss_m3 * 1000.0 * f.day_scale
           / NULLIF(f.connection_count, 0))::numeric, 2),
    round((f.real_loss_m3 * f.day_scale
           / NULLIF(f.mains_length_km, 0))::numeric, 3),
    round(dw.uarl_l_day(f.mains_length_km, f.connection_count,
                        f.service_line_length_km, dw.bar_to_m(f.avg_pressure_bar))::numeric, 1),
    round((f.real_loss_m3 * 1000.0 * f.day_scale)::numeric, 1),
    round((f.real_loss_m3 * 1000.0 * f.day_scale
           / NULLIF(dw.uarl_l_day(f.mains_length_km, f.connection_count,
                    f.service_line_length_km, dw.bar_to_m(f.avg_pressure_bar)), 0))::numeric, 2),
    round(f.mnf_m3h::numeric, 2),
    round(f.legit_night_use_m3h::numeric, 2),
    round(f.net_night_flow_m3h::numeric, 2),
    round((f.net_night_flow_m3h * %(night_day_factor)s)::numeric, 2),
    round(f.avg_pressure_bar::numeric, 2),
    round(f.energy_kwh::numeric, 2),
    round(f.specific_energy_kwh_m3::numeric, 4),
    round((f.specific_energy_kwh_m3 * f.nrw_m3)::numeric, 2),
    round((f.nrw_m3 * f.tariff_thb_m3)::numeric, 2),
    round((f.specific_energy_kwh_m3 * f.nrw_m3 * f.energy_tariff_thb_kwh)::numeric, 2),
    round((f.nrw_m3 * f.production_cost_thb_m3
           + f.specific_energy_kwh_m3 * f.nrw_m3 * f.energy_tariff_thb_kwh)::numeric, 2),
    f.nrw_target_pct,
    round((f.nrw_pct - f.nrw_target_pct)::numeric, 2),
    CASE
        WHEN f.nrw_pct <= %(nrw_good)s       THEN 'GOOD'
        WHEN f.nrw_pct <= %(nrw_acceptable)s THEN 'ACCEPTABLE'
        WHEN f.nrw_pct <= %(nrw_poor)s       THEN 'POOR'
        ELSE 'CRITICAL'
    END,
    now()
FROM final f
ON CONFLICT (date_sk, dma_code) DO UPDATE SET
    system_input_m3         = EXCLUDED.system_input_m3,
    billed_m3               = EXCLUDED.billed_m3,
    unbilled_authorized_m3  = EXCLUDED.unbilled_authorized_m3,
    water_loss_m3           = EXCLUDED.water_loss_m3,
    apparent_loss_m3        = EXCLUDED.apparent_loss_m3,
    real_loss_m3            = EXCLUDED.real_loss_m3,
    nrw_m3                  = EXCLUDED.nrw_m3,
    nrw_pct                 = EXCLUDED.nrw_pct,
    real_loss_l_conn_day    = EXCLUDED.real_loss_l_conn_day,
    real_loss_m3_km_day     = EXCLUDED.real_loss_m3_km_day,
    uarl_l_day              = EXCLUDED.uarl_l_day,
    carl_l_day              = EXCLUDED.carl_l_day,
    ili                     = EXCLUDED.ili,
    mnf_m3h                 = EXCLUDED.mnf_m3h,
    legit_night_use_m3h     = EXCLUDED.legit_night_use_m3h,
    net_night_flow_m3h      = EXCLUDED.net_night_flow_m3h,
    leakage_from_mnf_m3_day = EXCLUDED.leakage_from_mnf_m3_day,
    avg_pressure_bar        = EXCLUDED.avg_pressure_bar,
    energy_kwh              = EXCLUDED.energy_kwh,
    specific_energy_kwh_m3  = EXCLUDED.specific_energy_kwh_m3,
    energy_lost_kwh         = EXCLUDED.energy_lost_kwh,
    water_value_lost_thb    = EXCLUDED.water_value_lost_thb,
    energy_cost_lost_thb    = EXCLUDED.energy_cost_lost_thb,
    total_loss_cost_thb     = EXCLUDED.total_loss_cost_thb,
    nrw_target_pct          = EXCLUDED.nrw_target_pct,
    vs_target_pp            = EXCLUDED.vs_target_pp,
    performance_band        = EXCLUDED.performance_band,
    built_at                = now()
"""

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

# ---------------------------------------------------------------------------
# mart.energy_performance_daily
# ---------------------------------------------------------------------------
# kwh_per_billed_m3 คือตัวเลขที่ผู้บริหารการประปาสนใจจริง ๆ
# มันสูงกว่า specific_energy เพราะพลังงานส่วนหนึ่งถูกใช้สูบน้ำที่รั่วทิ้งไป
ENERGY_PERFORMANCE_SQL = """
-- รวมตาม device_code ด้วยเหตุผลเดียวกับ DEVICE_HEALTH_SQL
-- (dim_device เป็น SCD Type 2 ดูคำอธิบายที่ DEVICE_HEALTH_SQL)
-- ไม่รวม dma_sk ไว้ใน GROUP BY เพราะถ้าอุปกรณ์ย้าย DMA กลางวัน
-- จะได้สองแถวต่อ (date_sk, device_code) อีกแบบหนึ่ง
-- DMA ที่ใช้ปันพลังงานจึงเอาจากเวอร์ชันปัจจุบันของอุปกรณ์
WITH device_daily AS (
    SELECT e.date_sk, dv.device_code,
           sum(e.energy_kwh)      AS energy_kwh,
           sum(e.energy_cost_thb) AS energy_cost_thb,
           sum(e.volume_m3)       AS volume_m3,
           sum(e.running_seconds) AS running_seconds,
           avg(e.avg_efficiency_pct) AS avg_efficiency_pct
      FROM dw.fact_energy_hourly e
      JOIN dw.dim_device dv ON dv.device_sk = e.device_sk
     WHERE e.hour_ts >= %(lo)s
     GROUP BY 1, 2
), dma_daily AS (
    SELECT h.date_sk, h.dma_sk,
           sum(h.billed_m3)       AS billed_m3,
           sum(h.system_input_m3) AS system_input_m3
      FROM dw.fact_dma_hourly h
     WHERE h.hour_ts >= %(lo)s
     GROUP BY 1, 2
)
INSERT INTO mart.energy_performance_daily (
    date_sk, full_date, device_code, station_code, dma_code, area_code,
    energy_kwh, energy_cost_thb, volume_m3, specific_energy_kwh_m3, benchmark_kwh_m3,
    excess_kwh, excess_cost_thb, avg_efficiency_pct, running_hours,
    kwh_per_billed_m3, built_at)
SELECT
    dd0.date_sk, dd.full_date, dd0.device_code, s.station_code, dma.dma_code, a.area_code,
    round(dd0.energy_kwh::numeric, 3),
    round(dd0.energy_cost_thb::numeric, 2),
    round(dd0.volume_m3::numeric, 2),
    round((dd0.energy_kwh / NULLIF(dd0.volume_m3, 0))::numeric, 4),
    %(benchmark)s,
    round(GREATEST(0, dd0.energy_kwh - %(benchmark)s * dd0.volume_m3)::numeric, 3),
    round((GREATEST(0, dd0.energy_kwh - %(benchmark)s * dd0.volume_m3)
           * a.energy_tariff_thb_kwh)::numeric, 2),
    round(dd0.avg_efficiency_pct::numeric, 2),
    round((dd0.running_seconds / 3600.0)::numeric, 2),
    -- ปันพลังงานของเครื่องนี้ด้วยสัดส่วนน้ำจำหน่ายของ DMA ที่มันจ่ายเข้า
    round((dd0.energy_kwh / NULLIF(dd0.volume_m3, 0)
           * NULLIF(md.system_input_m3, 0) / NULLIF(md.billed_m3, 0))::numeric, 4),
    now()
  FROM device_daily dd0
  JOIN dw.dim_device d        ON d.device_code = dd0.device_code AND d.is_current
  JOIN dw.dim_service_area a  ON a.area_sk   = d.area_sk
  LEFT JOIN dw.dim_station s  ON s.station_sk = d.station_sk
  LEFT JOIN dw.dim_dma dma    ON dma.dma_sk  = d.dma_sk
  JOIN dw.dim_date dd         ON dd.date_sk  = dd0.date_sk
  LEFT JOIN dma_daily md      ON md.date_sk = dd0.date_sk AND md.dma_sk = d.dma_sk
ON CONFLICT (date_sk, device_code) DO UPDATE SET
    energy_kwh             = EXCLUDED.energy_kwh,
    energy_cost_thb        = EXCLUDED.energy_cost_thb,
    volume_m3              = EXCLUDED.volume_m3,
    specific_energy_kwh_m3 = EXCLUDED.specific_energy_kwh_m3,
    excess_kwh             = EXCLUDED.excess_kwh,
    excess_cost_thb        = EXCLUDED.excess_cost_thb,
    avg_efficiency_pct     = EXCLUDED.avg_efficiency_pct,
    running_hours          = EXCLUDED.running_hours,
    kwh_per_billed_m3      = EXCLUDED.kwh_per_billed_m3,
    built_at               = now()
"""

# ---------------------------------------------------------------------------
# mart.alarm_pareto และ mart.reliability_monthly
# ---------------------------------------------------------------------------
ALARM_PARETO_SQL = """
WITH base AS (
    SELECT a.area_code,
           al.alarm_code, al.alarm_name, al.severity, al.category, al.asset_kind,
           count(*)                                   AS episode_count,
           sum(COALESCE(ep.duration_seconds,
               EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0) AS total_minutes,
           count(DISTINCT ep.asset_code)              AS affected_assets,
           sum(CASE WHEN ep.is_downtime
                    THEN COALESCE(ep.duration_seconds,
                         EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0
                    ELSE 0 END)                       AS downtime_minutes,
           sum(COALESCE(ep.duration_seconds,
               EXTRACT(EPOCH FROM (now() - ep.started_at))) / 3600.0
               * ep.connections_affected)             AS connection_hours_affected
      FROM dw.fact_alarm_episode ep
      JOIN dw.dim_alarm al        ON al.alarm_sk = ep.alarm_sk
      JOIN dw.dim_service_area a  ON a.area_sk   = ep.area_sk
     WHERE ep.started_at >= now() - make_interval(days => %(window_days)s)
       AND al.alarm_code <> 'NONE'
     GROUP BY 1, 2, 3, 4, 5, 6
), ranked AS (
    SELECT base.*,
           100.0 * total_minutes / NULLIF(sum(total_minutes) OVER (PARTITION BY area_code), 0) AS pct_of_total,
           100.0 * sum(total_minutes) OVER (PARTITION BY area_code ORDER BY total_minutes DESC
                                            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
                 / NULLIF(sum(total_minutes) OVER (PARTITION BY area_code), 0) AS cum_pct,
           row_number() OVER (PARTITION BY area_code ORDER BY total_minutes DESC) AS pareto_rank
      FROM base
)
INSERT INTO mart.alarm_pareto (
    window_days, area_code, alarm_code, alarm_name, severity, category, asset_kind,
    episode_count, total_minutes, avg_minutes, affected_assets, downtime_minutes,
    connection_hours_affected, pct_of_total, cum_pct, pareto_rank, built_at)
SELECT %(window_days)s, area_code, alarm_code, alarm_name, severity, category, asset_kind,
       episode_count,
       round(total_minutes::numeric, 2),
       round((total_minutes / NULLIF(episode_count, 0))::numeric, 2),
       affected_assets,
       round(downtime_minutes::numeric, 2),
       round(connection_hours_affected::numeric, 1),
       round(pct_of_total::numeric, 2),
       round(cum_pct::numeric, 2),
       pareto_rank,
       now()
  FROM ranked
ON CONFLICT (window_days, area_code, alarm_code) DO UPDATE SET
    episode_count             = EXCLUDED.episode_count,
    total_minutes             = EXCLUDED.total_minutes,
    avg_minutes               = EXCLUDED.avg_minutes,
    affected_assets           = EXCLUDED.affected_assets,
    downtime_minutes          = EXCLUDED.downtime_minutes,
    connection_hours_affected = EXCLUDED.connection_hours_affected,
    pct_of_total              = EXCLUDED.pct_of_total,
    cum_pct                   = EXCLUDED.cum_pct,
    pareto_rank               = EXCLUDED.pareto_rank,
    built_at                  = now()
"""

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

# ---------------------------------------------------------------------------
# mart.customer_meter_insight — ความผิดปกติฝั่งผู้ใช้น้ำ
# ---------------------------------------------------------------------------
# ค่าที่มีประโยชน์ที่สุดคือ min_night_flow ของแต่ละมาตร
# บ้านที่ยังมีน้ำไหลตอนตีสองถึงตีสี่แปลว่ามีอะไรรั่วอยู่ในบ้าน ไม่ใช่คนใช้น้ำ
CUSTOMER_METER_SQL = """
WITH recent AS (
    SELECT m.meter_sk, m.dma_sk, m.area_sk,
           count(DISTINCT m.date_sk)                       AS days_observed,
           count(*)                                        AS hours_observed,
           sum(GREATEST(0, m.consumption_m3))              AS total_m3,
           count(*) FILTER (WHERE m.is_continuous_flow)    AS continuous_flow_hours,
           count(*) FILTER (WHERE m.is_zero_consumption)   AS zero_hours,
           count(*) FILTER (WHERE m.is_reverse_flow)       AS reverse_flow_hours,
           count(*) FILTER (WHERE m.is_spike)              AS spike_hours,
           min(m.flow_lph) FILTER (
               WHERE EXTRACT(HOUR FROM m.hour_ts AT TIME ZONE %(tz)s) >= %(mnf_start)s
                 AND EXTRACT(HOUR FROM m.hour_ts AT TIME ZONE %(tz)s) <  %(mnf_end)s
           )                                               AS min_night_flow_lph,
           min(m.battery_pct)                              AS battery_pct
      FROM dw.fact_meter_reading_hourly m
     WHERE m.hour_ts >= now() - INTERVAL '7 days'
     GROUP BY 1, 2, 3
)
INSERT INTO mart.customer_meter_insight (
    meter_code, dma_code, area_code, customer_type, meter_size_mm, days_observed,
    total_m3_7d, avg_m3_day, continuous_flow_hours, zero_hours, reverse_flow_hours,
    spike_hours, min_night_flow_lph, estimated_leak_m3_day, estimated_bill_impact_thb_month,
    battery_pct, issue_code, issue_band, recommended_action, built_at)
SELECT
    cm.meter_code, dma.dma_code, a.area_code, cm.customer_type, cm.meter_size_mm,
    r.days_observed,
    round(r.total_m3::numeric, 3),
    round((r.total_m3 / NULLIF(r.days_observed, 0))::numeric, 3),
    r.continuous_flow_hours, r.zero_hours, r.reverse_flow_hours, r.spike_hours,
    round(r.min_night_flow_lph::numeric, 1),
    -- น้ำที่รั่วในบ้านต่อวัน ประเมินจาก flow ต่ำสุดช่วงกลางคืนคูณ 24 ชั่วโมง
    round((GREATEST(0, r.min_night_flow_lph) * 24 / 1000.0)::numeric, 3),
    round((GREATEST(0, r.min_night_flow_lph) * 24 / 1000.0 * 30 * a.tariff_thb_m3)::numeric, 2),
    round(r.battery_pct::numeric, 1),
    CASE
        WHEN r.reverse_flow_hours > 0                              THEN 'REVERSE_FLOW'
        WHEN COALESCE(r.min_night_flow_lph, 0) > 2
          OR r.continuous_flow_hours > r.hours_observed * 0.5      THEN 'CUSTOMER_SIDE_LEAK'
        WHEN r.zero_hours >= r.hours_observed                      THEN 'NO_CONSUMPTION'
        WHEN COALESCE(r.battery_pct, 100) < 15                     THEN 'METER_BATTERY_LOW'
        ELSE 'OK'
    END,
    CASE
        WHEN r.reverse_flow_hours > 0                              THEN 'HIGH'
        WHEN COALESCE(r.min_night_flow_lph, 0) > 8                 THEN 'HIGH'
        WHEN COALESCE(r.min_night_flow_lph, 0) > 2                 THEN 'MEDIUM'
        WHEN r.zero_hours >= r.hours_observed                      THEN 'MEDIUM'
        WHEN COALESCE(r.battery_pct, 100) < 15                     THEN 'LOW'
        ELSE 'NONE'
    END,
    CASE
        WHEN r.reverse_flow_hours > 0
            THEN 'ตรวจทิศทางการติดตั้งมาตรและวาล์วกันย้อนที่หน้างาน'
        WHEN COALESCE(r.min_night_flow_lph, 0) > 2
          OR r.continuous_flow_hours > r.hours_observed * 0.5
            THEN 'แจ้งผู้ใช้น้ำตรวจท่อและชักโครกในบ้าน มีน้ำไหลตลอดคืน'
        WHEN r.zero_hours >= r.hours_observed
            THEN 'ไม่มีการใช้น้ำเลยตลอด 7 วัน ตรวจสภาพมาตรและสถานะผู้ใช้'
        WHEN COALESCE(r.battery_pct, 100) < 15
            THEN 'วางแผนเปลี่ยนแบตเตอรี่มาตรก่อนขาดการส่งข้อมูล'
        ELSE 'ปกติ'
    END,
    now()
  FROM recent r
  JOIN dw.dim_customer_meter cm ON cm.meter_sk = r.meter_sk
  JOIN dw.dim_service_area a    ON a.area_sk   = r.area_sk
  LEFT JOIN dw.dim_dma dma      ON dma.dma_sk  = r.dma_sk
ON CONFLICT (meter_code) DO UPDATE SET
    days_observed                   = EXCLUDED.days_observed,
    total_m3_7d                     = EXCLUDED.total_m3_7d,
    avg_m3_day                      = EXCLUDED.avg_m3_day,
    continuous_flow_hours           = EXCLUDED.continuous_flow_hours,
    zero_hours                      = EXCLUDED.zero_hours,
    reverse_flow_hours              = EXCLUDED.reverse_flow_hours,
    spike_hours                     = EXCLUDED.spike_hours,
    min_night_flow_lph              = EXCLUDED.min_night_flow_lph,
    estimated_leak_m3_day           = EXCLUDED.estimated_leak_m3_day,
    estimated_bill_impact_thb_month = EXCLUDED.estimated_bill_impact_thb_month,
    battery_pct                     = EXCLUDED.battery_pct,
    issue_code                      = EXCLUDED.issue_code,
    issue_band                      = EXCLUDED.issue_band,
    recommended_action              = EXCLUDED.recommended_action,
    built_at                        = now()
"""


def build_core_marts() -> None:
    """สร้าง mart ส่วนที่ทำด้วย SQL ใหม่ ตามช่วงย้อนหลังที่ตั้งไว้"""
    job = "build_core_marts"
    with runlog.job_run(job) as ctx:
        lo_date = date.today() - timedelta(days=settings.mart_lookback_days)

        # water balance คิดจากชั่วโมงที่จบแล้วเท่านั้น
        # แต่ถ้าระบบเพิ่งเริ่มรันและยังไม่มีชั่วโมงที่จบเลย ให้ยอมใช้ชั่วโมงปัจจุบัน
        # ไม่อย่างนั้น dashboard จะว่างเปล่าไปจนข้ามชั่วโมงแรก
        cutoff_row = db.fetch_one(
            """
            SELECT date_trunc('hour', now())                  AS complete_cutoff,
                   date_trunc('hour', now()) + INTERVAL '1 h' AS fallback_cutoff,
                   (SELECT count(*) FROM dw.fact_dma_hourly
                     WHERE hour_ts < date_trunc('hour', now())) AS complete_hours
            """
        )
        hour_cutoff = (cutoff_row["complete_cutoff"] if cutoff_row["complete_hours"] > 0
                       else cutoff_row["fallback_cutoff"])
        written = 0
        with db.transaction() as conn:
            written += conn.execute(
                NRW_DAILY_SQL,
                {
                    "lo": lo_date,
                    "hour_cutoff": hour_cutoff,
                    "tz": settings.timezone,
                    "mnf_start": settings.mnf_window_start_hour,
                    "mnf_end": settings.mnf_window_end_hour,
                    "night_day_factor": settings.night_day_factor,
                    # สัดส่วนการใช้น้ำที่ไม่ได้รับอนุญาต ใช้ประเมินน้ำสูญเสียทางธุรกิจ (apparent loss)
                    "unauthorized_pct": 0.5,
                    "nrw_good": settings.nrw_good_pct,
                    "nrw_acceptable": settings.nrw_acceptable_pct,
                    "nrw_poor": settings.nrw_poor_pct,
                },
            ).rowcount or 0
            written += conn.execute(SERVICE_LEVEL_SQL, {"lo": lo_date}).rowcount or 0
            written += conn.execute(WATER_QUALITY_SQL, {"lo": lo_date}).rowcount or 0
            written += conn.execute(DEVICE_HEALTH_SQL, {"lo": lo_date}).rowcount or 0
            conn.execute(DEVICE_HEALTH_TREND_SQL, {"lo_date": lo_date})
            written += conn.execute(
                ENERGY_PERFORMANCE_SQL,
                {"lo": lo_date, "benchmark": settings.energy_benchmark_kwh_m3},
            ).rowcount or 0
            for window_days in (7, 30):
                written += conn.execute(ALARM_PARETO_SQL, {"window_days": window_days}).rowcount or 0
            written += conn.execute(RELIABILITY_SQL).rowcount or 0
            written += conn.execute(
                CUSTOMER_METER_SQL,
                {
                    "tz": settings.timezone,
                    "mnf_start": settings.mnf_window_start_hour,
                    "mnf_end": settings.mnf_window_end_hour,
                },
            ).rowcount or 0
        ctx.rows_written = written
        ctx.watermark_from = lo_date
