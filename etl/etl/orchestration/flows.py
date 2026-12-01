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

# ใช้ absolute import โดยเจตนา: `serve` รัน flow run ใน subprocess ที่โหลดไฟล์นี้ตามพาธ
# ไม่ได้ผ่านชื่อแพ็กเกจ relative import ข้ามแพ็กเกจจึงล้มด้วย
# "attempted relative import beyond top-level package" (พบเมื่อ 2026-11-29)
from etl.core.config import settings
from etl.core.logging_setup import get_logger
from etl.jobs import JOBS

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


# คำอธิบายที่แสดงในหน้า Deployments ของ Prefect UI (ภาษาไทย)
# job ที่มี docstring ก็ยังเขียนซ้ำที่นี่ เพราะ UI แสดงข้อความนี้ ไม่ได้อ่าน docstring ของ job
# ถ้าเพิ่ม job ใหม่ใน `JOBS` ต้องเพิ่มบรรทัดที่นี่ด้วย ไม่งั้นหน้า UI จะไม่มีคำอธิบาย
JOB_DESCRIPTIONS: dict[str, str] = {
    # raw -> stg
    "stage_pump_telemetry": "ยกข้อมูลเครื่องสูบจาก raw ขึ้น stg: แกะ JSON, ตรวจคุณภาพ (dq_flags / dq_score), ตัดข้อมูลซ้ำด้วย (msg_id, event_ts)",
    "stage_dma_flow": "ยกข้อมูลน้ำเข้า DMA และแรงดันบริการขึ้น stg เป็นฐานของ water balance และ NRW ทั้งหมด",
    "stage_reservoir": "ยกข้อมูลระดับน้ำในถังเก็บน้ำใสจาก raw ขึ้น stg",
    "stage_water_quality": "ยกผลวัดคุณภาพน้ำ (คลอรีนคงเหลือ ความขุ่น pH) ขึ้น stg การเทียบเกณฑ์ทำในขั้น fact",
    "stage_ami_readings": "ยกค่าอ่านมาตรวัดน้ำผู้ใช้แบบอัตโนมัติ (AMI) ขึ้น stg",
    "stage_dma_billing": "ยกปริมาณน้ำจำหน่ายรายชั่วโมงของแต่ละ DMA ขึ้น stg",
    "stage_events": "ยกเหตุการณ์เปลี่ยนสถานะและ alarm ของอุปกรณ์ขึ้น stg",
    "stage_work_orders": "ยกใบสั่งงานซ่อมจากระบบ CMMS ขึ้น stg",
    # stg -> dw
    "load_dimensions": "โหลด dimension ทั้งหมดจาก feed asset master และฟอร์มกรอกข้อมูลหลัก (dim_device เป็น SCD2) ต้องมาก่อน fact เสมอ",
    "register_unknown_devices": "ลงทะเบียนเครื่องสูบที่ปรากฏใน stg แต่ยังไม่มีใน asset master เพื่อให้ fact หา surrogate key เจอ",
    "load_fact_pump_telemetry": "โหลด fact_pump_telemetry จาก stg ด้วย SQL แบบ set-based ตามช่วงเวลา (watermark) พร้อมแนบ dimension key",
    "load_fact_dma_flow": "โหลด fact_dma_flow จาก stg: ปริมาณน้ำเข้า DMA และแรงดัน ตามช่วงเวลา (watermark)",
    "load_fact_reservoir": "โหลด fact_reservoir จาก stg: ระดับน้ำในถังเก็บน้ำใส",
    "load_fact_water_quality": "โหลด fact_water_quality จาก stg พร้อมเทียบเกณฑ์คุณภาพน้ำ ค่าที่ไม่มีนับเป็น unknown ไม่ใช่ไม่ผ่าน",
    "load_fact_meter_readings": "โหลด fact รายชั่วโมงของมาตรวัดน้ำผู้ใช้ (AMI) จาก stg",
    "load_alarm_episodes": "รวม alarm ที่ต่อเนื่องกันเป็น episode (เปิด/ปิด) และปิด episode ที่เปิดค้างเกิน ALARM_EPISODE_MAX_OPEN_HOURS",
    "load_work_orders": "โหลด fact_work_order จาก stg ผูกกับเครื่องสูบและ DMA",
    "load_hourly_facts": "คำนวณ fact สรุปรายชั่วโมงใหม่ของไม่กี่ชั่วโมงล่าสุด (DMA, พลังงาน) เผื่อข้อมูลมาช้า",
    # dw -> mart
    "build_core_marts": "สร้าง mart ส่วนที่ทำด้วย SQL ใหม่: water balance (IWA), NRW %, MNF, ILI, แรงดันบริการ, คุณภาพน้ำ",
    "build_leakage_candidates": "จัดอันดับ DMA ที่ควรส่งทีมสำรวจหาท่อรั่วก่อน (regression + ถ่วงน้ำหนัก ด้วย Python)",
    "build_maintenance_priority": "จัดอันดับเครื่องสูบตามความเร่งด่วนที่ต้องซ่อมบำรุง (health score + ถ่วงน้ำหนัก ด้วย Python)",
    "run_quality_checks": "รันการตรวจคุณภาพข้อมูลทุกตัว บันทึกผลลง ops.dq_result และ log เตือนเฉพาะตัวที่ไม่ผ่าน",
}

