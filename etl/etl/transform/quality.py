"""คุณภาพข้อมูลระดับแถว: แปลงชนิด ตรวจสอบ และให้คะแนน

ชั้น raw รับทุกอย่างที่หน้างานส่งมาโดยไม่ตัดสิน โมดูลนี้คือประตูระหว่าง `raw` กับ `stg`
หน้าที่คือตีความว่าแถวหนึ่งหมายถึงอะไร บันทึกข้อบกพร่องทุกจุดที่ต้องแก้ให้ผ่าน
และให้คะแนนคุณภาพกับแถวนั้น เพื่อให้ warehouse นำไปถ่วงน้ำหนักหรือคัดออกได้ภายหลัง

ระบบประปามีข้อมูลหลายชนิด (เครื่องสูบ, มาตรวัดน้ำเข้า DMA, ถังเก็บน้ำ, คุณภาพน้ำ, มาตรวัดน้ำผู้ใช้)
แต่กฎพื้นฐานเหมือนกันหมด จึงใช้ตัวตรวจตัวเดียวแล้วเปลี่ยนเฉพาะ "สเปกของชนิดข้อมูล"
เหตุที่เก็บกฎพวกนี้ไว้ใน Python ไม่ใช่ซ่อนอยู่ใน SQL: อ่านรู้เรื่อง เขียน unit test ได้
และเพิ่มค่าวัดตัวใหม่ได้ง่าย
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ..core.config import (
    AMI_RANGES,
    DMA_RANGES,
    PUMP_RANGES,
    QUALITY_RANGES,
    RESERVOIR_RANGES,
    VALID_PUMP_STATUSES,
    RangeRule,
    settings,
)

# แมป flag ไปยังคะแนนคุณภาพที่ต้องหักออกจากแถวนั้น
FLAG_PENALTY = {
    "CAST_COERCED": 0.05,
    "NULL_MEASURE": 0.12,
    "OUT_OF_RANGE": 0.25,
    "NEGATIVE_VALUE": 0.25,
    "UNKNOWN_STATUS": 0.10,
    "MISSING_MEASURE": 0.15,
    "FUTURE_TIMESTAMP": 0.15,
    "LATE_ARRIVAL": 0.05,
    "UNKNOWN_ALARM": 0.05,
}

KNOWN_ALARMS = {
    "NONE", "UNKNOWN", "MAINTENANCE",
    # เครื่องสูบ
    "OVER_TEMP", "OVER_CURRENT", "HIGH_VIBRATION", "BEARING_WEAR", "SEAL_LEAK",
    "CAVITATION", "LOW_SUCTION", "DRY_RUN", "SENSOR_FAULT", "COMM_LOSS",
    # DMAและถังเก็บน้ำ
    "LOW_ZONE_PRESSURE", "BURST_MAIN", "HIGH_NIGHT_FLOW", "NRW_ABOVE_TARGET",
    "RESERVOIR_LOW", "RESERVOIR_HIGH",
    # คุณภาพน้ำ
    "LOW_CHLORINE", "HIGH_CHLORINE", "HIGH_TURBIDITY", "PH_OUT_OF_RANGE", "HIGH_CONDUCTIVITY",
    # มาตรวัดน้ำผู้ใช้
    "METER_CONTINUOUS_FLOW", "METER_NO_FLOW", "METER_REVERSE_FLOW", "METER_BATTERY_LOW",
}


@dataclass(frozen=True)
class KindSpec:
    """สเปกของชนิดข้อมูลหนึ่งชนิด บอกว่า field ไหนคือ identity และค่าวัดตัวไหนสำคัญ"""

    name: str
    id_field: str
    ranges: dict[str, RangeRule]
    core_measures: tuple[str, ...]
    # field อ้างอิงลำดับชั้นสินทรัพย์ที่ควรติดมากับข้อความ
    context_fields: tuple[str, ...] = ()
    has_status: bool = False
    has_alarm: bool = False


KIND_SPECS: dict[str, KindSpec] = {
    "pump": KindSpec(
        name="pump",
        id_field="device_id",
        ranges=PUMP_RANGES,
        core_measures=("discharge_bar", "flow_m3h", "motor_temp_c", "current_amp"),
        context_fields=("station_id", "dma_id", "area_id"),
        has_status=True,
        has_alarm=True,
    ),
    "dma_flow": KindSpec(
        name="dma_flow",
        id_field="dma_id",
        ranges=DMA_RANGES,
        core_measures=("inlet_flow_m3h", "zone_pressure_bar"),
        context_fields=("area_id",),
    ),
    "reservoir": KindSpec(
        name="reservoir",
        id_field="reservoir_id",
        ranges=RESERVOIR_RANGES,
        core_measures=("level_m", "volume_m3"),
        context_fields=("station_id", "dma_id", "area_id"),
    ),
    "water_quality": KindSpec(
        name="water_quality",
        id_field="point_id",
        ranges=QUALITY_RANGES,
        core_measures=("chlorine_mg_l", "turbidity_ntu", "ph"),
        context_fields=("dma_id", "area_id"),
    ),
    "ami": KindSpec(
        name="ami",
        id_field="meter_id",
        ranges=AMI_RANGES,
        core_measures=("consumption_m3",),
        context_fields=("dma_id", "area_id"),
    ),
}


class RowRejected(Exception):
    """โยนเมื่อแถวดิบส่งต่อไปชั้นถัดไปไม่ได้เลย แถวนั้นจะถูกส่งเข้า dead letter"""


@dataclass
class CleanRow:
    kind: str
    msg_id: str
    event_ts: datetime
    ingest_ts: datetime
    asset_code: str
    context: dict[str, str | None]
    measures: dict[str, float | None]
    status: str | None = None
    alarm_code: str = "NONE"
    raw_id: int | None = None
    lag_seconds: float = 0.0
    is_late: bool = False
    dq_flags: list[str] = field(default_factory=list)
    dq_score: float = 1.0
    is_valid: bool = True
    extras: dict = field(default_factory=dict)

    def measure(self, name: str) -> float | None:
        return self.measures.get(name)

    def ctx(self, name: str) -> str | None:
        return self.context.get(name)


def _parse_timestamp(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        raise RowRejected("timestamp หายไปหรือไม่ใช่ string")
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise RowRejected(f"timestamp แปลงไม่ได้: {value!r}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _coerce_number(value, flags: list[str]) -> float | None:
    """รับได้ทั้งตัวเลขและ string ที่เป็นตัวเลข ถ้าแปลงไม่ได้คืน None"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            coerced = float(value.strip())
        except ValueError:
            return None
        if "CAST_COERCED" not in flags:
            flags.append("CAST_COERCED")
        return coerced
    return None


