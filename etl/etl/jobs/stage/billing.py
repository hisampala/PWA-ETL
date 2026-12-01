"""raw -> stg: ปริมาณน้ำจำหน่ายรายชั่วโมงของแต่ละ DMA
"""

from __future__ import annotations

from ...core import db, runlog
from ...core.config import settings
from ...core.logging_setup import get_logger

from ._convert import parse_ts

log = get_logger(__name__)


def stage_dma_billing() -> None:
    """ส่งปริมาณน้ำจำหน่ายของแต่ละ DMA ต่อไปยัง stg

    ข้อมูลนี้มาจากระบบ billing ซึ่งคิดจากผู้ใช้น้ำทั้ง DMA ไม่ใช่จากมาตร AMI ที่สุ่มมา
    จึงเป็นตัวตั้งด้าน "น้ำจำหน่าย" ของ water balance
    """
    job = "stage_dma_billing"
    with runlog.job_run(job) as ctx:
        window_from = runlog.read_window(job, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job, "raw.dma_billing", "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            """
            SELECT raw_id, ingest_ts, topic, payload
              FROM raw.dma_billing
             WHERE ingest_ts > %s AND ingest_ts <= %s
             ORDER BY ingest_ts
            """,
            (window_from, hi),
        )
        ctx.rows_read = len(rows)
        if not rows:
            ctx.watermark_to = hi
            runlog.set_watermark(job, hi)
            return

        prepared: list[tuple] = []
        for row in rows:
            p = row["payload"]
            if not (p.get("billing_id") and p.get("dma_id") and p.get("ts")):
                ctx.rows_rejected += 1
                runlog.dead_letter("raw.dma_billing", row["raw_id"], row["topic"],
                                   "ข้อมูล billing ไม่ครบ", p)
                continue
            prepared.append(
                (
                    p["billing_id"],
                    parse_ts(p["ts"]),
                    str(p["dma_id"]).upper(),
                    float(p.get("billed_m3") or 0),
                    float(p.get("unbilled_authorized_m3") or 0),
                    int(p.get("active_connections") or 0),
                )
            )

        if prepared:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO stg.dma_billing
                        (billing_id, event_ts, dma_code, billed_m3,
                         unbilled_authorized_m3, active_connections)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (billing_id) DO NOTHING
                    """,
                    prepared,
                )
                ctx.rows_written = max(0, cur.rowcount or 0)

        ctx.watermark_to = hi
        runlog.set_watermark(job, hi)


# --------------------------------------------------- เหตุการณ์และใบสั่งงาน
