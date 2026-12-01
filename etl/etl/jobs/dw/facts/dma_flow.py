"""fact_dma_flow: น้ำเข้า DMA แรงดันบริการ และการตรวจท่อเมนแตกด้วย 3 sigma
"""

from __future__ import annotations

from ....core import db, runlog

from ._common import batch_window, finish

# ---------------------------------------------------------------------------
# fact_dma_flow — น้ำเข้า DMA และแรงดันบริการ
# ---------------------------------------------------------------------------
# การตรวจ FLOW_SURGE_3SIGMA ที่นี่คือกลไกจับท่อเมนแตกแบบอัตโนมัติ
# ท่อแตกทำให้น้ำเข้า DMA พุ่งขึ้นผิดปกติพร้อมกับแรงดันที่ตกลง สองสัญญาณนี้เกิดคู่กันเสมอ
FACT_DMA_FLOW_SQL = """
WITH new_rows AS (
    SELECT msg_id, event_ts, dma_code
      FROM stg.dma_flow
     WHERE loaded_at > %(watermark)s AND loaded_at <= %(hi)s AND is_valid
),
bounds AS (
    SELECT min(event_ts) - INTERVAL '6 minutes' AS lo, max(event_ts) AS hi FROM new_rows
),
context AS (
    SELECT s.*,
           lag(s.event_ts)                           OVER w_order AS prev_ts,
           -- เหตุผลของการใช้ sum กับ sum ของกำลังสองแทน stddev_samp
           -- และเหตุผลที่ต้อง cast เป็น numeric อยู่ที่ FACT_PUMP_SQL
           -- วัดบน 84,262 แถว: stddev_samp 4,577/2,937 ms, numeric 1,599/2,013 ms
           count(s.inlet_flow_m3h)                   OVER w_base AS flow_n,
           sum(s.inlet_flow_m3h::numeric)            OVER w_base AS flow_sum,
           sum((s.inlet_flow_m3h::numeric) ^ 2)      OVER w_base AS flow_sumsq,
           count(s.zone_pressure_bar)                OVER w_base AS pressure_n,
           sum(s.zone_pressure_bar::numeric)         OVER w_base AS pressure_sum,
           sum((s.zone_pressure_bar::numeric) ^ 2)   OVER w_base AS pressure_sumsq
      FROM stg.dma_flow s, bounds b
     WHERE s.is_valid AND s.event_ts >= b.lo AND s.event_ts <= b.hi
       -- พื้นล่างแบบคงที่จาก watermark ต้องมีคู่กับ b.lo ซึ่งเป็นค่าที่คำนวณตอนรัน
       -- PostgreSQL ตัด chunk ล่วงหน้าจากค่าคงที่ได้ แต่จาก b.lo ไม่ได้ (อยู่ใน Join Filter)
       -- ถ้าไม่มีบรรทัดนี้ chunk ของ stg ที่บีบอัดแล้วจะถูกคลายทีละ segment ทุกรอบ
       -- วัดเมื่อ 2026-11-28: 42 ms กลายเป็น 8 นาทีขึ้นไป (ดู etl/sql/020)
       -- 2 ชั่วโมงกว้างพอเสมอ เพราะ b.lo = min(event_ts ของ batch) - 5 นาที
       -- และ batch คือแถวที่ loaded_at เพิ่งเกิน watermark จึงห่างกันแค่ lag ไม่กี่วินาที
       AND s.event_ts >= %(watermark)s - INTERVAL '2 hours'
       AND s.dma_code IN (SELECT dma_code FROM new_rows)
    WINDOW w_order AS (PARTITION BY s.dma_code ORDER BY s.event_ts),
           w_base  AS (PARTITION BY s.dma_code ORDER BY s.event_ts
                       ROWS BETWEEN 120 PRECEDING AND 1 PRECEDING)
),
stats AS (
    SELECT c.*,
           (c.flow_sum / NULLIF(c.flow_n, 0))::double precision         AS flow_base,
           (c.pressure_sum / NULLIF(c.pressure_n, 0))::double precision AS pressure_base,
           sqrt(GREATEST(0, (c.flow_sumsq - c.flow_sum ^ 2 / NULLIF(c.flow_n, 0))
                            / NULLIF(c.flow_n - 1, 0)))::double precision     AS flow_sd,
           sqrt(GREATEST(0, (c.pressure_sumsq - c.pressure_sum ^ 2 / NULLIF(c.pressure_n, 0))
                            / NULLIF(c.pressure_n - 1, 0)))::double precision AS pressure_sd
      FROM context c
),
joined AS (
    SELECT c.*,
           dma.dma_sk, dma.area_sk, dma.service_min_pressure_bar, dma.service_max_pressure_bar,
           LEAST(GREATEST(COALESCE(EXTRACT(EPOCH FROM (c.event_ts - c.prev_ts)), 2.0), 0.5), 120.0) AS dt_seconds
      FROM stats c
      JOIN new_rows n   ON n.msg_id = c.msg_id AND n.event_ts = c.event_ts
      JOIN dw.dim_dma dma ON dma.dma_code = c.dma_code
),
final AS (
    SELECT j.*,
           COALESCE(j.inlet_flow_m3h, 0) * j.dt_seconds / 3600.0 AS volume_m3,
           j.zone_pressure_bar - j.service_min_pressure_bar      AS pressure_margin_bar,
           array_remove(ARRAY[
               CASE WHEN j.zone_pressure_bar < j.service_min_pressure_bar
                    THEN 'PRESSURE_BELOW_SERVICE' END,
               CASE WHEN j.zone_pressure_bar > j.service_max_pressure_bar
                    THEN 'PRESSURE_ABOVE_LIMIT' END,
               CASE WHEN j.flow_sd > 0.5 AND j.inlet_flow_m3h > j.flow_base + 3 * j.flow_sd
                    THEN 'FLOW_SURGE_3SIGMA' END,
               CASE WHEN j.pressure_sd > 0.02
                     AND j.zone_pressure_bar < j.pressure_base - 3 * j.pressure_sd
                    THEN 'PRESSURE_DROP_3SIGMA' END,
               CASE WHEN j.dq_score < 0.6 THEN 'LOW_DATA_QUALITY' END
           ], NULL) AS anomaly_reasons
      FROM joined j
)
INSERT INTO dw.fact_dma_flow (
    event_ts, dma_sk, area_sk, date_sk, shift_sk, inlet_flow_m3h, inlet_total_m3,
    dt_seconds, volume_m3, zone_pressure_bar, min_pressure_bar, is_pressure_ok,
    pressure_margin_bar, is_anomaly, anomaly_reasons, dq_score, msg_id)
SELECT
    f.event_ts, f.dma_sk, f.area_sk,
    dw.date_sk_at(f.event_ts), dw.shift_sk_at(f.event_ts),
    f.inlet_flow_m3h, f.inlet_total_m3, f.dt_seconds, f.volume_m3,
    f.zone_pressure_bar, f.min_pressure_bar,
    COALESCE(f.zone_pressure_bar >= f.service_min_pressure_bar, TRUE),
    f.pressure_margin_bar,
    cardinality(f.anomaly_reasons) > 0,
    f.anomaly_reasons,
    f.dq_score,
    f.msg_id::uuid
FROM final f
ON CONFLICT (dma_sk, event_ts, msg_id) DO UPDATE SET
    inlet_flow_m3h      = EXCLUDED.inlet_flow_m3h,
    dt_seconds          = EXCLUDED.dt_seconds,
    volume_m3           = EXCLUDED.volume_m3,
    zone_pressure_bar   = EXCLUDED.zone_pressure_bar,
    is_pressure_ok      = EXCLUDED.is_pressure_ok,
    pressure_margin_bar = EXCLUDED.pressure_margin_bar,
    is_anomaly          = EXCLUDED.is_anomaly,
    anomaly_reasons     = EXCLUDED.anomaly_reasons,
    dq_score            = EXCLUDED.dq_score
"""


def load_fact_dma_flow() -> None:
    job = "load_fact_dma_flow"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=5)
        ctx.watermark_from = watermark
        hi, read = batch_window(job, "stg.dma_flow", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_DMA_FLOW_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        finish(ctx, job, hi, read, written)