def clean(kind: str, payload: dict, raw_id: int, ingest_ts: datetime) -> CleanRow:
    """แปลง payload ดิบจาก MQTT หนึ่งก้อนให้เป็นแถวพร้อมขึ้น stg หรือถูกปฏิเสธ

    Raises:
        RowRejected: แถวนั้นไม่มี identity, timestamp หรือ msg_id ที่ใช้งานได้
    """
    spec = KIND_SPECS.get(kind)
    if spec is None:
        raise RowRejected(f"ไม่รู้จักชนิดข้อมูล {kind!r}")
    if not isinstance(payload, dict):
        raise RowRejected("payload ไม่ใช่ object")

    asset_code = payload.get(spec.id_field)
    if not asset_code:
        raise RowRejected(f"ไม่มี field ระบุตัวตน {spec.id_field!r}")
    if not payload.get("ts"):
        raise RowRejected("ไม่มี field 'ts'")

    msg_id = payload.get("msg_id") or payload.get("billing_id")
    if not msg_id:
        raise RowRejected("ไม่มี msg_id จึงตัดข้อมูลซ้ำไม่ได้")

    flags: list[str] = []
    event_ts = _parse_timestamp(payload["ts"])

    # นาฬิกาคลาด: อุปกรณ์ที่รายงานเวลาอนาคตจะทำให้ลำดับ time-series เสีย
    # จึงติด flag ไว้แล้วตรึงเวลาเป็นเวลาที่เรารับข้อความจริง
    if event_ts > ingest_ts + timedelta(seconds=60):
        flags.append("FUTURE_TIMESTAMP")
        event_ts = ingest_ts

    lag_seconds = max(0.0, (ingest_ts - event_ts).total_seconds())
    is_late = lag_seconds > settings.stale_telemetry_seconds
    if is_late:
        flags.append("LATE_ARRIVAL")

    measures: dict[str, float | None] = {}
    for name, rule in spec.ranges.items():
        if name not in payload:
            measures[name] = None
            if name in spec.core_measures and "MISSING_MEASURE" not in flags:
                flags.append("MISSING_MEASURE")
            continue

        value = _coerce_number(payload[name], flags)
        if value is None:
            measures[name] = None
            if "NULL_MEASURE" not in flags:
                flags.append("NULL_MEASURE")
            continue

        if value < 0 and not rule.allow_negative:
            measures[name] = None
            if "NEGATIVE_VALUE" not in flags:
                flags.append("NEGATIVE_VALUE")
            continue

        if value < rule.low or value > rule.high:
            # ค่าที่หลุดช่วงคือความผิดพลาดของการ scale หรือเซ็นเซอร์
            # ทิ้งเฉพาะค่านั้นทิ้งไป แถวยังใช้ได้ ดีกว่าปล่อยให้ไปทำค่าเฉลี่ยทุกตัวพัง
            measures[name] = None
            if "OUT_OF_RANGE" not in flags:
                flags.append("OUT_OF_RANGE")
            continue

        measures[name] = value

    status = None
    if spec.has_status:
        status = payload.get("status")
        if status not in VALID_PUMP_STATUSES:
            flags.append("UNKNOWN_STATUS")
            status = status or "UNKNOWN"

    alarm_code = "NONE"
    if spec.has_alarm:
        alarm_code = payload.get("alarm") or "UNKNOWN"
        if alarm_code not in KNOWN_ALARMS:
            flags.append("UNKNOWN_ALARM")
            alarm_code = "UNKNOWN"

    context = {name: _norm(payload.get(name)) for name in spec.context_fields}

    dq_score = max(0.0, 1.0 - sum(FLAG_PENALTY.get(f, 0.05) for f in flags))

    # ถือว่าแถวใช้ไม่ได้ ถ้าค่าวัดหลักไม่เหลือรอดจากการตรวจแม้แต่ตัวเดียว
    is_valid = any(measures.get(name) is not None for name in spec.core_measures)

    extras: dict = {}
    if kind == "ami":
        # flag ที่มาตรรายงานเอง เก็บแยกจาก dq_flags เพราะเป็นข้อมูล ไม่ใช่ข้อบกพร่องของข้อมูล
        raw_flags = payload.get("meter_flags")
        extras["meter_flags"] = [str(f) for f in raw_flags] if isinstance(raw_flags, list) else []
        extras["customer_type"] = _norm(payload.get("customer_type"))

    return CleanRow(
        kind=kind,
        msg_id=str(msg_id),
        event_ts=event_ts,
        ingest_ts=ingest_ts,
        asset_code=str(asset_code).strip().upper(),
        context=context,
        measures=measures,
        status=status,
        alarm_code=alarm_code,
        raw_id=raw_id,
        lag_seconds=lag_seconds,
        is_late=is_late,
        dq_flags=flags,
        dq_score=round(dq_score, 4),
        is_valid=is_valid,
        extras=extras,
    )


