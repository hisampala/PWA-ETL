"""mart พลังงาน: kWh ต่อน้ำจำหน่ายเทียบเกณฑ์
"""

from __future__ import annotations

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
