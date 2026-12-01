"""CLI สำหรับรัน job เดี่ยว ๆ — ใช้ตอน dev, debug หรือ backfill

ตัวอย่าง:
    python -m etl.cli --list
    python -m etl.cli stage_telemetry load_fact_telemetry
    python -m etl.cli --all
    python -m etl.cli --migrate
    python -m etl.cli --reset-watermark stage_telemetry
"""

from __future__ import annotations

import argparse
import sys

from .core import db, migrate
from .core.config import settings
from .jobs import JOBS
from .core.logging_setup import get_logger

log = get_logger("etl.cli")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="etl", description="สั่งรัน ETL job ทีละตัว")
    parser.add_argument("jobs", nargs="*", help="ชื่อ job ที่จะรัน (ตามลำดับที่พิมพ์)")
    parser.add_argument("--list", action="store_true", help="แสดงรายชื่อ job ทั้งหมด")
    parser.add_argument("--all", action="store_true", help="รันทุก job หนึ่งรอบตามลำดับ pipeline")
    parser.add_argument("--migrate", action="store_true", help="รัน SQL migration เท่านั้น")
    parser.add_argument(
        "--no-migrate",
        action="store_true",
        help="ไม่ต้อง migrate ก่อนรัน job (เร็วกว่า ใช้เมื่อ schema ตรงอยู่แล้ว)",
    )
    parser.add_argument(
        "--reset-watermark",
        metavar="JOB",
        help="ล้าง watermark ของ job เพื่อให้อ่านข้อมูลใหม่ทั้งหมด (ระวังงานหนัก)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list:
        for name in JOBS:
            print(name)
        return 0

    db.wait_for_database()

    if args.migrate:
        migrate.run()
        return 0

    if args.reset_watermark:
        if args.reset_watermark not in JOBS:
            log.error("ไม่รู้จัก job %s", args.reset_watermark)
            return 2
        db.execute("DELETE FROM ops.watermark WHERE job_name=%s", (args.reset_watermark,))
        log.info("ล้าง watermark ของ %s แล้ว", args.reset_watermark)
        return 0

    names = list(JOBS) if args.all else args.jobs
    if not names:
        build_parser().print_help()
        return 2

    unknown = [n for n in names if n not in JOBS]
    if unknown:
        log.error("ไม่รู้จัก job: %s", ", ".join(unknown))
        return 2

    # migrate ก่อนรัน job เพราะ job อาจอ้างตารางที่ยังไม่ถูกสร้าง
    # ข้ามได้ด้วย --no-migrate หรือ RUN_MIGRATIONS=false เพราะ migration ชุดนี้
    # มี 21 ไฟล์และจบด้วยการ bootstrap continuous aggregate ซึ่งไม่ฟรี
    # การรัน job เดี่ยวเพื่อ debug ไม่ควรต้องจ่ายค่านั้นทุกครั้ง
    if args.no_migrate or not settings.run_migrations:
        log.info("ข้าม migration (--no-migrate หรือ RUN_MIGRATIONS=false)")
    else:
        migrate.run()

    failed = 0
    for name in names:
        try:
            JOBS[name]()
        except Exception:  # noqa: BLE001 - CLI ต้องรันต่อให้ครบทุก job
            log.exception("job %s ล้มเหลว", name)
            failed += 1
    db.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
