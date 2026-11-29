"""orchestration ด้วย Prefect

ทำไมเพิ่มชั้นนี้
----------------
APScheduler ตั้งเวลาได้ แต่ไม่เก็บประวัติการรัน ไม่มีหน้าจอดู ไม่มี retry ที่ตั้งค่าได้
ต่อ job และไม่แสดงลำดับที่ข้อมูลไหล เวลาระบบมีอาการต้องไปอ่าน `ops.etl_run` กับ log เอง
เหตุการณ์เมื่อ 2026-11-28 เป็นตัวอย่าง: cursor ค้าง 12.6 ชั่วโมงขณะที่ job รายงาน
SUCCESS ทุกรอบ ไม่มีใครเห็นเพราะไม่มีที่ไหนแสดงว่า "รันแล้วแต่ไม่เดินหน้า"

สิ่งที่ยังไม่เปลี่ยน
--------------------
`ops.etl_run` และ `ops.watermark` ยังเป็นบันทึกหลักของระบบ mart และ view หลายตัว
อ่านจากตารางพวกนี้ Prefect เป็นชั้นสั่งงานและชั้นแสดงผล **ไม่ใช่** ที่เก็บสถานะของ ETL
ถ้า Prefect หายไป ข้อมูลและ watermark ยังอยู่ครบและรันต่อด้วย APScheduler ได้ทันที

โครงที่ใช้
----------
1. หนึ่ง job = หนึ่ง flow = หนึ่ง deployment ที่มีคาบของตัวเอง
   คาบทุกค่าเท่ากับที่ APScheduler ใช้อยู่ จึงไม่เปลี่ยนพฤติกรรมการรันจริง
2. flow รวมชั้น (`flow_stage`, `flow_dw`, `flow_mart`, `flow_full`) แสดงลำดับที่
   ข้อมูลไหลและใช้รันทั้ง pipeline เรียงลำดับ เช่น ตอน backfill หรือตรวจของใหม่
3. `limit` ของ `serve` กั้นจำนวน flow run ที่รันพร้อมกัน เพราะเครื่องนี้มี 2 vCPU
   และวัดแล้วว่าใช้เต็มกำลัง (2.07 core จาก 2 core เมื่อ 2026-11-29)

เลือก orchestrator ด้วย `ORCHESTRATOR=prefect` หรือ `apscheduler` (ค่าเริ่มต้น)
"""

from __future__ import annotations

from datetime import timedelta

from prefect import flow, serve, task

from .config import settings
from .jobs import JOBS
from .logging_setup import get_logger

log = get_logger("etl.flows")

# คาบของแต่ละ job ต้องตรงกับ `main._schedule` ทุกค่า
# ถ้าแก้ที่นี่ ต้องแก้ที่นั่นด้วย ไม่งั้นสองทางให้พฤติกรรมต่างกัน
JOB_INTERVALS: dict[str, int] = {
    "stage_pump_telemetry": settings.stage_interval_seconds,
    "stage_dma_flow": settings.stage_interval_seconds,
    "stage_reservoir": 30,
    "stage_water_quality": 60,
    "stage_events": settings.stage_interval_seconds,
    "stage_ami_readings": 60,
    "stage_dma_billing": 60,
    "stage_work_orders": 60,
    "load_dimensions": settings.dimension_interval_seconds,
    "register_unknown_devices": 300,
    "load_fact_pump_telemetry": settings.fact_interval_seconds,
    "load_fact_dma_flow": settings.fact_interval_seconds,
    "load_fact_reservoir": 30,
    "load_fact_water_quality": 60,
    "load_fact_meter_readings": 60,
    "load_alarm_episodes": settings.episode_interval_seconds,
    "load_work_orders": 120,
    "load_hourly_facts": settings.hourly_agg_interval_seconds,
    "build_core_marts": settings.mart_interval_seconds,
    "build_leakage_candidates": settings.mart_interval_seconds,
    "build_maintenance_priority": settings.mart_interval_seconds,
    "run_quality_checks": settings.dq_interval_seconds,
}