LAYER_LABELS: dict[str, str] = {
    "stage": "ชั้น raw -> stg",
    "dw": "ชั้น stg -> dw",
    "mart": "ชั้น dw -> mart",
}


def _describe(job_name: str, seconds: int) -> str:
    """ข้อความอธิบาย deployment: ชั้น, หน้าที่, คาบ, และข้อควรรู้ที่ใช้ร่วมกันทุก job"""
    layer = next((LAYER_LABELS[k] for k, names in LAYERS.items() if job_name in names), "")
    what = JOB_DESCRIPTIONS.get(job_name, "")
    return (
        f"[{layer}] {what}\n\n"
        f"รันทุก {seconds} วินาที | idempotent และเดินตาม watermark (ops.watermark) "
        "จึงรันซ้ำหรือ retry ได้โดยข้อมูลไม่ซ้ำ | ผลการรันบันทึกที่ ops.etl_run"
    )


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
    """flow บาง ๆ หนึ่งตัวต่อหนึ่ง job เพื่อให้ตั้งคาบแยกกันได้

    ต้องผูกชื่อ flow เข้ากับ module เสมอ: `serve` รัน flow run ใน subprocess แล้วโหลด flow
    จาก entrypoint (`ไฟล์:ชื่อ`) ถ้า flow เป็น nested function entrypoint จะเป็น
    `_job_flow.<locals>._run` ซึ่ง import ไม่ได้ และทุก run ค้างที่ Scheduled
    (พบเมื่อ 2026-11-29: AttributeError: 'function' object has no attribute '<locals>')
    """
    attr = f"job_{job_name}"

    def _run() -> None:
        run_job(job_name)

    # ตั้งชื่อก่อนครอบด้วย @flow เพราะ Prefect อ่าน __qualname__ ตอนสร้าง entrypoint
    _run.__name__ = _run.__qualname__ = attr
    wrapped = flow(
        name=job_name,
        description=JOB_DESCRIPTIONS.get(job_name),
        persist_result=False,
    )(_run)
    globals()[attr] = wrapped
    return wrapped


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


# สร้างตอน import ไม่ใช่ตอน serve_all เพราะ subprocess ของ runner import module นี้ใหม่
# แล้วต้องหา flow ของ job ด้วยชื่อ โดยไม่ได้ผ่าน serve_all
JOB_FLOWS = {name: _job_flow(name) for name in JOB_INTERVALS}


def serve_all() -> int:
    """ตั้ง deployment ของทุก job แล้วรับคิวรันไปเรื่อย ๆ

    ไม่ต้องมี Prefect server ก็ทำงานได้ (ใช้ API แบบ ephemeral)
    ถ้าตั้ง `PREFECT_API_URL` ไว้ จะไปลงทะเบียนกับ server นั้นและเห็นใน UI
    """
    deployments = [
        JOB_FLOWS[name].to_deployment(
            name=f"{name}-{seconds}s",
            interval=timedelta(seconds=seconds),
            description=_describe(name, seconds),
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
