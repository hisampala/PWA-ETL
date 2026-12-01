"""fact_reservoir: ระดับน้ำในถังเก็บน้ำใสและความมั่นคงของการจ่ายน้ำ
"""

from __future__ import annotations

from ....core import db, runlog

from ._common import batch_window, finish

# ---------------------------------------------------------------------------
# fact_reservoir — ความมั่นคงของการจ่ายน้ำ
# ---------------------------------------------------------------------------
FACT_RESERVOIR_SQL = """
WITH new_rows AS (
    SELECT s.* FROM stg.reservoir s
     WHERE s.loaded_at > %(watermark)s AND s.loaded_at <= %(hi)s AND s.is_valid
)
INSERT INTO dw.fact_reservoir (
    event_ts, station_sk, dma_sk, area_sk, date_sk, level_m, volume_m3, pct_full,
    inflow_m3h, outflow_m3h, net_m3h, hours_of_storage, is_low, msg_id)
SELECT
    n.event_ts, st.station_sk, st.dma_sk, st.area_sk, dw.date_sk_at(n.event_ts),
    n.level_m, n.volume_m3, n.pct_full, n.inflow_m3h, n.outflow_m3h,
    COALESCE(n.inflow_m3h, 0) - COALESCE(n.outflow_m3h, 0),
    -- ชั่วโมงที่จ่ายน้ำได้ถ้าน้ำต้นทางหยุดมา เป็นตัวเลขที่ศูนย์ควบคุมใช้ตัดสินใจ
    CASE WHEN COALESCE(n.outflow_m3h, 0) > 1 THEN n.volume_m3 / n.outflow_m3h END,
    COALESCE(n.pct_full, 100) < 20,
    n.msg_id::uuid
FROM new_rows n
JOIN dw.dim_station st ON st.reservoir_code = n.reservoir_code
ON CONFLICT (station_sk, event_ts, msg_id) DO UPDATE SET
    level_m          = EXCLUDED.level_m,
    volume_m3        = EXCLUDED.volume_m3,
    pct_full         = EXCLUDED.pct_full,
    inflow_m3h       = EXCLUDED.inflow_m3h,
    outflow_m3h      = EXCLUDED.outflow_m3h,
    net_m3h          = EXCLUDED.net_m3h,
    hours_of_storage = EXCLUDED.hours_of_storage,
    is_low           = EXCLUDED.is_low
"""


def load_fact_reservoir() -> None:
    job = "load_fact_reservoir"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=10)
        ctx.watermark_from = watermark
        hi, read = batch_window(job, "stg.reservoir", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_RESERVOIR_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        finish(ctx, job, hi, read, written)
