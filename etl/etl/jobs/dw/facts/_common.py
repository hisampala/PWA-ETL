"""ตัวช่วยที่ job โหลด fact ใช้ร่วมกัน
"""

from __future__ import annotations

from ....core import runlog

def batch_window(job: str, table: str, watermark):
    """ขอบบนของ loaded_at สำหรับรอบนี้ ดูเหตุผลที่ runlog.batch_bound"""
    return runlog.batch_bound(job, table, "loaded_at", watermark)


def finish(ctx, job: str, hi, read: int, written: int) -> None:
    ctx.rows_read = read
    ctx.rows_written = written
    ctx.watermark_to = hi
    runlog.set_watermark(job, hi)
