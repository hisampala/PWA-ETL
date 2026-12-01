"""raw -> stg ของ 5 สายข้อมูลวัด (เครื่องสูบ, น้ำเข้า DMA, ถังเก็บน้ำ, คุณภาพน้ำ, AMI)

ทุก job ขับด้วย watermark และเป็น idempotent การรันช่วงเดิมซ้ำจะอัปเดตบน natural key เดิม
การแปลงทำทั้ง batch ด้วย pandas ผ่าน `transform.transforms.build_pipeline`
"""

from __future__ import annotations

import pandas as pd

from ...core import db, runlog
from ...core.bulkload import build_sql, insert_frame
from ...core.config import settings
from ...core.logging_setup import get_logger
from ...transform.pipeline import REJECT_COL
from ...transform.transforms import build_pipeline

from .feeds import FEEDS, INSERT_SQL, PIPELINES, columns_for

log = get_logger(__name__)


def _stage_measures(job_name: str) -> None:
    """ยกข้อมูลวัดจากชั้น raw ขึ้นชั้น stg หนึ่งสาย

    ขอบเขตของ batch, watermark และ dead letter อยู่ที่นี่
    การแปลงและการตรวจคุณภาพอยู่ใน pipeline การเขียนลงฐานข้อมูลอยู่ใน bulkload
    """
    spec = FEEDS[job_name]
    if job_name not in PIPELINES:
        PIPELINES[job_name] = build_pipeline(spec.kind)
        INSERT_SQL[job_name] = build_sql(spec.target, columns_for(spec), spec.conflict)

    with runlog.job_run(job_name) as ctx:
        window_from = runlog.read_window(job_name, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job_name, spec.raw_table, "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            f"""
            SELECT raw_id, ingest_ts, topic, payload
              FROM {spec.raw_table}
             WHERE ingest_ts > %s AND ingest_ts <= %s
             ORDER BY ingest_ts
            """,
            (window_from, hi),
        )
        ctx.rows_read = len(rows)
        if not rows:
            ctx.watermark_to = hi
            runlog.set_watermark(job_name, hi)
            return

        result = PIPELINES[job_name].run(pd.DataFrame(rows))

        for _, bad in result.rejected.iterrows():
            ctx.rows_rejected += 1
            runlog.dead_letter(
                spec.raw_table, int(bad["raw_id"]), bad["topic"],
                str(bad[REJECT_COL]), bad["payload"],
            )

        inserted = 0
        if result.n_rows:
            with db.transaction() as conn:
                inserted = insert_frame(conn, INSERT_SQL[job_name], columns_for(spec), result.rows)

        ctx.rows_written = inserted
        ctx.bump("duplicates_skipped", max(0, result.n_rows - inserted))

        # นับ flag แต่ละชนิดจากทั้ง batch รอบเดียว
        if result.n_rows:
            counts = result.rows["dq_flags"].explode().value_counts(dropna=True)
            for flag, count in counts.items():
                ctx.add_metric(str(flag).lower(), int(count))

        slow = result.slowest()
        if slow is not None:
            ctx.add_metric(f"step_{slow.name}_ms", slow.duration_ms)

        ctx.watermark_to = hi
        runlog.set_watermark(job_name, hi)


def stage_pump_telemetry() -> None:
    """ยกข้อมูลเครื่องสูบจากชั้นรับข้อมูลดิบขึ้นชั้นเตรียมข้อมูล"""
    _stage_measures("stage_pump_telemetry")


def stage_dma_flow() -> None:
    """ส่งข้อมูลน้ำเข้า DMA และแรงดันบริการต่อไปยัง stg — เป็นฐานของ water balance ทั้งหมด"""
    _stage_measures("stage_dma_flow")


def stage_reservoir() -> None:
    """ส่งข้อมูลระดับน้ำในถังเก็บน้ำใสต่อไปยัง stg"""
    _stage_measures("stage_reservoir")


def stage_water_quality() -> None:
    """ส่งผลวัดคุณภาพน้ำต่อไปยัง stg — การเทียบเกณฑ์ทำในขั้น fact"""
    _stage_measures("stage_water_quality")


def stage_ami_readings() -> None:
    """ส่งค่าอ่านมาตรวัดน้ำผู้ใช้ต่อไปยัง stg"""
    _stage_measures("stage_ami_readings")



# ------------------------------------------- ปริมาณน้ำจำหน่าย
