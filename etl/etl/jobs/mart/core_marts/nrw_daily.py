"""mart.nrw_daily: น้ำสูญเสียตามโครงสร้าง water balance ของ IWA (NRW, ILI, MNF)
"""

from __future__ import annotations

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
