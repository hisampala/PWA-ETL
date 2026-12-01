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

from .core import db, migrate
from .core.config import settings
from .core.logging_setup import get_logger
from .orchestration.scheduler import schedule_all

log = get_logger("etl.main")

_stop = threading.Event()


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
        from .orchestration.flows import serve_all

        rc = serve_all()
        db.close()
        return rc

    scheduler = BackgroundScheduler(
        timezone=settings.timezone,
        job_defaults={"misfire_grace_time": 60},
    )
    schedule_all(scheduler)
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
