"""fact รายชั่วโมง: พลังงานของเครื่องสูบ และ water balance ของ DMA
"""

from __future__ import annotations

from ....core import db, runlog

# ---------------------------------------------------------------------------
# fact รายชั่วโมง: พลังงาน และ water balance ของ DMA
# ---------------------------------------------------------------------------
ENERGY_HOURLY_SQL = """
INSERT INTO dw.fact_energy_hourly (
    hour_ts, device_sk, station_sk, dma_sk, area_sk, date_sk, shift_sk,
    energy_kwh, energy_cost_thb, volume_m3, specific_energy_kwh_m3,
    running_seconds, avg_power_kw, avg_efficiency_pct)
-- อ่านจาก continuous aggregate ราย 5 นาที ไม่ใช่ fact ดิบ
-- fact ดิบของหน้าต่าง 5 ชั่วโมงคือ ~1,970,000 แถว (4,817 ms)
-- cagg เดียวกันคือ ~12,000 แถว เหตุผลเต็มอยู่ใน etl/sql/016_pump_energy_cagg.sql
--
-- avg คิดจากผลรวมหารจำนวน ไม่ใช่เฉลี่ยของเฉลี่ย จึงได้ค่าเท่ากับ avg() บนข้อมูลดิบ
-- แม้บาง bucket มีจำนวนตัวอย่างไม่เท่ากันหรือมีค่า NULL
SELECT
    time_bucket(INTERVAL '1 hour', c.bucket) AS hour_ts,
    c.device_sk, max(c.station_sk), max(c.dma_sk), max(c.area_sk),
    dw.date_sk_at(time_bucket(INTERVAL '1 hour', c.bucket)),
    dw.shift_sk_at(time_bucket(INTERVAL '1 hour', c.bucket)),
    sum(c.energy_kwh),
    sum(c.energy_kwh) * max(a.energy_tariff_thb_kwh),
    sum(c.volume_m3),
    CASE WHEN sum(c.volume_m3) > 0.01 THEN sum(c.energy_kwh) / sum(c.volume_m3) END,
    COALESCE(round(sum(c.running_seconds))::bigint, 0),
    sum(c.power_sum) / NULLIF(sum(c.power_n), 0),
    sum(c.eff_sum)   / NULLIF(sum(c.eff_n), 0)
  FROM dw.cagg_pump_5m c
  JOIN dw.dim_service_area a ON a.area_sk = c.area_sk
 WHERE c.bucket >= %(lo)s AND c.bucket < %(hi)s
 GROUP BY 1, 2
ON CONFLICT (device_sk, hour_ts) DO UPDATE SET
    energy_kwh             = EXCLUDED.energy_kwh,
    energy_cost_thb        = EXCLUDED.energy_cost_thb,
    volume_m3              = EXCLUDED.volume_m3,
    specific_energy_kwh_m3 = EXCLUDED.specific_energy_kwh_m3,
    running_seconds        = EXCLUDED.running_seconds,
    avg_power_kw           = EXCLUDED.avg_power_kw,
    avg_efficiency_pct     = EXCLUDED.avg_efficiency_pct
"""

