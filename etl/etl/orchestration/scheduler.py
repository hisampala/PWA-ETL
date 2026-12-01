"""ตารางเวลาของ APScheduler (ORCHESTRATOR=apscheduler ซึ่งเป็นค่าเริ่มต้น)

คาบของทุก job ต้องตรงกับ `JOB_INTERVALS` ใน `orchestration/flows.py` (Prefect) ถ้าแก้ที่นี่ต้องแก้ที่นั่นด้วย
ไม่งั้นสองทางจะให้พฤติกรรมต่างกัน
"""

from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from ..core.config import settings
from ..core.logging_setup import get_logger
from ..jobs import JOBS

log = get_logger("etl.scheduler")


def schedule_all(scheduler: BackgroundScheduler) -> None:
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
