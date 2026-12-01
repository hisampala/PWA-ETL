"""ตรวจคุณภาพข้อมูลระดับตาราง: รัน check ทุกตัว บันทึกผล แล้ว log เตือนเฉพาะตัวที่ไม่ผ่าน
"""

from __future__ import annotations

import json

from psycopg.types.json import Json

from ...core import db, runlog
from ...core.config import settings
from ...core.logging_setup import get_logger

from .daily import DQ_DAILY_SQL
from .definitions import CHECKS

log = get_logger(__name__)


def run_quality_checks() -> None:
    """รัน check ทุกตัว บันทึกผล แล้ว log เตือนเฉพาะตัวที่ไม่ผ่าน"""
    job = "run_quality_checks"
    with runlog.job_run(job) as ctx:
        failed_critical = 0
        failed_warning = 0

        for check in CHECKS:
            row = db.fetch_one(check.sql)
            if row is None:
                continue
            rows_total = int(row.get("rows_total") or 0)
            rows_failed = int(row.get("rows_failed") or 0)
            ratio = (rows_failed / rows_total) if rows_total else 0.0

            warn = check.warn_ratio if check.warn_ratio is not None else settings.dq_warn_ratio
            crit = check.critical_ratio if check.critical_ratio is not None else settings.dq_critical_ratio

            if ratio >= crit:
                severity, passed = "critical", False
                failed_critical += 1
            elif ratio >= warn:
                severity, passed = "warning", False
                failed_warning += 1
            else:
                severity, passed = "info", True

            details = row.get("details") or {}
            if isinstance(details, str):
                details = json.loads(details)

            db.execute(
                """
                INSERT INTO ops.dq_result (
                    run_id, layer, table_name, check_name, dimension, severity,
                    passed, rows_total, rows_failed, threshold, details)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    ctx.run_id, check.layer, check.table, check.name, check.dimension,
                    severity, passed, rows_total, rows_failed, warn, Json(details),
                ),
            )
            ctx.rows_read += rows_total
            if not passed:
                log.warning(
                    "DQ %s [%s] %s: ไม่ผ่าน %d/%d (%.2f%%) %s",
                    severity.upper(), check.dimension, check.name,
                    rows_failed, rows_total, ratio * 100, details,
                )

        # job นี้รันทุก 180 วินาที แต่ dq_daily เป็นภาพรวมรายวัน
        # ไม่จำเป็นต้องสร้างใหม่ถี่เท่ากัน จึงเว้นระยะตาม DQ_DAILY_SECONDS
        # ใช้ built_at ของแถวเองเป็นตัวจำ ไม่ต้องเพิ่ม watermark หรือ job ใหม่
        fresh = db.fetch_one(
            """
            SELECT built_at > now() - make_interval(secs => %(every)s) AS fresh
              FROM mart.dq_daily
             WHERE date_sk = dw.date_sk_at(now(), %(tz)s)
            """,
            {"every": settings.dq_daily_interval_seconds, "tz": settings.timezone},
        )
        if fresh and fresh["fresh"]:
            ctx.add_metric("dq_daily", "skipped")
        else:
            db.execute(DQ_DAILY_SQL, {"tz": settings.timezone})
            ctx.add_metric("dq_daily", "rebuilt")
        ctx.rows_written = len(CHECKS)
        ctx.add_metric("critical_failures", failed_critical)
        ctx.add_metric("warnings", failed_warning)
