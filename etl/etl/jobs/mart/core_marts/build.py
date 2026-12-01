"""dw -> mart: สร้าง mart ที่รูปงานเป็นการ group ข้อมูลด้วย SQL

mart ถูกสร้างทับใหม่ทั้งช่วงแบบ rolling window ทุกรอบ ไม่ใช่เขียนต่อท้าย เพื่อให้
ข้อมูลที่มาช้าและ dimension ที่ถูกแก้ไขจะสะท้อนลงมาเองโดยไม่ต้องมีขั้นตอนแก้ย้อนหลัง
สำคัญมากกับงานประปา เพราะข้อมูล billing กับมาตรผู้ใช้น้ำมาช้ากว่ามาตรน้ำเข้า DMA เสมอ

SQL ของแต่ละ mart แยกไฟล์ในโฟลเดอร์นี้ ไฟล์นี้มีแต่ตัวกำหนดช่วงเวลาและลำดับการรัน
"""

from __future__ import annotations

from datetime import date, timedelta

from ....core import db, runlog
from ....core.config import settings

from .nrw_daily import NRW_DAILY_SQL
from .service_level import SERVICE_LEVEL_SQL
from .water_quality import WATER_QUALITY_SQL
from .device_health import DEVICE_HEALTH_SQL, DEVICE_HEALTH_TREND_SQL
from .energy_performance import ENERGY_PERFORMANCE_SQL
from .alarm_pareto import ALARM_PARETO_SQL
from .reliability import RELIABILITY_SQL
from .customer_meter import CUSTOMER_METER_SQL

def build_core_marts() -> None:
    """สร้าง mart ส่วนที่ทำด้วย SQL ใหม่ ตามช่วงย้อนหลังที่ตั้งไว้"""
    job = "build_core_marts"
    with runlog.job_run(job) as ctx:
        lo_date = date.today() - timedelta(days=settings.mart_lookback_days)

        # water balance คิดจากชั่วโมงที่จบแล้วเท่านั้น
        # แต่ถ้าระบบเพิ่งเริ่มรันและยังไม่มีชั่วโมงที่จบเลย ให้ยอมใช้ชั่วโมงปัจจุบัน
        # ไม่อย่างนั้น dashboard จะว่างเปล่าไปจนข้ามชั่วโมงแรก
        cutoff_row = db.fetch_one(
            """
            SELECT date_trunc('hour', now())                  AS complete_cutoff,
                   date_trunc('hour', now()) + INTERVAL '1 h' AS fallback_cutoff,
                   (SELECT count(*) FROM dw.fact_dma_hourly
                     WHERE hour_ts < date_trunc('hour', now())) AS complete_hours
            """
        )
        hour_cutoff = (cutoff_row["complete_cutoff"] if cutoff_row["complete_hours"] > 0
                       else cutoff_row["fallback_cutoff"])
        written = 0
        with db.transaction() as conn:
            written += conn.execute(
                NRW_DAILY_SQL,
                {
                    "lo": lo_date,
                    "hour_cutoff": hour_cutoff,
                    "tz": settings.timezone,
                    "mnf_start": settings.mnf_window_start_hour,
                    "mnf_end": settings.mnf_window_end_hour,
                    "night_day_factor": settings.night_day_factor,
                    # สัดส่วนการใช้น้ำที่ไม่ได้รับอนุญาต ใช้ประเมินน้ำสูญเสียทางธุรกิจ (apparent loss)
                    "unauthorized_pct": 0.5,
                    "nrw_good": settings.nrw_good_pct,
                    "nrw_acceptable": settings.nrw_acceptable_pct,
                    "nrw_poor": settings.nrw_poor_pct,
                },
            ).rowcount or 0
            written += conn.execute(SERVICE_LEVEL_SQL, {"lo": lo_date}).rowcount or 0
            written += conn.execute(WATER_QUALITY_SQL, {"lo": lo_date}).rowcount or 0
            written += conn.execute(DEVICE_HEALTH_SQL, {"lo": lo_date}).rowcount or 0
            conn.execute(DEVICE_HEALTH_TREND_SQL, {"lo_date": lo_date})
            written += conn.execute(
                ENERGY_PERFORMANCE_SQL,
                {"lo": lo_date, "benchmark": settings.energy_benchmark_kwh_m3},
            ).rowcount or 0
            for window_days in (7, 30):
                written += conn.execute(ALARM_PARETO_SQL, {"window_days": window_days}).rowcount or 0
            written += conn.execute(RELIABILITY_SQL).rowcount or 0
            written += conn.execute(
                CUSTOMER_METER_SQL,
                {
                    "tz": settings.timezone,
                    "mnf_start": settings.mnf_window_start_hour,
                    "mnf_end": settings.mnf_window_end_hour,
                },
            ).rowcount or 0
        ctx.rows_written = written
        ctx.watermark_from = lo_date
