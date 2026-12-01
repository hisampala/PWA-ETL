"""fact_meter_reading_hourly: ข้อมูลฝั่งผู้ใช้น้ำจากมาตรวัด AMI
"""

from __future__ import annotations

from ....core import db, runlog

from ._common import batch_window, finish

# ---------------------------------------------------------------------------
# fact_meter_reading_hourly — ข้อมูลฝั่งผู้ใช้น้ำ
# ---------------------------------------------------------------------------
# flag ที่มาตรรายงานมาเองถูกเก็บไว้ แต่ ETL ตรวจซ้ำด้วยเกณฑ์ของตัวเองด้วย
# เพราะมาตรต่างรุ่นตีความ "ไหลต่อเนื่อง" ไม่เหมือนกัน warehouse ต้องมีนิยามเดียว
FACT_METER_SQL = """
WITH new_rows AS (
    SELECT s.* FROM stg.ami_reading s
     WHERE s.loaded_at > %(watermark)s AND s.loaded_at <= %(hi)s AND s.is_valid
),
-- รอบอ่านมาตรอาจสั้นกว่าหนึ่งชั่วโมง จึงต้องยุบหลายค่าอ่านให้เป็นหนึ่งแถวต่อชั่วโมงก่อน
-- ถ้าไม่ยุบ ON CONFLICT จะชนกันเองเพราะ primary key คือ (meter_sk, hour_ts)
flags AS (
    SELECT n.meter_code,
           time_bucket(INTERVAL '1 hour', n.event_ts) AS hour_ts,
           array_agg(DISTINCT fl) AS meter_flags
      FROM new_rows n, unnest(n.meter_flags) AS fl
     GROUP BY 1, 2
),
hourly AS (
    SELECT m.meter_sk, m.dma_sk, m.area_sk,
           n.meter_code,
           time_bucket(INTERVAL '1 hour', n.event_ts)              AS hour_ts,
           -- ตัวเลขหน้ามาตรเป็นค่าสะสม จึงเอาค่าอ่านล่าสุดของชั่วโมงนั้น
           (array_agg(n.index_m3 ORDER BY n.event_ts DESC))[1]      AS index_m3,
           sum(n.consumption_m3)                                    AS consumption_m3,
           -- flow_lph จากอุปกรณ์เป็นอัตราต่อชั่วโมงอยู่แล้ว เฉลี่ยได้ตรง ๆ
           avg(n.flow_lph)                                          AS flow_lph,
           min(n.battery_pct)                                       AS battery_pct,
           bool_or('CONTINUOUS_FLOW' = ANY(n.meter_flags))          AS continuous_flow,
           bool_or('REVERSE_FLOW' = ANY(n.meter_flags))             AS reverse_flow
      FROM new_rows n
      JOIN dw.dim_customer_meter m ON m.meter_code = n.meter_code
     GROUP BY m.meter_sk, m.dma_sk, m.area_sk, n.meter_code, 5
),
scored AS (
    SELECT h.*,
           avg(h.consumption_m3) OVER (
               PARTITION BY h.meter_sk ORDER BY h.hour_ts
               ROWS BETWEEN 24 PRECEDING AND 1 PRECEDING) AS avg_prev
      FROM hourly h
)
INSERT INTO dw.fact_meter_reading_hourly (
    hour_ts, meter_sk, dma_sk, area_sk, date_sk, index_m3, consumption_m3, flow_lph,
    battery_pct, is_continuous_flow, is_zero_consumption, is_reverse_flow, is_spike, meter_flags)
SELECT
    s.hour_ts, s.meter_sk, s.dma_sk, s.area_sk, dw.date_sk_at(s.hour_ts),
    s.index_m3, s.consumption_m3, s.flow_lph, s.battery_pct,
    s.continuous_flow,
    COALESCE(s.consumption_m3, 0) <= 0.0001 AND NOT s.reverse_flow,
    COALESCE(s.consumption_m3, 0) < 0 OR s.reverse_flow,
    -- ใช้น้ำพุ่งเกิน 4 เท่าของค่าเฉลี่ย 24 ชั่วโมงก่อนหน้า ถือว่าผิดปกติ
    s.avg_prev IS NOT NULL AND s.avg_prev > 0.001 AND s.consumption_m3 > s.avg_prev * 4,
    COALESCE(f.meter_flags, ARRAY[]::text[])
FROM scored s
LEFT JOIN flags f ON f.meter_code = s.meter_code AND f.hour_ts = s.hour_ts
ON CONFLICT (meter_sk, hour_ts) DO UPDATE SET
    index_m3            = EXCLUDED.index_m3,
    consumption_m3      = EXCLUDED.consumption_m3,
    flow_lph            = EXCLUDED.flow_lph,
    battery_pct         = EXCLUDED.battery_pct,
    is_continuous_flow  = EXCLUDED.is_continuous_flow,
    is_zero_consumption = EXCLUDED.is_zero_consumption,
    is_reverse_flow     = EXCLUDED.is_reverse_flow,
    is_spike            = EXCLUDED.is_spike,
    meter_flags         = EXCLUDED.meter_flags
"""


def load_fact_meter_readings() -> None:
    job = "load_fact_meter_readings"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=60)
        ctx.watermark_from = watermark
        hi, read = batch_window(job, "stg.ami_reading", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_METER_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        finish(ctx, job, hi, read, written)
