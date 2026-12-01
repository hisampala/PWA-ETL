"""ทะเบียนรวม job ทั้งหมด — ทั้ง scheduler และ CLI เรียกใช้จากที่นี่ที่เดียว"""

from __future__ import annotations

from collections.abc import Callable

from .dw.dimensions import load_dimensions, register_unknown_devices
from .dw.facts import (
    load_alarm_episodes,
    load_fact_dma_flow,
    load_fact_meter_readings,
    load_fact_pump_telemetry,
    load_fact_reservoir,
    load_fact_water_quality,
    load_hourly_facts,
    load_work_orders,
)
from .mart.core_marts import build_core_marts
from .mart.insights import build_leakage_candidates, build_maintenance_priority
from .quality import run_quality_checks
from .stage import (
    stage_ami_readings,
    stage_dma_billing,
    stage_dma_flow,
    stage_events,
    stage_pump_telemetry,
    stage_reservoir,
    stage_water_quality,
    stage_work_orders,
)

# ลำดับใน dict นี้คือลำดับที่ข้อมูลไหลจริง raw -> stg -> dw -> mart
# `make etl-once` จะรันตามลำดับนี้
JOBS: dict[str, Callable[[], None]] = {
    # raw -> stg
    "stage_pump_telemetry": stage_pump_telemetry,
    "stage_dma_flow": stage_dma_flow,
    "stage_reservoir": stage_reservoir,
    "stage_water_quality": stage_water_quality,
    "stage_ami_readings": stage_ami_readings,
    "stage_dma_billing": stage_dma_billing,
    "stage_events": stage_events,
    "stage_work_orders": stage_work_orders,
    # stg -> dw
    "load_dimensions": load_dimensions,
    "register_unknown_devices": register_unknown_devices,
    "load_fact_pump_telemetry": load_fact_pump_telemetry,
    "load_fact_dma_flow": load_fact_dma_flow,
    "load_fact_reservoir": load_fact_reservoir,
    "load_fact_water_quality": load_fact_water_quality,
    "load_fact_meter_readings": load_fact_meter_readings,
    "load_alarm_episodes": load_alarm_episodes,
    "load_work_orders": load_work_orders,
    "load_hourly_facts": load_hourly_facts,
    # dw -> mart
    "build_core_marts": build_core_marts,
    "build_leakage_candidates": build_leakage_candidates,
    "build_maintenance_priority": build_maintenance_priority,
    "run_quality_checks": run_quality_checks,
}

__all__ = ["JOBS"]
