"""raw -> stg: แปลงชนิด ตรวจสอบ และตัดข้อมูลซ้ำ

ที่นี่เป็นจุดเดียวที่ JSON ไร้ชนิดกลายเป็นคอลัมน์ที่มีชนิดชัดเจน
ทุก job ขับด้วย watermark และเป็น idempotent

feeds.py + measures.py  5 สายข้อมูลวัด ใช้ตัวช่วยกลางตัวเดียว
billing / events / work_orders  3 สายที่รูปร่างข้อมูลต่างออกไป แยกไฟล์ละสาย
"""

from .billing import stage_dma_billing
from .events import stage_events
from .measures import (
    stage_ami_readings,
    stage_dma_flow,
    stage_pump_telemetry,
    stage_reservoir,
    stage_water_quality,
)
from .work_orders import stage_work_orders

__all__ = [
    "stage_ami_readings",
    "stage_dma_billing",
    "stage_dma_flow",
    "stage_events",
    "stage_pump_telemetry",
    "stage_reservoir",
    "stage_water_quality",
    "stage_work_orders",
]
