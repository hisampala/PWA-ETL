"""raw -> stg: เหตุการณ์เปลี่ยนสถานะและ alarm ของอุปกรณ์
"""

from __future__ import annotations

from psycopg.types.json import Json

from ...core import db, runlog
from ...core.config import settings
from ...core.logging_setup import get_logger

from ._convert import parse_ts

log = get_logger(__name__)


def stage_events() -> None:
    """ส่งเหตุการณ์เปลี่ยนสถานะและ alarm ต่อไปยัง stg

    ครอบทุกชนิดสินทรัพย์ ไม่ใช่แค่เครื่องสูบ: DMA ถังเก็บน้ำ และจุดเก็บตัวอย่าง
    ก็ยก alarm ของตัวเองขึ้นมาทางสายเดียวกัน ข้อมูลชุดนี้เป็นตัวสร้าง fact ช่วง alarm
    """
    job = "stage_events"
    with runlog.job_run(job) as ctx:
        window_from = runlog.read_window(job, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job, "raw.device_event", "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            """
            SELECT raw_id, ingest_ts, topic, payload
              FROM raw.device_event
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
            if not (p.get("event_id") and p.get("device_id") and p.get("ts") and p.get("event_type")):
                ctx.rows_rejected += 1
                runlog.dead_letter("raw.device_event", row["raw_id"], row["topic"],
                                   "เหตุการณ์ไม่ครบ field ที่จำเป็น", p)
                continue
            prepared.append(
                (
                    p["event_id"],
                    parse_ts(p["ts"]),
                    str(p["device_id"]).upper(),
                    str(p.get("asset_kind") or "PUMP").upper(),
                    p["event_type"],
                    p.get("alarm_code"),
                    p.get("severity"),
                    p.get("from_status"),
                    p.get("to_status"),
                    Json(p.get("detail") or {}),
                )
            )

        if prepared:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO stg.device_event
                        (event_id, event_ts, device_code, asset_kind, event_type,
                         alarm_code, severity, from_status, to_status, detail)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (event_id) DO NOTHING
                    """,
                    prepared,
                )
                ctx.rows_written = max(0, cur.rowcount or 0)

        ctx.watermark_to = hi
        runlog.set_watermark(job, hi)