# water balance รายชั่วโมงต่อ DMA
#   ด้านน้ำเข้า   : ปริมาตรจากมาตรวัดน้ำที่ทางเข้า DMA
#   ด้านน้ำจำหน่าย: ปริมาณที่ระบบ billing รายงาน
#   ส่วนต่าง      : น้ำสูญเสีย ซึ่งจะถูกแยกเป็น apparent/real ในชั้น mart
DMA_HOURLY_SQL = """
INSERT INTO dw.fact_dma_hourly (
    hour_ts, dma_sk, area_sk, date_sk, shift_sk, system_input_m3, billed_m3,
    unbilled_authorized_m3, ami_metered_m3, water_loss_m3, nrw_m3,
    avg_pressure_bar, min_pressure_bar, pressure_ok_samples, pressure_samples,
    energy_kwh, covered_seconds, min_flow_m3h, avg_flow_m3h)
-- อ่านจาก continuous aggregate ราย 5 นาที ไม่ใช่ fact ดิบ (665,194 แถว · 761 ms)
-- เหตุผลเต็มอยู่ใน etl/sql/017_dma_inlet_cagg.sql
WITH inlet AS (
    SELECT time_bucket(INTERVAL '1 hour', c.bucket) AS hour_ts,
           c.dma_sk, c.area_sk,
           sum(c.volume_m3)                            AS system_input_m3,
           sum(c.covered_seconds)                      AS covered_seconds,
           sum(c.pressure_sum) / NULLIF(sum(c.pressure_n), 0) AS avg_pressure_bar,
           min(c.min_pressure_bar)                     AS min_pressure_bar,
           sum(c.pressure_ok_samples)                  AS pressure_ok_samples,
           sum(c.pressure_samples)                     AS pressure_samples,
           min(c.min_flow_m3h)                         AS min_flow_m3h,
           sum(c.flow_sum) / NULLIF(sum(c.flow_n), 0)  AS avg_flow_m3h
      FROM dw.cagg_dma_inlet_5m c
     WHERE c.bucket >= %(lo)s AND c.bucket < %(hi)s
     GROUP BY 1, 2, 3
), billing AS (
    SELECT time_bucket(INTERVAL '1 hour', b.event_ts) AS hour_ts,
           dma.dma_sk,
           sum(b.billed_m3)              AS billed_m3,
           sum(b.unbilled_authorized_m3) AS unbilled_authorized_m3
      FROM stg.dma_billing b
      JOIN dw.dim_dma dma ON dma.dma_code = b.dma_code
     WHERE b.event_ts >= %(lo)s AND b.event_ts < %(hi)s
     GROUP BY 1, 2
), ami AS (
    SELECT m.hour_ts, m.dma_sk, sum(m.consumption_m3) AS ami_metered_m3
      FROM dw.fact_meter_reading_hourly m
     WHERE m.hour_ts >= %(lo)s AND m.hour_ts < %(hi)s
     GROUP BY 1, 2
), energy AS (
    SELECT e.hour_ts, e.dma_sk, sum(e.energy_kwh) AS energy_kwh
      FROM dw.fact_energy_hourly e
     WHERE e.hour_ts >= %(lo)s AND e.hour_ts < %(hi)s AND e.dma_sk IS NOT NULL
     GROUP BY 1, 2
)
SELECT
    i.hour_ts, i.dma_sk, i.area_sk, dw.date_sk_at(i.hour_ts), dw.shift_sk_at(i.hour_ts),
    i.system_input_m3,
    COALESCE(b.billed_m3, 0),
    COALESCE(b.unbilled_authorized_m3, 0),
    COALESCE(a.ami_metered_m3, 0),
    i.system_input_m3 - COALESCE(b.billed_m3, 0) - COALESCE(b.unbilled_authorized_m3, 0),
    i.system_input_m3 - COALESCE(b.billed_m3, 0),
    i.avg_pressure_bar, i.min_pressure_bar, i.pressure_ok_samples, i.pressure_samples,
    COALESCE(en.energy_kwh, 0),
    COALESCE(i.covered_seconds, 0),
    i.min_flow_m3h, i.avg_flow_m3h
  FROM inlet i
  LEFT JOIN billing b ON b.hour_ts = i.hour_ts AND b.dma_sk = i.dma_sk
  LEFT JOIN ami a     ON a.hour_ts = i.hour_ts AND a.dma_sk = i.dma_sk
  LEFT JOIN energy en ON en.hour_ts = i.hour_ts AND en.dma_sk = i.dma_sk
ON CONFLICT (dma_sk, hour_ts) DO UPDATE SET
    system_input_m3        = EXCLUDED.system_input_m3,
    billed_m3              = EXCLUDED.billed_m3,
    unbilled_authorized_m3 = EXCLUDED.unbilled_authorized_m3,
    ami_metered_m3         = EXCLUDED.ami_metered_m3,
    water_loss_m3          = EXCLUDED.water_loss_m3,
    nrw_m3                 = EXCLUDED.nrw_m3,
    avg_pressure_bar       = EXCLUDED.avg_pressure_bar,
    min_pressure_bar       = EXCLUDED.min_pressure_bar,
    pressure_ok_samples    = EXCLUDED.pressure_ok_samples,
    pressure_samples       = EXCLUDED.pressure_samples,
    energy_kwh             = EXCLUDED.energy_kwh,
    covered_seconds        = EXCLUDED.covered_seconds,
    min_flow_m3h           = EXCLUDED.min_flow_m3h,
    avg_flow_m3h           = EXCLUDED.avg_flow_m3h
"""


def load_hourly_facts() -> None:
    """สร้าง fact สรุปรายชั่วโมงของไม่กี่ชั่วโมงล่าสุดใหม่

    เลือกสร้างทับทั้งช่วงแทนการเขียนต่อท้าย เพราะถ้าข้อมูลมาช้าแล้วตกลงในชั่วโมง
    ที่สรุปไปแล้ว ตัวเลขจะยังถูกต้อง สำคัญมากกับ water balance เพราะข้อมูล billing
    และข้อมูลมาตรวัดน้ำผู้ใช้มาช้ากว่าข้อมูลมาตรวัดน้ำเข้า DMA เสมอ
    """
    job = "load_hourly_facts"
    with runlog.job_run(job) as ctx:
        row = db.fetch_one(
            """
            SELECT date_trunc('hour', now() - INTERVAL '4 hours') AS lo,
                   date_trunc('hour', now()) + INTERVAL '1 hour'  AS hi
            """
        )
        params = {"lo": row["lo"], "hi": row["hi"]}
        ctx.watermark_from, ctx.watermark_to = row["lo"], row["hi"]

        with db.transaction() as conn:
            energy = conn.execute(ENERGY_HOURLY_SQL, params).rowcount or 0
            # ต้องรันหลัง energy เพราะ water balance ดึง energy_kwh ต่อ DMA จากตารางนั้น
            dma_rows = conn.execute(DMA_HOURLY_SQL, params).rowcount or 0

        ctx.add_metric("energy_rows", energy)
        ctx.add_metric("dma_hourly_rows", dma_rows)
        ctx.rows_written = energy + dma_rows