# ชั้นของแต่ละ job ใช้สร้าง flow รวมชั้นและใช้จัดกลุ่มในหน้าจอ
LAYERS: dict[str, tuple[str, ...]] = {
    "stage": (
        "stage_pump_telemetry", "stage_dma_flow", "stage_reservoir",
        "stage_water_quality", "stage_ami_readings", "stage_dma_billing",
        "stage_events", "stage_work_orders",
    ),
    "dw": (
        "load_dimensions", "register_unknown_devices",
        "load_fact_pump_telemetry", "load_fact_dma_flow", "load_fact_reservoir",
        "load_fact_water_quality", "load_fact_meter_readings",
        "load_alarm_episodes", "load_work_orders", "load_hourly_facts",
    ),
    "mart": (
        "build_core_marts", "build_leakage_candidates",
        "build_maintenance_priority", "run_quality_checks",
    ),
}


@task(
    retries=2,
    retry_delay_seconds=15,
    # job ทุกตัวเป็น idempotent จึงรันซ้ำได้ ไม่ต้องกลัวข้อมูลซ้ำตอน retry
    # ส่วนความล้มเหลวที่เกิดจาก DB หลุดชั่วคราว `db` มี tenacity ของตัวเองอีกชั้น
    persist_result=False,
)
def run_job(job_name: str) -> None:
    """รัน job หนึ่งตัว การ log ลง `ops.etl_run` อยู่ใน `runlog.job_run` ของ job เอง"""
    JOBS[job_name]()


def _job_flow(job_name: str):
    """flow บาง ๆ หนึ่งตัวต่อหนึ่ง job เพื่อให้ตั้งคาบแยกกันได้"""

    @flow(name=job_name, persist_result=False)
    def _run() -> None:
        run_job(job_name)

    return _run


@flow(name="flow_stage", persist_result=False)
def flow_stage() -> None:
    """ชั้น raw -> stg ทั้งชั้น เรียงตามลำดับข้อมูล"""
    for name in LAYERS["stage"]:
        run_job(name)


@flow(name="flow_dw", persist_result=False)
def flow_dw() -> None:
    """ชั้น stg -> dw — dimension ต้องมาก่อน fact ไม่งั้น join หา surrogate key ไม่เจอ"""
    for name in LAYERS["dw"]:
        run_job(name)


@flow(name="flow_mart", persist_result=False)
def flow_mart() -> None:
    """ชั้น dw -> mart"""
    for name in LAYERS["mart"]:
        run_job(name)


@flow(name="flow_full", persist_result=False)
def flow_full() -> None:
    """ทั้ง pipeline หนึ่งรอบตามลำดับที่ข้อมูลไหล เทียบเท่า `make etl-once`"""
    flow_stage()
    flow_dw()
    flow_mart()


def serve_all() -> int:
    """ตั้ง deployment ของทุก job แล้วรับคิวรันไปเรื่อย ๆ

    ไม่ต้องมี Prefect server ก็ทำงานได้ (ใช้ API แบบ ephemeral)
    ถ้าตั้ง `PREFECT_API_URL` ไว้ จะไปลงทะเบียนกับ server นั้นและเห็นใน UI
    """
    deployments = [
        _job_flow(name).to_deployment(
            name=f"{name}-{seconds}s",
            interval=timedelta(seconds=seconds),
            tags=[layer for layer, names in LAYERS.items() if name in names],
        )
        for name, seconds in JOB_INTERVALS.items()
    ]
    deployments += [
        flow_stage.to_deployment(name="flow_stage-manual", tags=["layer"]),
        flow_dw.to_deployment(name="flow_dw-manual", tags=["layer"]),
        flow_mart.to_deployment(name="flow_mart-manual", tags=["layer"]),
        flow_full.to_deployment(name="flow_full-manual", tags=["layer"]),
    ]
    log.info(
        "Prefect: %d deployment (จำกัด %d flow run พร้อมกัน)",
        len(deployments), settings.prefect_run_limit,
    )
    serve(*deployments, limit=settings.prefect_run_limit)
    return 0
