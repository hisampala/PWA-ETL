"""ETL service — ตัวตั้งเวลาและสั่งรัน job ทั้ง pipeline

ออกแบบเป็น micro-batch: ชั้น stg/dw รันถี่ (วินาที) เพื่อให้ dashboard เห็นข้อมูลเกือบ realtime
ส่วน mart และ aggregate รายชั่วโมงรันห่างกว่า เพราะคำนวณหนักและไม่ต้องสดเท่า

ทุก job เป็น idempotent + ใช้ watermark จึงปลอดภัยถ้า container restart กลางทาง
"""

from __future__ import annotations

import signal
import sys
import threading

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from . import db, migrate
from .config import settings
from .jobs import JOBS
from .logging_setup import get_logger

log = get_logger("etl.main")

_stop = threading.Event()


def _schedule(scheduler: BackgroundScheduler) -> None:
    """ลงตาราง job ทั้งหมด

    max_instances=1 กัน job ซ้อนตัวเอง, coalesce=True ถ้ารันค้างแล้วคิวทับกัน
    ให้ยุบเป็นครั้งเดียว, jitter กระจายเวลาไม่ให้ job ยิง DB พร้อมกันหมด
    """
    plan = [
        # (ชื่อ job, ทุกกี่วินาที, หน่วงเริ่มต้นวินาที)
        # ชั้น raw -> stg: ข้อมูลวัดรันถี่ ข้อมูลที่มาเป็นรอบใหญ่รันห่างกว่า
        ("stage_pump_telemetry", settings.stage_interval_seconds, 5),
        ("stage_dma_flow", settings.stage_interval_seconds, 6),
        ("stage_reservoir", 30, 8),
        ("stage_water_quality", 60, 9),
        ("stage_events", settings.stage_interval_seconds, 7),
        ("stage_ami_readings", 60, 12),
        ("stage_dma_billing", 60, 14),
        ("stage_work_orders", 60, 16),
        # dimension ต้องมาก่อน fact ไม่อย่างนั้น join หา surrogate key ไม่เจอ
        ("load_dimensions", settings.dimension_interval_seconds, 10),
        ("register_unknown_devices", 300, 50),
        # ชั้น stg -> dw
        ("load_fact_pump_telemetry", settings.fact_interval_seconds, 18),
        ("load_fact_dma_flow", settings.fact_interval_seconds, 20),
        ("load_fact_reservoir", 30, 22),
        ("load_fact_water_quality", 60, 24),
        ("load_fact_meter_readings", 60, 26),
        ("load_alarm_episodes", settings.episode_interval_seconds, 28),
        ("load_work_orders", 120, 30),
        ("load_hourly_facts", settings.hourly_agg_interval_seconds, 40),
        # ชั้น dw -> mart
        ("build_core_marts", settings.mart_interval_seconds, 60),
        ("build_leakage_candidates", settings.mart_interval_seconds, 75),
        ("build_maintenance_priority", settings.mart_interval_seconds, 80),
        ("run_quality_checks", settings.dq_interval_seconds, 95),
    ]

    for name, seconds, start_delay in plan:
        scheduler.add_job(
            JOBS[name],
            trigger=IntervalTrigger(seconds=seconds, jitter=min(10, seconds // 4)),
            id=name,
            name=name,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=max(30, seconds),
            next_run_time=_soon(start_delay),
        )
        log.info("scheduled %-28s ทุก %4ds (เริ่มใน %ds)", name, seconds, start_delay)


def _soon(seconds: int):
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _bootstrap() -> None:
    """รอ DB พร้อม แล้ว migrate schema ก่อนเริ่มตั้งเวลา"""
    db.wait_for_database()
    if settings.run_migrations:
        migrate.run()
    else:
        log.info("ข้าม migration ตาม RUN_MIGRATIONS=false")


def main() -> int:
    log.info("ETL service กำลังเริ่มทำงาน (orchestrator=%s)", settings.orchestrator)
    _bootstrap()

    if settings.orchestrator == "prefect":
        # import ที่นี่ ไม่ใช่หัวไฟล์ เพื่อให้ทางเดิมไม่ต้องโหลด Prefect ขึ้นมาเลย
        from .flows import serve_all

        rc = serve_all()
        db.close()
        return rc

    scheduler = BackgroundScheduler(
        timezone=settings.timezone,
        job_defaults={"misfire_grace_time": 60},
    )
    _schedule(scheduler)
    scheduler.start()
    log.info("scheduler ทำงานแล้ว (%d jobs)", len(scheduler.get_jobs()))

    def _shutdown(signum, _frame):
        log.info("ได้รับ signal %s กำลังปิดอย่างนุ่มนวล", signum)
        _stop.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    _stop.wait()
    scheduler.shutdown(wait=True)
    db.close()
    log.info("ETL service ปิดเรียบร้อย")
    return 0


if __name__ == "__main__":
    sys.exit(main())
