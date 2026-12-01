"""mart มาตรวัดน้ำผู้ใช้: ผิดปกติและน้ำสูญเสียทางธุรกิจ
"""

from __future__ import annotations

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
