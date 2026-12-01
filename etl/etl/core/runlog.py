"""log การรันและ watermark แบบ incremental — ชั้นควบคุมของ ETL

ทุก job จะเปิดแถวใน `ops.etl_run` รายงานว่าย้ายข้อมูลไปเท่าไร แล้วปิดแถวด้วย
สถานะ SUCCESS หรือ FAILED ส่วน watermark ทำให้ job กลับมารันต่อได้
ถ้า crash กลางทาง รอบถัดไปจะประมวลผลช่วงเดิมซ้ำ ไม่ใช่ทำข้อมูลหายหรือซ้ำซ้อน
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import db
from .config import settings
from .logging_setup import get_logger

log = get_logger(__name__)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class RunContext:
    """ตัวนับที่ job เขียนค่าลงไปเรื่อย ๆ ระหว่างทำงาน"""

    run_id: int
    job_name: str
    rows_read: int = 0
    rows_written: int = 0
    rows_rejected: int = 0
    watermark_from: datetime | None = None
    watermark_to: datetime | None = None
    metrics: dict = field(default_factory=dict)

    def add_metric(self, key: str, value) -> None:
        self.metrics[key] = value

    def bump(self, key: str, amount: int = 1) -> None:
        self.metrics[key] = self.metrics.get(key, 0) + amount


@contextlib.contextmanager
def job_run(job_name: str) -> Iterator[RunContext]:
    started = time.monotonic()
    row = db.fetch_one(
        "INSERT INTO ops.etl_run (job_name, status) VALUES (%s, 'RUNNING') RETURNING run_id",
        (job_name,),
    )
    ctx = RunContext(run_id=row["run_id"], job_name=job_name)
    try:
        yield ctx
    except Exception as exc:  # noqa: BLE001 - ต้องจับทุก error เพราะ run log คือหลักฐานการตรวจสอบ
        duration_ms = int((time.monotonic() - started) * 1000)
        db.execute(
            """
            UPDATE ops.etl_run
               SET status='FAILED', finished_at=now(), duration_ms=%s,
                   rows_read=%s, rows_written=%s, rows_rejected=%s,
                   watermark_from=%s, watermark_to=%s,
                   error_message=%s, metrics=%s
             WHERE run_id=%s
            """,
            (
                duration_ms,
                ctx.rows_read,
                ctx.rows_written,
                ctx.rows_rejected,
                ctx.watermark_from,
                ctx.watermark_to,
                f"{type(exc).__name__}: {exc}"[:4000],
                json.dumps(ctx.metrics, default=str),
                ctx.run_id,
            ),
        )
        log.exception("job %s failed after %dms", job_name, duration_ms)
        raise
    else:
        duration_ms = int((time.monotonic() - started) * 1000)
        db.execute(
            """
            UPDATE ops.etl_run
               SET status='SUCCESS', finished_at=now(), duration_ms=%s,
                   rows_read=%s, rows_written=%s, rows_rejected=%s,
                   watermark_from=%s, watermark_to=%s, metrics=%s
             WHERE run_id=%s
            """,
            (
                duration_ms,
                ctx.rows_read,
                ctx.rows_written,
                ctx.rows_rejected,
                ctx.watermark_from,
                ctx.watermark_to,
                json.dumps(ctx.metrics, default=str),
                ctx.run_id,
            ),
        )
        if ctx.rows_read or ctx.rows_written or ctx.rows_rejected:
            log.info(
                "job %-22s ok in %5dms read=%-7d written=%-7d rejected=%-5d %s",
                job_name,
                duration_ms,
                ctx.rows_read,
                ctx.rows_written,
                ctx.rows_rejected,
                ctx.metrics or "",
            )
        else:
            log.debug("job %s ok in %dms (nothing to do)", job_name, duration_ms)


def get_watermark(job_name: str, default: datetime | None = None) -> datetime:
    row = db.fetch_one("SELECT last_value FROM ops.watermark WHERE job_name=%s", (job_name,))
    if row:
        return row["last_value"]
    return default or EPOCH


def set_watermark(job_name: str, value: datetime) -> None:
    db.execute(
        """
        INSERT INTO ops.watermark (job_name, last_value, updated_at)
        VALUES (%s, %s, now())
        ON CONFLICT (job_name) DO UPDATE
           SET last_value = GREATEST(ops.watermark.last_value, EXCLUDED.last_value),
               updated_at = now()
        """,
        (job_name, value),
    )


def read_window(job_name: str, grace_seconds: int | None = None) -> datetime:
    """watermark ที่ถอยหลังไปตามช่วงเผื่อข้อมูลมาช้า

    ทุก job เป็น idempotent (upsert บน natural key) การอ่านย้อนช่วงท้ายสั้น ๆ ซ้ำ
    จึงต้นทุนต่ำ และเป็นกลไกที่ทำให้ข้อความที่มาผิดลำดับลงตำแหน่งถูกต้อง
    """
    grace = settings.late_grace_seconds if grace_seconds is None else grace_seconds
    return get_watermark(job_name) - timedelta(seconds=grace)


def batch_bound(job_name: str, table: str, ts_col: str, window_from):
    """ขอบบนของ batch รอบนี้ กับจำนวนแถวในช่วง คืน (None, 0) เมื่อไม่มีแถวใหม่

    ทุก job ที่เดิน cursor ด้วยเวลา ต้องกั้น batch ด้วยขอบบนเป็นเวลา ไม่ใช่ LIMIT
    จำนวนแถว เพราะ LIMIT ตัดกลางกลุ่มแถวที่มีเวลาเท่ากันได้ แล้ว cursor ค้าง

    กลไกที่ทำให้ค้าง: `read_window` ถอยหลังจาก last_value ตามช่วงเผื่อข้อมูลมาช้า
    ถ้าแถวในช่วงเผื่อนั้นมีมากกว่า batch_size ขอบบนจะตกก่อน last_value ทุกรอบ
    cursor จึงไม่เดินหน้าเลย ทั้ง job รายงาน SUCCESS และเขียนครบ batch ทุกรอบ

    เกิดขึ้นจริงเมื่อ 2026-11-28: load_fact_pump_telemetry ค้างที่ 13:26:29
    นาน 12.6 ชั่วโมง รัน 99 รอบต่อ 20 นาที เขียน 5,000 แถวทุกรอบ แต่ watermark_to
    เท่ากับค่าเดิมทุกรอบ สาเหตุคือรอบไล่ข้อมูลย้อนหลังของ stage เขียน 4,148 แถว
    ใน loaded_at ค่าเดียว ทำให้ 5,000 แถวกินเวลาไม่ถึงช่วงเผื่อ 5 วินาที

    ทางแก้: ถ้าขอบบนไม่พ้น last_value ให้เลื่อนไปที่ค่าเวลาถัดไปที่มากกว่า
    last_value แล้วรับทุกแถวที่มีค่าเวลาเท่ากันนั้น รอบนั้นอาจเกิน batch_size
    แต่ cursor เดินหน้าแน่นอน และไม่มีแถวใดถูกข้าม
    """
    last = get_watermark(job_name)
    row = db.fetch_one(
        f"""
        WITH cand AS (
            SELECT {ts_col} AS ts FROM {table}
             WHERE {ts_col} > %s
             ORDER BY {ts_col}
             LIMIT %s
        )
        SELECT max(ts) AS hi, count(*) AS n FROM cand
        """,
        (window_from, settings.batch_size),
    )
    hi = row["hi"] if row else None
    if hi is None:
        return None, 0
    if hi > last:
        return hi, (row["n"] or 0)

    row = db.fetch_one(
        f"SELECT min({ts_col}) AS hi FROM {table} WHERE {ts_col} > %s", (last,)
    )
    hi = row["hi"] if row else None
    if hi is None:
        return None, 0
    row = db.fetch_one(
        f"SELECT count(*) AS n FROM {table} WHERE {ts_col} > %s AND {ts_col} <= %s",
        (window_from, hi),
    )
    log.warning(
        "job %s: batch_size %d เล็กกว่าแถวในช่วงเผื่อข้อมูลมาช้า เลื่อน cursor ไป %s",
        job_name, settings.batch_size, hi,
    )
    return hi, (row["n"] if row else 0)


def dead_letter(source_layer: str, source_id, topic: str | None, reason: str, payload) -> None:
    db.execute(
        """
        INSERT INTO ops.dead_letter (source_layer, source_id, topic, reason, payload)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (source_layer, source_id, topic, reason[:500], json.dumps(payload, default=str)),
    )
