"""raw -> stg: แปลงชนิด ตรวจสอบ และตัดข้อมูลซ้ำ

ที่นี่เป็นจุดเดียวที่ JSON ไร้ชนิดกลายเป็นคอลัมน์ที่มีชนิดชัดเจน
ทุก job ขับด้วย watermark และเป็น idempotent การรันช่วงเดิมซ้ำจะอัปเดตบน natural key เดิม
ไม่สร้างแถวซ้ำ

ระบบประปามีข้อมูล 7 สาย โครงของงานเหมือนกันหมด จึงเขียนตัวช่วยกลางตัวเดียว
แล้วแต่ละสายกำหนดเฉพาะ "ชนิดข้อมูล, ตารางต้นทาง, คำสั่ง insert และวิธีแปลงเป็น tuple"
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd
from psycopg.types.json import Json

from .. import db, runlog
from ..bulkload import Col, build_sql, insert_frame
from ..config import settings
from ..logging_setup import get_logger
from ..pipeline import REJECT_COL
from ..quality import KIND_SPECS
from ..transforms import build_pipeline

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# 5 สายข้อมูลวัด: โครงเดียวกันทั้งหมด ต่างกันแค่ปลายทางและชื่อคอลัมน์
# ---------------------------------------------------------------------------
# การแปลงข้อมูลอยู่ใน `transforms.build_pipeline` ซึ่งทำทั้ง batch พร้อมกันด้วย pandas
# ไม่ใช่วนลูปทีละแถวแบบเดิม และส่งลงฐานข้อมูลด้วยคำสั่งเดียวผ่าน `bulkload`
#
# `quality.clean` ยังอยู่เป็นฉบับอ้างอิงของกฎทุกข้อ `etl.parity` เทียบสองทาง
# บนข้อมูลจริงและบนเคสที่สร้างขึ้น ต้องตรงกันทุกแถวทุกคอลัมน์
# 3 สายที่เหลือ (billing, เหตุการณ์, ใบสั่งงาน) ยังใช้ทางเดิม เพราะรูปร่างข้อมูลต่างกัน
# และปริมาณน้อยกว่าสองอันดับ (43–1,000 แถวต่อรอบ เทียบกับ 20,000 แถวของสายวัด)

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

_PIPELINES: dict[str, object] = {}
_SQL: dict[str, str] = {}


def _columns_for(spec: FeedSpec) -> tuple[Col, ...]:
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


def _stage_measures(job_name: str) -> None:
    """ยกข้อมูลวัดจากชั้น raw ขึ้นชั้น stg หนึ่งสาย

    ขอบเขตของ batch, watermark และ dead letter อยู่ที่นี่
    การแปลงและการตรวจคุณภาพอยู่ใน pipeline การเขียนลงฐานข้อมูลอยู่ใน bulkload
    """
    spec = FEEDS[job_name]
    if job_name not in _PIPELINES:
        _PIPELINES[job_name] = build_pipeline(spec.kind)
        _SQL[job_name] = build_sql(spec.target, _columns_for(spec), spec.conflict)

    with runlog.job_run(job_name) as ctx:
        window_from = runlog.read_window(job_name, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job_name, spec.raw_table, "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            f"""
            SELECT raw_id, ingest_ts, topic, payload
              FROM {spec.raw_table}
             WHERE ingest_ts > %s AND ingest_ts <= %s
             ORDER BY ingest_ts
            """,
            (window_from, hi),
        )
        ctx.rows_read = len(rows)
        if not rows:
            ctx.watermark_to = hi
            runlog.set_watermark(job_name, hi)
            return

        result = _PIPELINES[job_name].run(pd.DataFrame(rows))

        for _, bad in result.rejected.iterrows():
            ctx.rows_rejected += 1
            runlog.dead_letter(
                spec.raw_table, int(bad["raw_id"]), bad["topic"],
                str(bad[REJECT_COL]), bad["payload"],
            )

        inserted = 0
        if result.n_rows:
            with db.transaction() as conn:
                inserted = insert_frame(conn, _SQL[job_name], _columns_for(spec), result.rows)

        ctx.rows_written = inserted
        ctx.bump("duplicates_skipped", max(0, result.n_rows - inserted))

        # นับ flag แต่ละชนิดจากทั้ง batch รอบเดียว
        if result.n_rows:
            counts = result.rows["dq_flags"].explode().value_counts(dropna=True)
            for flag, count in counts.items():
                ctx.add_metric(str(flag).lower(), int(count))

        slow = result.slowest()
        if slow is not None:
            ctx.add_metric(f"step_{slow.name}_ms", slow.duration_ms)

        ctx.watermark_to = hi
        runlog.set_watermark(job_name, hi)


def stage_pump_telemetry() -> None:
    """ยกข้อมูลเครื่องสูบจากชั้นรับข้อมูลดิบขึ้นชั้นเตรียมข้อมูล"""
    _stage_measures("stage_pump_telemetry")


def stage_dma_flow() -> None:
    """ส่งข้อมูลน้ำเข้า DMA และแรงดันบริการต่อไปยัง stg — เป็นฐานของ water balance ทั้งหมด"""
    _stage_measures("stage_dma_flow")


def stage_reservoir() -> None:
    """ส่งข้อมูลระดับน้ำในถังเก็บน้ำใสต่อไปยัง stg"""
    _stage_measures("stage_reservoir")


def stage_water_quality() -> None:
    """ส่งผลวัดคุณภาพน้ำต่อไปยัง stg — การเทียบเกณฑ์ทำในขั้น fact"""
    _stage_measures("stage_water_quality")


def stage_ami_readings() -> None:
    """ส่งค่าอ่านมาตรวัดน้ำผู้ใช้ต่อไปยัง stg"""
    _stage_measures("stage_ami_readings")



# ------------------------------------------- ปริมาณน้ำจำหน่าย

def stage_dma_billing() -> None:
    """ส่งปริมาณน้ำจำหน่ายของแต่ละ DMA ต่อไปยัง stg

    ข้อมูลนี้มาจากระบบ billing ซึ่งคิดจากผู้ใช้น้ำทั้ง DMA ไม่ใช่จากมาตร AMI ที่สุ่มมา
    จึงเป็นตัวตั้งด้าน "น้ำจำหน่าย" ของ water balance
    """
    job = "stage_dma_billing"
    with runlog.job_run(job) as ctx:
        window_from = runlog.read_window(job, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job, "raw.dma_billing", "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            """
            SELECT raw_id, ingest_ts, topic, payload
              FROM raw.dma_billing
             WHERE ingest_ts > %s AND ingest_ts <= %s
             ORDER BY ingest_ts
            """,
            (window_from, hi),
        )
        ctx.rows_read = len(rows)
        if not rows:
            ctx.watermark_to = hi
            runlog.set_watermark(job, hi)
            return

        prepared: list[tuple] = []
        for row in rows:
            p = row["payload"]
            if not (p.get("billing_id") and p.get("dma_id") and p.get("ts")):
                ctx.rows_rejected += 1
                runlog.dead_letter("raw.dma_billing", row["raw_id"], row["topic"],
                                   "ข้อมูล billing ไม่ครบ", p)
                continue
            prepared.append(
                (
                    p["billing_id"],
                    _ts(p["ts"]),
                    str(p["dma_id"]).upper(),
                    float(p.get("billed_m3") or 0),
                    float(p.get("unbilled_authorized_m3") or 0),
                    int(p.get("active_connections") or 0),
                )
            )

        if prepared:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO stg.dma_billing
                        (billing_id, event_ts, dma_code, billed_m3,
                         unbilled_authorized_m3, active_connections)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (billing_id) DO NOTHING
                    """,
                    prepared,
                )
                ctx.rows_written = max(0, cur.rowcount or 0)

        ctx.watermark_to = hi
        runlog.set_watermark(job, hi)


