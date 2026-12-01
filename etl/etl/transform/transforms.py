"""step ของ pipeline: payload ดิบหนึ่ง batch -> DataFrame พร้อมขึ้น stg

โมดูลนี้คือ `quality.clean` ที่เขียนใหม่ให้ทำทั้ง batch พร้อมกัน กฎทุกข้อเหมือนเดิม
ทั้งเกณฑ์ช่วงค่า ลำดับของ `dq_flags` การคิด `dq_score` และเงื่อนไข `is_valid`
`quality.clean` ยังอยู่และยังเป็นฉบับอ้างอิง — `tools/parity_stage.py` เทียบผลสองทาง
บนข้อมูลจริงและต้องตรงกันทุกแถวทุกคอลัมน์ก่อนที่ทางนี้จะถูกใช้งาน

ลำดับของ `dq_flags` สำคัญ เพราะเก็บเป็น array และ parity เทียบทีละตำแหน่ง
`quality.clean` ต่อ flag ตามลำดับที่ตรวจพบ จึงต้องสร้างลำดับเดียวกันให้ได้
วิธีที่ใช้คือให้ "เลขเหตุการณ์" กับทุกจุดที่ flag เกิดได้ แล้วเรียงตามเลขนั้น

    0            FUTURE_TIMESTAMP
    1            LATE_ARRIVAL
    2 + 2i       CAST_COERCED           ของค่าวัดลำดับที่ i
    3 + 2i       MISSING / NULL / NEGATIVE / OUT_OF_RANGE  ของค่าวัดลำดับที่ i
    2 + 2n       UNKNOWN_STATUS
    3 + 2n       UNKNOWN_ALARM

flag หนึ่งชนิดติดได้ครั้งเดียว เลขที่ใช้เรียงจึงเป็นเลขเหตุการณ์ **ต่ำสุด** ของชนิดนั้น
ตรงกับ `quality.clean` ที่ append เฉพาะครั้งแรก
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd

from ..core.config import VALID_PUMP_STATUSES, settings
from .pipeline import REJECT_COL, Pipeline, Step, active, reject
from .quality import FLAG_PENALTY, KIND_SPECS, KNOWN_ALARMS

# ลำดับคงที่ของ flag ที่ใช้เป็นคอลัมน์ของเมทริกซ์เลขเหตุการณ์
FLAG_ORDER = (
    "FUTURE_TIMESTAMP",
    "LATE_ARRIVAL",
    "CAST_COERCED",
    "MISSING_MEASURE",
    "NULL_MEASURE",
    "NEGATIVE_VALUE",
    "OUT_OF_RANGE",
    "UNKNOWN_STATUS",
    "UNKNOWN_ALARM",
)
_FLAG_INDEX = {name: i for i, name in enumerate(FLAG_ORDER)}
_PENALTY = np.array([FLAG_PENALTY.get(f, 0.05) for f in FLAG_ORDER], dtype=float)

# string ที่ float() แปลงได้แต่ได้ค่าที่ไม่ใช่จำนวนจำกัด pd.to_numeric ให้ NaN เหมือน
# string ที่แปลงไม่ได้ ต้องแยกสองกรณีนี้ เพราะกรณีแรกติด CAST_COERCED และนับเป็นค่าที่มี
# (ผลคือ is_valid เป็นจริง) ส่วนกรณีหลังเป็น NULL_MEASURE
_NONFINITE_TEXT = {
    "nan", "+nan", "-nan",
    "inf", "+inf", "-inf",
    "infinity", "+infinity", "-infinity",
}

_MISSING = object()


def _field(payloads: list, name: str) -> list:
    """ค่าของ field หนึ่งทุกแถว ใช้ sentinel แยก "ไม่มี key" จาก "มี key แต่เป็น null" """
    return [p.get(name, _MISSING) for p in payloads]


def _coerce_field(values: list) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """แปลงค่าหนึ่ง field ของทั้ง batch ตามกฎของ `quality._coerce_number`

    คืน (number, present, coerced_from_str, parse_ok)

    - `present`           มี key นี้ใน payload
    - `coerced_from_str`  ค่าเดิมเป็น string และแปลงเป็นตัวเลขได้ -> CAST_COERCED
    - `parse_ok`          ได้ตัวเลขออกมา (bool ไม่นับเป็นตัวเลข ตรงกับฉบับอ้างอิง)
    """
    present = np.fromiter((v is not _MISSING for v in values), dtype=bool, count=len(values))
    is_bool = np.fromiter((type(v) is bool for v in values), dtype=bool, count=len(values))
    is_str = np.fromiter((type(v) is str for v in values), dtype=bool, count=len(values))

    # bool และ sentinel ต้องกลายเป็น None ก่อน ไม่งั้น to_numeric แปลง True เป็น 1
    feed = [None if (v is _MISSING or type(v) is bool) else v for v in values]
    number = pd.to_numeric(pd.Series(feed, dtype="object"), errors="coerce").to_numpy(dtype=float)

    finite_parse = ~np.isnan(number)
    # "nan" และ "inf" แปลงได้แต่ to_numeric ให้ NaN จึงต้องตรวจจากตัวหนังสือเอง
    text_nonfinite = np.zeros(len(values), dtype=bool)
    if is_str.any():
        for i in np.flatnonzero(is_str & ~finite_parse):
            if values[i].strip().lower() in _NONFINITE_TEXT:
                text_nonfinite[i] = True
                number[i] = float(values[i].strip())

    parse_ok = (finite_parse | text_nonfinite) & ~is_bool & present
    coerced_from_str = is_str & parse_ok
    return number, present, coerced_from_str, parse_ok


def _norm_series(values: list) -> list:
    """เทียบเท่า `quality._norm` ทำทั้ง batch"""
    out: list[str | None] = []
    for v in values:
        if v is _MISSING or v is None or v == "":
            out.append(None)
        else:
            out.append(str(v).strip().upper())
    return out


def build_pipeline(kind: str) -> Pipeline:
    """pipeline ของชนิดข้อมูลหนึ่งชนิด สร้างจาก `KIND_SPECS` ไม่ได้เขียนกฎซ้ำ"""
    spec = KIND_SPECS[kind]
    measure_names = list(spec.ranges.keys())
    n_measures = len(measure_names)
    status_event = 2 + 2 * n_measures
    alarm_event = 3 + 2 * n_measures

    def payload_shape(df: pd.DataFrame) -> pd.DataFrame:
        bad = df["payload"].map(lambda p: not isinstance(p, dict))
        return reject(df, bad, "payload ไม่ใช่ object")

    def identity(df: pd.DataFrame) -> pd.DataFrame:
        payloads = [p if isinstance(p, dict) else {} for p in df["payload"]]
        asset = [p.get(spec.id_field) for p in payloads]
        df["asset_code"] = [
            str(a).strip().upper() if a else None for a in asset
        ]
        df = reject(
            df,
            pd.Series([not a for a in asset], index=df.index),
            f"ไม่มี field ระบุตัวตน {spec.id_field!r}",
        )
        df = reject(
            df,
            pd.Series([not p.get("ts") for p in payloads], index=df.index),
            "ไม่มี field 'ts'",
        )
        # ฉบับอ้างอิงยอมรับ billing_id แทน msg_id กับทุกชนิด ไม่ใช่เฉพาะ billing
        msg = [p.get("msg_id") or p.get("billing_id") for p in payloads]
        df["msg_id"] = [str(m) if m else None for m in msg]
        return reject(
            df,
            pd.Series([not m for m in msg], index=df.index),
            "ไม่มี msg_id จึงตัดข้อมูลซ้ำไม่ได้",
        )

    def event_ts(df: pd.DataFrame) -> pd.DataFrame:
        raw_ts = [p.get("ts") if isinstance(p, dict) else None for p in df["payload"]]
        parsed = pd.to_datetime(
            pd.Series(raw_ts, index=df.index), utc=True, errors="coerce", format="ISO8601"
        )
        df["event_ts"] = parsed
        return reject(df, parsed.isna() & active(df), "timestamp แปลงไม่ได้")

    def clock_and_lag(df: pd.DataFrame) -> pd.DataFrame:
        ingest = pd.to_datetime(df["ingest_ts"], utc=True)
        ev = df["event_ts"]
        future = ev > (ingest + timedelta(seconds=60))
        future = future.fillna(False) & active(df)
        df.loc[future, "event_ts"] = ingest[future]
        df["_flag_future"] = future

        lag = (ingest - df["event_ts"]).dt.total_seconds()
        df["lag_seconds"] = lag.clip(lower=0.0)
        df["is_late"] = df["lag_seconds"] > settings.stale_telemetry_seconds
        df["_flag_late"] = df["is_late"].fillna(False) & active(df)
        return df

    def measures(df: pd.DataFrame) -> pd.DataFrame:
        payloads = [p if isinstance(p, dict) else {} for p in df["payload"]]
        n = len(df)
        # เมทริกซ์เลขเหตุการณ์ของ flag แต่ละชนิด inf = ไม่ติด flag นั้น
        keys = np.full((n, len(FLAG_ORDER)), np.inf)
        keys[np.asarray(df["_flag_future"]), _FLAG_INDEX["FUTURE_TIMESTAMP"]] = 0.0
        keys[np.asarray(df["_flag_late"]), _FLAG_INDEX["LATE_ARRIVAL"]] = 1.0

        kept_core = np.zeros(n, dtype=bool)
        for i, name in enumerate(measure_names):
            rule = spec.ranges[name]
            number, present, coerced, parse_ok = _coerce_field(_field(payloads, name))

            missing = ~present
            nulled = present & ~parse_ok
            with np.errstate(invalid="ignore"):
                if rule.allow_negative:
                    negative = np.zeros(len(df), dtype=bool)
                else:
                    negative = parse_ok & (number < 0)
                out_of_range = (
                    parse_ok & ~negative & ((number < rule.low) | (number > rule.high))
                )
            kept = parse_ok & ~negative & ~out_of_range

            value = np.where(kept, number, np.nan)
            df[name] = value
            if name in spec.core_measures:
                kept_core |= kept

            cast_event = 2.0 + 2 * i
            rule_event = 3.0 + 2 * i
            _mark(keys, coerced, "CAST_COERCED", cast_event)
            if name in spec.core_measures:
                _mark(keys, missing, "MISSING_MEASURE", rule_event)
            _mark(keys, nulled, "NULL_MEASURE", rule_event)
            _mark(keys, negative, "NEGATIVE_VALUE", rule_event)
            _mark(keys, out_of_range, "OUT_OF_RANGE", rule_event)

        df["is_valid"] = kept_core
        df["_flag_keys"] = list(keys)
        return df

    def status_alarm(df: pd.DataFrame) -> pd.DataFrame:
        payloads = [p if isinstance(p, dict) else {} for p in df["payload"]]
        keys = np.stack(df["_flag_keys"].to_numpy())

        if spec.has_status:
            raw = [p.get("status") for p in payloads]
            unknown = np.fromiter(
                (s not in VALID_PUMP_STATUSES for s in raw), dtype=bool, count=len(raw)
            )
            # ฉบับอ้างอิง: status ที่ไม่รู้จักแต่ไม่ว่าง เก็บค่าเดิมไว้ ไม่เขียนเป็น UNKNOWN
            # เขียนเป็น UNKNOWN เฉพาะตอนที่ไม่มีค่าเลย (None หรือ string ว่าง)
            df["status"] = [s if s else "UNKNOWN" for s in raw]
            _mark(keys, unknown, "UNKNOWN_STATUS", float(status_event))
        else:
            df["status"] = None

        if spec.has_alarm:
            raw_alarm = [p.get("alarm") or "UNKNOWN" for p in payloads]
            unknown_alarm = np.fromiter(
                (a not in KNOWN_ALARMS for a in raw_alarm), dtype=bool, count=len(raw_alarm)
            )
            df["alarm_code"] = [
                "UNKNOWN" if u else a for a, u in zip(raw_alarm, unknown_alarm)
            ]
            _mark(keys, unknown_alarm, "UNKNOWN_ALARM", float(alarm_event))
        else:
            df["alarm_code"] = "NONE"

        for name in spec.context_fields:
            df[f"ctx_{name}"] = _norm_series(_field(payloads, name))

        if kind == "ami":
            raw_flags = _field(payloads, "meter_flags")
            df["meter_flags"] = [
                [str(f) for f in v] if isinstance(v, list) else [] for v in raw_flags
            ]
            df["customer_type"] = _norm_series(_field(payloads, "customer_type"))

        df["_flag_keys"] = list(keys)
        return df

    def score(df: pd.DataFrame) -> pd.DataFrame:
        keys = np.stack(df["_flag_keys"].to_numpy())
        order = np.argsort(keys, axis=1, kind="stable")
        flags: list[list[str]] = []
        scores: list[float] = []
        for row_keys, row_order in zip(keys, order):
            names: list[str] = []
            penalty = 0.0
            for col in row_order:
                if not np.isfinite(row_keys[col]):
                    break
                names.append(FLAG_ORDER[col])
                penalty += _PENALTY[col]
            flags.append(names)
            scores.append(round(max(0.0, 1.0 - penalty), 4))
        df["dq_flags"] = flags
        df["dq_score"] = scores
        return df

    return Pipeline(
        f"stage_{kind}",
        [
            Step("payload_shape", payload_shape),
            Step("identity", identity),
            Step("event_ts", event_ts),
            Step("clock_and_lag", clock_and_lag),
            Step("measures", measures),
            Step("status_alarm", status_alarm),
            Step("score", score),
        ],
    )


def _mark(keys: np.ndarray, mask: np.ndarray, flag: str, event: float) -> None:
    """บันทึกเลขเหตุการณ์ของ flag เก็บเฉพาะเลขต่ำสุด = ครั้งแรกที่ติด"""
    if mask.any():
        col = _FLAG_INDEX[flag]
        keys[mask, col] = np.minimum(keys[mask, col], event)


__all__ = ["build_pipeline", "FLAG_ORDER", "REJECT_COL"]
