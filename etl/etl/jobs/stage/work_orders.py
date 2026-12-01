"""raw -> stg: ใบสั่งงานซ่อมจาก CMMS
"""

from __future__ import annotations

from ...core import db, runlog
from ...core.config import settings
from ...core.logging_setup import get_logger

from ._convert import norm_code, parse_ts

log = get_logger(__name__)


def stage_work_orders() -> None:
    """ส่งใบสั่งงานซ่อมจาก CMMS ต่อไปยัง stg

    ใบสั่งงานหนึ่งใบถูกส่งหลายครั้งตามสถานะ OPEN -> IN_PROGRESS -> CLOSED
    จึงใช้ upsert บนเลขที่ใบสั่งงานเป็น key
    """
    job = "stage_work_orders"
    with runlog.job_run(job) as ctx:
        window_from = runlog.read_window(job, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job, "raw.work_order", "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            """
            SELECT raw_id, ingest_ts, topic, payload
              FROM raw.work_order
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
            if not (p.get("wo_number") and p.get("asset_id") and p.get("opened_at")):
                ctx.rows_rejected += 1
                runlog.dead_letter("raw.work_order", row["raw_id"], row["topic"],
                                   "ใบสั่งงานไม่ครบ field ที่จำเป็น", p)
                continue
            prepared.append(
                (
                    p["wo_number"],
                    str(p["asset_id"]).upper(),
                    str(p.get("asset_kind") or "PUMP").upper(),
                    norm_code(p.get("dma_id")),
                    p.get("wo_type") or "CORRECTIVE",
                    p.get("priority"),
                    p.get("alarm_code"),
                    parse_ts(p["opened_at"]),
                    parse_ts(p.get("started_at")),
                    parse_ts(p.get("closed_at")),
                    p.get("labor_hours"),
                    p.get("part_cost_thb"),
                    p.get("labor_cost_thb"),
                    p.get("water_saved_m3_day"),
                    p.get("status") or "OPEN",
                )
            )

        if prepared:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO stg.work_order
                        (wo_number, asset_code, asset_kind, dma_code, wo_type, priority,
                         alarm_code, opened_at, started_at, closed_at, labor_hours,
                         part_cost_thb, labor_cost_thb, water_saved_m3_day, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (wo_number) DO UPDATE SET
                        started_at         = COALESCE(EXCLUDED.started_at, stg.work_order.started_at),
                        closed_at          = COALESCE(EXCLUDED.closed_at,  stg.work_order.closed_at),
                        labor_hours        = COALESCE(EXCLUDED.labor_hours, stg.work_order.labor_hours),
                        part_cost_thb      = COALESCE(EXCLUDED.part_cost_thb, stg.work_order.part_cost_thb),
                        labor_cost_thb     = COALESCE(EXCLUDED.labor_cost_thb, stg.work_order.labor_cost_thb),
                        water_saved_m3_day = COALESCE(EXCLUDED.water_saved_m3_day, stg.work_order.water_saved_m3_day),
                        status             = EXCLUDED.status,
                        loaded_at          = now()
                    """,
                    prepared,
                )
                ctx.rows_written = max(0, cur.rowcount or 0)

        ctx.watermark_to = hi
        runlog.set_watermark(job, hi)
