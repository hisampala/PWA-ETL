"""ส่ง DataFrame หนึ่งก้อนลงตารางด้วยคำสั่งเดียว

เหตุผลที่ต้องมีโมดูลนี้ วัดจาก `pg_stat_statements` เมื่อ 2026-11-29

    INSERT INTO stg.pump_telemetry | 1,792 s | 723,693 calls | 541,483 rows

จำนวน call มากกว่าจำนวนแถว เพราะเดิมส่ง INSERT ทีละแถว ต้นทุนจึงเป็นค่า round trip
กับค่าวางแผนคำสั่ง ไม่ใช่ค่าการเขียนข้อมูล

วิธีที่ใช้คือส่งคอลัมน์ละหนึ่ง array แล้วให้ `unnest` คลายกลับเป็นแถวในฐานข้อมูล
หนึ่ง batch = หนึ่งคำสั่ง = หนึ่ง round trip และยังใช้ `ON CONFLICT` ได้เหมือนเดิม
(`COPY` เร็วกว่าแต่ใช้ `ON CONFLICT` ไม่ได้ ซึ่งจำเป็นเพราะ job อ่านซ้ำช่วงเผื่อ
ข้อมูลมาช้าทุกรอบ จึงต้องพึ่งการตัดข้อมูลซ้ำที่ระดับคำสั่ง)

คอลัมน์ที่เป็น array เช่น `dq_flags text[]` ส่งผ่าน `unnest` ตรง ๆ ไม่ได้ เพราะ
array ของ array ใน PostgreSQL ต้องเป็นสี่เหลี่ยม (ทุกแถวยาวเท่ากัน) จึงส่งมาเป็น
`text[]` ที่แต่ละช่องเป็นสมาชิกต่อกันด้วยตัวคั่น แล้วแตกด้วย `string_to_array`
ตัวคั่นเป็น US (`chr(31)`) ซึ่งไม่ปรากฏในรหัส flag และไม่ปรากฏใน JSON จากอุปกรณ์
ผลข้างเคียงที่ยอมรับ: list ที่มีสมาชิกเดียวเป็น string ว่างจะกลายเป็น array ว่าง
ซึ่งไม่เกิดกับ `dq_flags` (รหัสคงที่) และไม่เกิดกับ `meter_flags` ที่อุปกรณ์ส่งมา
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .logging_setup import get_logger

log = get_logger(__name__)

# ตัวคั่นสมาชิกของคอลัมน์ชนิด array ระหว่างทาง
ARRAY_SEP = "\x1f"


@dataclass(frozen=True)
class Col:
    """คอลัมน์ปลายทางหนึ่งคอลัมน์

    target   ชื่อคอลัมน์ในตารางปลายทาง
    source   ชื่อคอลัมน์ใน DataFrame
    pg_type  ชนิดของ array ที่ส่งเข้าไป เช่น `text`, `float8`, `timestamptz`
    is_array คอลัมน์ปลายทางเป็น array เอง (ค่าใน DataFrame เป็น list)
    """

    target: str
    source: str
    pg_type: str
    is_array: bool = False


def _column_values(df: pd.DataFrame, col: Col) -> list:
    series = df[col.source]

    if col.is_array:
        return [
            ARRAY_SEP.join(str(x) for x in (v if isinstance(v, list) else []))
            for v in series
        ]

    if col.pg_type in ("float8", "numeric"):
        # NaN ของ pandas คือ "ไม่มีค่า" ต้องกลายเป็น NULL ไม่ใช่ NaN ของ float8
        return [None if pd.isna(v) else float(v) for v in series]

    if col.pg_type == "bool":
        return [None if pd.isna(v) else bool(v) for v in series]

    if col.pg_type in ("int4", "int8"):
        return [None if pd.isna(v) else int(v) for v in series]

    if col.pg_type == "timestamptz":
        return [None if pd.isna(v) else v.to_pydatetime() for v in series]

    return [None if v is None or pd.isna(v) else str(v) for v in series]


def build_sql(target: str, columns: tuple[Col, ...], conflict: str) -> str:
    """สร้างคำสั่ง INSERT ... SELECT FROM unnest(...) หนึ่งคำสั่งต่อหนึ่ง batch"""
    target_cols = ", ".join(c.target for c in columns)
    arrays = ",\n           ".join(f"%({c.source})s::{c.pg_type}[]" for c in columns)
    aliases = ", ".join(c.source for c in columns)
    selects = ", ".join(
        # chr(31) ไม่ใช่ตัวอักษรที่มองเห็น เขียนเป็นฟังก์ชันจึงอ่าน SQL ออก
        # ถ้าฝังอักขระควบคุมลงไปใน string ตรง ๆ คำสั่งจะอ่านไม่ได้และแก้ยาก
        f"CASE WHEN t.{c.source} = '' THEN '{{}}'::text[] "
        f"ELSE string_to_array(t.{c.source}, chr(31)) END"
        if c.is_array else f"t.{c.source}"
        for c in columns
    )
    return (
        f"INSERT INTO {target} ({target_cols})\n"
        f"SELECT {selects}\n"
        f"  FROM unnest(\n           {arrays}\n"
        f"       ) AS t({aliases})\n"
        f"ON CONFLICT {conflict} DO NOTHING"
    )


def insert_frame(conn, sql: str, columns: tuple[Col, ...], df: pd.DataFrame) -> int:
    """ส่งทุกแถวของ df ด้วยคำสั่งเดียว คืนจำนวนแถวที่เขียนลงจริง"""
    if df.empty:
        return 0
    params = {c.source: _column_values(df, c) for c in columns}
    return conn.execute(sql, params).rowcount or 0