# --------------------------------------------------- เหตุการณ์และใบสั่งงาน

def stage_events() -> None:
    """ส่งเหตุการณ์เปลี่ยนสถานะและ alarm ต่อไปยัง stg

    ครอบทุกชนิดสินทรัพย์ ไม่ใช่แค่เครื่องสูบ: DMA ถังเก็บน้ำ และจุดเก็บตัวอย่าง
    ก็ยก alarm ของตัวเองขึ้นมาทางสายเดียวกัน ข้อมูลชุดนี้เป็นตัวสร้าง fact ช่วง alarm
    """
    job = "stage_events"
    with runlog.job_run(job) as ctx:
        window_from = runlog.read_window(job, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job, "raw.device_event", "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            """
            SELECT raw_id, ingest_ts, topic, payload
              FROM raw.device_event
             WHERE ingest_ts > %s AND ingest_ts <= %s
             ORDER BY ingest_ts
            """,
            (window_from, hi),
        )
        ctx.rows_read = len(rows)
        if not rows:
            ctx.watermark_to = hi
            runlog.set_watermark(job, hi)
            return

        prepared: list[tuple] = []
        for row in rows:
            p = row["payload"]
            if not (p.get("event_id") and p.get("device_id") and p.get("ts") and p.get("event_type")):
                ctx.rows_rejected += 1
                runlog.dead_letter("raw.device_event", row["raw_id"], row["topic"],
                                   "เหตุการณ์ไม่ครบ field ที่จำเป็น", p)
                continue
            prepared.append(
                (
                    p["event_id"],
                    _ts(p["ts"]),
                    str(p["device_id"]).upper(),
                    str(p.get("asset_kind") or "PUMP").upper(),
                    p["event_type"],
                    p.get("alarm_code"),
                    p.get("severity"),
                    p.get("from_status"),
                    p.get("to_status"),
                    Json(p.get("detail") or {}),
                )
            )

        if prepared:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO stg.device_event
                        (event_id, event_ts, device_code, asset_kind, event_type,
                         alarm_code, severity, from_status, to_status, detail)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (event_id) DO NOTHING
                    """,
                    prepared,
                )
                ctx.rows_written = max(0, cur.rowcount or 0)

        ctx.watermark_to = hi
        runlog.set_watermark(job, hi)


