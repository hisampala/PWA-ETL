"""นิยามของ 5 สายข้อมูลวัด: ชนิด ตารางต้นทาง ตารางปลายทาง และคอลัมน์

โครงของงานเหมือนกันหมด แต่ละสายกำหนดเฉพาะ "ชนิดข้อมูล, ตารางต้นทาง, คำสั่ง insert"
"""

from __future__ import annotations

from dataclasses import dataclass

from ...core.bulkload import Col
from ...transform.quality import KIND_SPECS

_TAIL_COLS: tuple[Col, ...] = (
    Col("raw_id", "raw_id", "int8"),
    Col("lag_seconds", "lag_seconds", "float8"),
    Col("is_late", "is_late", "bool"),
    Col("dq_flags", "dq_flags", "text", is_array=True),
    Col("dq_score", "dq_score", "float8"),
    Col("is_valid", "is_valid", "bool"),
)


def _measure_cols(kind: str) -> tuple[Col, ...]:
    """ชื่อค่าวัดใน `KIND_SPECS` ตรงกับชื่อคอลัมน์ใน stg ทุกตัว จึงสร้างจากสเปกได้"""
    return tuple(
        Col(name, name, "float8") for name in KIND_SPECS[kind].ranges
    )


@dataclass(frozen=True)
class FeedSpec:
    job: str
    kind: str
    raw_table: str
    target: str
    head: tuple[Col, ...]
    conflict: str = "(msg_id, event_ts)"

    @property
    def columns(self) -> tuple[Col, ...]:
        return self.head + _measure_cols(self.kind) + _TAIL_COLS


_COMMON_HEAD = (
    # msg_id ใน stg เป็นชนิด uuid ไม่ใช่ text จึงต้อง cast array ให้ตรงชนิดคอลัมน์
    # PostgreSQL ไม่แปลง text เป็น uuid ให้เองในคำสั่ง INSERT
    Col("msg_id", "msg_id", "uuid"),
    Col("event_ts", "event_ts", "timestamptz"),
    Col("ingest_ts", "ingest_ts", "timestamptz"),
)

FEEDS: dict[str, FeedSpec] = {
    "stage_pump_telemetry": FeedSpec(
        job="stage_pump_telemetry", kind="pump",
        raw_table="raw.pump_telemetry", target="stg.pump_telemetry",
        head=_COMMON_HEAD + (
            Col("device_code", "asset_code", "text"),
            Col("station_code", "ctx_station_id", "text"),
            Col("dma_code", "ctx_dma_id", "text"),
            Col("area_code", "ctx_area_id", "text"),
            Col("status", "status", "text"),
            Col("alarm_code", "alarm_code", "text"),
        ),
    ),
    "stage_dma_flow": FeedSpec(
        job="stage_dma_flow", kind="dma_flow",
        raw_table="raw.dma_flow", target="stg.dma_flow",
        head=_COMMON_HEAD + (
            Col("dma_code", "asset_code", "text"),
            Col("area_code", "ctx_area_id", "text"),
        ),
    ),
    "stage_reservoir": FeedSpec(
        job="stage_reservoir", kind="reservoir",
        raw_table="raw.reservoir", target="stg.reservoir",
        head=_COMMON_HEAD + (
            Col("reservoir_code", "asset_code", "text"),
            Col("dma_code", "ctx_dma_id", "text"),
        ),
    ),
    "stage_water_quality": FeedSpec(
        job="stage_water_quality", kind="water_quality",
        raw_table="raw.water_quality", target="stg.water_quality",
        head=_COMMON_HEAD + (
            Col("point_code", "asset_code", "text"),
            Col("dma_code", "ctx_dma_id", "text"),
            Col("area_code", "ctx_area_id", "text"),
        ),
    ),
    "stage_ami_readings": FeedSpec(
        job="stage_ami_readings", kind="ami",
        raw_table="raw.ami_reading", target="stg.ami_reading",
        head=_COMMON_HEAD + (
            Col("meter_code", "asset_code", "text"),
            Col("dma_code", "ctx_dma_id", "text"),
            Col("customer_type", "customer_type", "text"),
        ),
    ),
}

PIPELINES: dict[str, object] = {}
INSERT_SQL: dict[str, str] = {}


def columns_for(spec: FeedSpec) -> tuple[Col, ...]:
    """ลำดับคอลัมน์ที่ส่งลงตาราง

    `meter_flags` ของสาย AMI เป็นคอลัมน์ array ที่อุปกรณ์รายงานมาเอง ไม่ใช่ค่าวัด
    จึงไม่อยู่ใน `KIND_SPECS` ต้องแทรกหลังค่าวัดให้ตรงลำดับเดิมของตาราง
    """
    cols = spec.columns
    if spec.kind == "ami":
        # ต้องอยู่หลังค่าวัด ให้ตรงกับลำดับเดิมของตาราง
        measures = len(_measure_cols(spec.kind))
        head_len = len(spec.head)
        flags = (Col("meter_flags", "meter_flags", "text", is_array=True),)
        cols = cols[: head_len + measures] + flags + cols[head_len + measures :]
    return cols