def _norm(value) -> str | None:
    if value in (None, ""):
        return None
    return str(value).strip().upper()


def evaluate_quality_limits(row: CleanRow) -> tuple[dict[str, bool | None], list[str]]:
    """เทียบค่าคุณภาพน้ำกับเกณฑ์ คืนผลรายพารามิเตอร์และรายการรหัสที่ไม่ผ่าน

    ค่าที่เป็น None (เซ็นเซอร์ไม่ส่ง หรือถูกตัดเพราะหลุดช่วง) ให้ผลเป็น None
    ไม่ใช่ False เพราะ "ไม่รู้" ต่างจาก "ไม่ผ่าน" และการนับ compliance ต้องไม่รวมมันเข้าไป
    """
    from .config import QUALITY_LIMITS

    results: dict[str, bool | None] = {}
    violations: list[str] = []
    for limit in QUALITY_LIMITS:
        value = row.measure(limit.column)
        if value is None:
            results[limit.param] = None
            continue
        ok = True
        if limit.min_value is not None and value < limit.min_value:
            ok = False
        if limit.max_value is not None and value > limit.max_value:
            ok = False
            if limit.param == "chlorine":
                violations.append("HIGH_CHLORINE")
        if not ok and limit.violation_code not in violations:
            if not (limit.param == "chlorine" and "HIGH_CHLORINE" in violations):
                violations.append(limit.violation_code)
        results[limit.param] = ok

    checked = [v for v in results.values() if v is not None]
    results["all"] = all(checked) if checked else None
    return results, violations