def stage_work_orders() -> None:
    """ส่งใบสั่งงานซ่อมจาก CMMS ต่อไปยัง stg

    ใบสั่งงานหนึ่งใบถูกส่งหลายครั้งตามสถานะ OPEN -> IN_PROGRESS -> CLOSED
    จึงใช้ upsert บนเลขที่ใบสั่งงานเป็น key
    """
    job = "stage_work_orders"
    with runlog.job_run(job) as ctx:
        window_from = runlog.read_window(job, grace_seconds=settings.raw_grace_seconds)
        ctx.watermark_from = window_from

        # ขอบบนของ batch เป็นเวลา ไม่ใช่ LIMIT จำนวนแถว เหตุผลที่ runlog.batch_bound
        hi, _ = runlog.batch_bound(job, "raw.work_order", "ingest_ts", window_from)
        if hi is None:
            ctx.rows_read = 0
            return

        rows = db.fetch_all(
            """
            SELECT raw_id, ingest_ts, topic, payload
              FROM raw.work_order
             WHERE ingest_ts > %s AND ingest_ts <= %s
             ORDER BY ingest_ts
            """,
            (window_from, hi),
        )
        ctx.rows_read = len(rows)
        if not rows:
            ctx.watermark_to = hi
            runlog.set_watermark(job, hi)
            return

        prepared: list[tuple] = []
        for row in rows:
            p = row["payload"]
            if not (p.get("wo_number") and p.get("asset_id") and p.get("opened_at")):
                ctx.rows_rejected += 1
                runlog.dead_letter("raw.work_order", row["raw_id"], row["topic"],
                                   "ใบสั่งงานไม่ครบ field ที่จำเป็น", p)
                continue
            prepared.append(
                (
                    p["wo_number"],
                    str(p["asset_id"]).upper(),
                    str(p.get("asset_kind") or "PUMP").upper(),
                    _norm(p.get("dma_id")),
                    p.get("wo_type") or "CORRECTIVE",
                    p.get("priority"),
                    p.get("alarm_code"),
                    _ts(p["opened_at"]),
                    _ts(p.get("started_at")),
                    _ts(p.get("closed_at")),
                    p.get("labor_hours"),
                    p.get("part_cost_thb"),
                    p.get("labor_cost_thb"),
                    p.get("water_saved_m3_day"),
                    p.get("status") or "OPEN",
                )
            )

        if prepared:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO stg.work_order
                        (wo_number, asset_code, asset_kind, dma_code, wo_type, priority,
                         alarm_code, opened_at, started_at, closed_at, labor_hours,
                         part_cost_thb, labor_cost_thb, water_saved_m3_day, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (wo_number) DO UPDATE SET
                        started_at         = COALESCE(EXCLUDED.started_at, stg.work_order.started_at),
                        closed_at          = COALESCE(EXCLUDED.closed_at,  stg.work_order.closed_at),
                        labor_hours        = COALESCE(EXCLUDED.labor_hours, stg.work_order.labor_hours),
                        part_cost_thb      = COALESCE(EXCLUDED.part_cost_thb, stg.work_order.part_cost_thb),
                        labor_cost_thb     = COALESCE(EXCLUDED.labor_cost_thb, stg.work_order.labor_cost_thb),
                        water_saved_m3_day = COALESCE(EXCLUDED.water_saved_m3_day, stg.work_order.water_saved_m3_day),
                        status             = EXCLUDED.status,
                        loaded_at          = now()
                    """,
                    prepared,
                )
                ctx.rows_written = max(0, cur.rowcount or 0)

        ctx.watermark_to = hi
        runlog.set_watermark(job, hi)


def _ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _norm(value) -> str | None:
    if value in (None, ""):
        return None
    return str(value).strip().upper()
