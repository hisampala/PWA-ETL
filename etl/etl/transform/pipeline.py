"""pipeline แบบ DataFrame สำหรับชั้น raw -> stg

ทำไมชั้นนี้ใช้ pandas ขณะที่ชั้น dw และ mart ไม่ใช้
----------------------------------------------------
งานของชั้น `stg` คือตีความ payload JSON ทีละก้อน แปลงชนิด ตรวจช่วงค่า และให้คะแนน
คุณภาพ เป็นงานที่ทำทีละแถวโดยธรรมชาติ และขนาดงานถูกกั้นด้วย `batch_size` อยู่แล้ว
(5,000 แถว = ไม่กี่ MB) จึงอยู่ในหน่วยความจำได้สบาย

ส่วนชั้น `dw` และ `mart` ยังเป็น SQL ทั้งหมด เพราะงานที่นั่นคือ join dimension
หน้าต่างเลื่อน 90 ค่าวัด และ upsert หลายล้านแถว ซึ่งถ้าดึงเข้ามาใน Python
จะต้องขนข้อมูลข้ามสาย วัดไว้เมื่อ 2026-11-29: คำสั่งเดียวของ fact pump
กิน 2,251,866 แถวต่อ 373 รอบ ขนาดนั้นเข้า DataFrame ไม่ได้บนโควตา 4 GB

เหตุที่เปลี่ยนมาใช้ pandas ที่ชั้นนี้ วัดจาก `pg_stat_statements` เมื่อ 2026-11-29

    INSERT INTO stg.pump_telemetry | 1,792 s | 723,693 calls | 541,483 rows

จำนวน call มากกว่าจำนวนแถว เพราะเดิมวนลูป Python แล้วส่ง INSERT ทีละแถว
pipeline นี้แปลงทั้ง batch เป็น DataFrame แล้วส่งลงฐานข้อมูลครั้งเดียวด้วย COPY

สัญญาของแต่ละ step
------------------
step หนึ่งตัวรับ DataFrame คืน DataFrame โดย **ห้ามลบแถว** การปฏิเสธแถวทำด้วยการ
เขียนเหตุผลลงคอลัมน์ `_reject` เท่านั้น แล้ว `Pipeline.run` แยกแถวที่ถูกปฏิเสธออกมา
ตอนท้ายรอบเดียว เพื่อให้

- จำนวนแถวเข้าและออกของทุก step เท่ากันเสมอ ตรวจความถูกต้องได้ง่าย
- เหตุผลที่ถูกปฏิเสธไปอยู่ใน dead letter ได้ครบ ไม่หายไปกลางทาง
- step ถัดไปไม่ต้องกังวลเรื่อง index ที่ขาดหาย
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import pandas as pd

from ..core.logging_setup import get_logger

log = get_logger(__name__)

REJECT_COL = "_reject"

StepFn = Callable[[pd.DataFrame], pd.DataFrame]


@dataclass(frozen=True)
class Step:
    """หนึ่งขั้นของการแปลง ชื่อใช้ใน log และในการวัดเวลา"""

    name: str
    fn: StepFn


@dataclass
class StepStat:
    name: str
    duration_ms: int
    rejected_here: int


@dataclass
class Result:
    """ผลของการรัน pipeline หนึ่งรอบ"""

    rows: pd.DataFrame
    rejected: pd.DataFrame
    steps: list[StepStat] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_rejected(self) -> int:
        return len(self.rejected)

    def slowest(self) -> StepStat | None:
        return max(self.steps, key=lambda s: s.duration_ms, default=None)


class Pipeline:
    """ลำดับ step ที่คงที่ รันซ้ำบน batch ไหนก็ให้ผลเหมือนกัน"""

    def __init__(self, name: str, steps: Sequence[Step]) -> None:
        self.name = name
        self.steps = list(steps)

    def run(self, df: pd.DataFrame) -> Result:
        if REJECT_COL not in df.columns:
            df = df.assign(**{REJECT_COL: pd.Series([None] * len(df), dtype="object")})

        stats: list[StepStat] = []
        before_rejected = int(df[REJECT_COL].notna().sum())
        n_in = len(df)

        for step in self.steps:
            t0 = time.perf_counter()
            df = step.fn(df)
            duration_ms = int((time.perf_counter() - t0) * 1000)

            if len(df) != n_in:
                # step ที่ลบแถวทำให้ dead letter ไม่ครบ และทำให้ตัวเลขที่ log ไว้โกหก
                raise RuntimeError(
                    f"step {step.name!r} ของ pipeline {self.name!r} "
                    f"เปลี่ยนจำนวนแถวจาก {n_in} เป็น {len(df)} "
                    "step ต้องปฏิเสธแถวด้วยคอลัมน์ _reject ไม่ใช่ลบแถว"
                )

            now_rejected = int(df[REJECT_COL].notna().sum())
            stats.append(StepStat(step.name, duration_ms, now_rejected - before_rejected))
            before_rejected = now_rejected

        bad = df[REJECT_COL].notna()
        result = Result(rows=df.loc[~bad].copy(), rejected=df.loc[bad].copy(), steps=stats)

        slow = result.slowest()
        log.debug(
            "pipeline %s: %d แถวผ่าน %d แถวถูกปฏิเสธ step ที่ช้าสุดคือ %s (%d ms)",
            self.name, result.n_rows, result.n_rejected,
            slow.name if slow else "-", slow.duration_ms if slow else 0,
        )
        return result


def reject(df: pd.DataFrame, mask, reason: str) -> pd.DataFrame:
    """ปฏิเสธแถวตาม mask โดยไม่ทับเหตุผลเดิม

    เหตุผลแรกที่เจอคือเหตุผลที่เก็บไว้ ให้ตรงกับลำดับการตรวจของ `quality.clean`
    ซึ่งโยน RowRejected ทันทีที่เจอข้อแรก
    """
    target = mask & df[REJECT_COL].isna()
    if target.any():
        df.loc[target, REJECT_COL] = reason
    return df


def active(df: pd.DataFrame) -> pd.Series:
    """แถวที่ยังไม่ถูกปฏิเสธ — step ถัดไปควรคิดเฉพาะแถวเหล่านี้"""
    return df[REJECT_COL].isna()
