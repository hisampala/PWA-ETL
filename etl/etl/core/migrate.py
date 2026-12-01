"""SQL migration ที่รันซ้ำได้ (idempotent)

ไฟล์ใน `sql/` ถูกรันตามลำดับชื่อไฟล์ ทุกครั้งที่ service start
ทุกคำสั่งเขียนให้รันซ้ำได้ (IF NOT EXISTS / ON CONFLICT) ทำให้ schema ของ warehouse
สร้างใหม่ได้เหมือนเดิมทุกครั้ง โดยไม่ต้องมีตารางเก็บสถานะ migration ที่อาจหลุดจากของจริง

continuous aggregate และ policy ของ TimescaleDB รันใน transaction ไม่ได้
จึงต้องรันบน connection แบบ autocommit ทีละคำสั่ง
"""

from __future__ import annotations

import pathlib
import re

import psycopg

from . import db
from .logging_setup import get_logger

log = get_logger(__name__)

SQL_DIR = pathlib.Path(__file__).resolve().parent.parent.parent / "sql"

# การรัน migration ซ้ำอาจเจอ object ที่มีอยู่แล้วในรูปแบบที่ IF NOT EXISTS ครอบไม่ได้
# error กลุ่มนี้ข้ามได้อย่างปลอดภัย
_IGNORABLE = (
    "already exists",
    "already a hypertable",
    "is already compressed",
    "already has",
    "duplicate key value violates unique constraint",
    # pg_stat_statements ต้องถูกโหลดผ่าน shared_preload_libraries ก่อน (ดู compose.yaml)
    # ถ้าใครรันด้วยคอนฟิก Postgres ของตัวเองที่ไม่ได้โหลดไว้ ให้ข้ามไป
    # เพราะเป็นส่วนขยายสำหรับวัดผล ไม่ใช่สิ่งที่ pipeline ต้องใช้ทำงาน
    "shared_preload_libraries",
)


# CREATE INDEX IF NOT EXISTS ... ON schema.table
# Postgres ขอ lock ตารางก่อนแล้วค่อยเช็กว่ามี index แล้วหรือไม่ บน hypertable จึงรอ lock จาก
# policy_compression() ได้นานหลายนาที ทั้งที่ index มีอยู่แล้ว และ INSERT ของ Node-RED ต่อคิวค้างตามไป
# (วัดเมื่อ 2026-11-29: migration ค้าง 2+ นาที, INSERT ค้าง 25 session)
# จึงเช็กด้วย to_regclass ก่อน ซึ่งไม่ขอ lock ตาราง ถ้ามีแล้วข้ามได้เลย
_CREATE_INDEX_RX = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+(\w+)\s+ON\s+(?:ONLY\s+)?(\w+)\.\w+",
    re.IGNORECASE,
)


def _index_exists(conn: psycopg.Connection, stmt: str) -> bool:
    m = _CREATE_INDEX_RX.match(stmt)
    if not m:
        return False
    row = conn.execute("SELECT to_regclass(%s) AS oid", (f"{m.group(2)}.{m.group(1)}",)).fetchone()
    return bool(row and row["oid"] is not None)


def _split_statements(text: str) -> list[str]:
    """ตัดคำสั่งด้วย semicolon โดยไม่ตัดอันที่อยู่ในบล็อก dollar-quoted ($$ ... $$)"""
    statements: list[str] = []
    buf: list[str] = []
    dollar_tag: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if dollar_tag is None:
            m = re.match(r"\$[A-Za-z_]*\$", text[i:])
            if m:
                dollar_tag = m.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue
            if ch == ";":
                statements.append("".join(buf))
                buf = []
                i += 1
                continue
        elif text.startswith(dollar_tag, i):
            buf.append(dollar_tag)
            i += len(dollar_tag)
            dollar_tag = None
            continue
        buf.append(ch)
        i += 1
    if "".join(buf).strip():
        statements.append("".join(buf))
    return [s.strip() for s in statements if s.strip() and not _is_comment_only(s)]


def _is_comment_only(stmt: str) -> bool:
    return all(not line.strip() or line.strip().startswith("--") for line in stmt.splitlines())


def run() -> None:
    files = sorted(SQL_DIR.glob("*.sql"))
    if not files:
        raise RuntimeError(f"no migration files found in {SQL_DIR}")

    with db.autocommit() as conn:
        for path in files:
            statements = _split_statements(path.read_text(encoding="utf-8"))
            applied = skipped = 0
            for stmt in statements:
                if _index_exists(conn, stmt):
                    skipped += 1
                    continue
                try:
                    conn.execute(stmt)
                    applied += 1
                except psycopg.Error as exc:
                    message = str(exc).lower()
                    if any(token in message for token in _IGNORABLE):
                        skipped += 1
                        continue
                    log.error("migration %s failed on statement:\n%s", path.name, stmt[:400])
                    raise
            log.info("migration %-32s applied=%d skipped=%d", path.name, applied, skipped)

        # continuous aggregate ถูกสร้างด้วย WITH NO DATA เพื่อให้ start เร็ว
        # ถ้ายังว่างอยู่ ค่อย backfill ให้ครั้งเดียวที่นี่
        _bootstrap_caggs(conn)


def _bootstrap_caggs(conn: psycopg.Connection) -> None:
    caggs = [
        ("dw.cagg_pump_1m", "dw.fact_pump_telemetry", "event_ts"),
        ("dw.cagg_pump_5m", "dw.fact_pump_telemetry", "event_ts"),
        # ต้องอยู่หลัง cagg_pump_5m เพราะซ้อนอยู่บนตัวนั้น
        ("dw.cagg_pump_1h_roll", "dw.cagg_pump_5m", "bucket"),
        ("dw.cagg_pump_1h", "dw.fact_pump_telemetry", "event_ts"),
        ("dw.cagg_dma_flow_1m", "dw.fact_dma_flow", "event_ts"),
        ("dw.cagg_dma_inlet_5m", "dw.fact_dma_flow", "event_ts"),
        ("dw.cagg_dma_flow_1h", "dw.fact_dma_flow", "event_ts"),
        ("dw.cagg_quality_1h", "dw.fact_water_quality", "event_ts"),
        ("stg.cagg_ingest_lag_1m", "stg.pump_telemetry", "event_ts"),
    ]
    for view, source, ts_col in caggs:
        # ถามแค่ว่า "มีแถวไหม" ไม่ใช่ "มีกี่แถว"
        # cagg เป็น real-time view คือรวมส่วนที่ materialize แล้วกับส่วนที่คำนวณสด
        # count(*) จึงสแกนทั้ง fact ที่อยู่ข้างใต้ วัดเมื่อ 2026-11-29: คำสั่งเดียว
        # ใช้เวลา 613 วินาที และ `_bootstrap_caggs` เรียก 9 ครั้งทุกครั้งที่ migrate
        # ทำให้ทุกการ restart และทุก `make migrate` ลากเครื่องลงไปด้วย
        # LIMIT 1 หยุดทันทีที่พบแถวแรก
        row = conn.execute(f"SELECT 1 AS n FROM {view} LIMIT 1").fetchone()
        if row:
            continue
        src = conn.execute(f"SELECT min({ts_col}) AS lo FROM {source}").fetchone()
        if not src or src["lo"] is None:
            continue
        log.info("backfilling continuous aggregate %s", view)
        conn.execute(f"CALL refresh_continuous_aggregate('{view}', NULL, NULL)")
