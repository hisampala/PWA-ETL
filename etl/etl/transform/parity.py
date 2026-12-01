"""เทียบผลของ pipeline แบบ DataFrame กับ `quality.clean` ทีละแถวบนข้อมูลจริง

pipeline ใหม่แทนที่ `quality.clean` ได้เมื่อให้ผลตรงกันทุกแถวทุกคอลัมน์เท่านั้น
`quality.clean` เป็นฉบับอ้างอิง เพราะเป็นตัวที่สร้าง `stg` ทั้งหมดที่มีอยู่
ถ้าสองทางให้ผลต่างกัน ตัวเลขคุณภาพข้อมูลย้อนหลังจะเทียบกับข้อมูลใหม่ไม่ได้

เรียกใช้
    docker compose exec etl python -m etl.transform.parity              # ทุกชนิด 20,000 แถว
    docker compose exec etl python -m etl.transform.parity pump 100000  # ชนิดเดียว จำนวนที่ระบุ

ออกด้วย exit code 1 เมื่อพบความต่าง และพิมพ์แถวแรกที่ต่างกันพร้อมค่าทั้งสองฝั่ง
"""

from __future__ import annotations

import math
import sys

import pandas as pd

from ..core import db
from ..core.logging_setup import get_logger
from .quality import KIND_SPECS, RowRejected, clean
from .transforms import build_pipeline

log = get_logger(__name__)

# ชนิดข้อมูล -> ตารางชั้น raw ที่เก็บ payload ของชนิดนั้น
RAW_TABLE = {
    "pump": "raw.pump_telemetry",
    "dma_flow": "raw.dma_flow",
    "reservoir": "raw.reservoir",
    "water_quality": "raw.water_quality",
    "ami": "raw.ami_reading",
}


def _reference_record(kind: str, payload, raw_id: int, ingest_ts) -> dict:
    spec = KIND_SPECS[kind]
    row = clean(kind, payload, raw_id, ingest_ts)
    rec = {
        "msg_id": row.msg_id,
        "event_ts": pd.Timestamp(row.event_ts).tz_convert("UTC"),
        "asset_code": row.asset_code,
        "status": row.status,
        "alarm_code": row.alarm_code,
        "lag_seconds": row.lag_seconds,
        "is_late": bool(row.is_late),
        "dq_flags": list(row.dq_flags),
        "dq_score": row.dq_score,
        "is_valid": bool(row.is_valid),
    }
    for name in spec.ranges:
        rec[name] = row.measure(name)
    for name in spec.context_fields:
        rec[f"ctx_{name}"] = row.ctx(name)
    if kind == "ami":
        rec["meter_flags"] = list(row.extras.get("meter_flags") or [])
        rec["customer_type"] = row.extras.get("customer_type")
    return rec


def _pipeline_record(kind: str, series: pd.Series) -> dict:
    spec = KIND_SPECS[kind]
    rec = {
        "msg_id": series["msg_id"],
        "event_ts": series["event_ts"],
        "asset_code": series["asset_code"],
        "status": series["status"],
        "alarm_code": series["alarm_code"],
        "lag_seconds": float(series["lag_seconds"]),
        "is_late": bool(series["is_late"]),
        "dq_flags": list(series["dq_flags"]),
        "dq_score": float(series["dq_score"]),
        "is_valid": bool(series["is_valid"]),
    }
    for name in spec.ranges:
        value = series[name]
        rec[name] = None if value is None or (isinstance(value, float) and math.isnan(value)) else float(value)
    for name in spec.context_fields:
        rec[f"ctx_{name}"] = series[f"ctx_{name}"]
    if kind == "ami":
        rec["meter_flags"] = list(series["meter_flags"])
        rec["customer_type"] = series["customer_type"]
    return rec


def _same(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return a == b
    if a is None and isinstance(b, float) and math.isnan(b):
        return True
    if b is None and isinstance(a, float) and math.isnan(a):
        return True
    return a == b


def compare(kind: str, limit: int) -> int:
    """คืนจำนวนความต่างที่พบ 0 = ตรงกันทุกแถว"""
    table = RAW_TABLE[kind]
    rows = db.fetch_all(
        f"""
        SELECT raw_id, ingest_ts, topic, payload
          FROM {table}
         ORDER BY ingest_ts DESC
         LIMIT %s
        """,
        (limit,),
    )
    if not rows:
        print(f"{kind}: ไม่มีข้อมูลใน {table} ข้าม")
        return 0

    # ฉบับอ้างอิง: ทีละแถว
    ref_ok: dict[int, dict] = {}
    ref_rejected: dict[int, str] = {}
    for r in rows:
        try:
            ref_ok[r["raw_id"]] = _reference_record(kind, r["payload"], r["raw_id"], r["ingest_ts"])
        except RowRejected as exc:
            ref_rejected[r["raw_id"]] = str(exc)

    # ทางใหม่: ทั้ง batch พร้อมกัน
    result = build_pipeline(kind).run(pd.DataFrame(rows))
    new_ok = {
        int(s["raw_id"]): _pipeline_record(kind, s)
        for _, s in result.rows.iterrows()
    }
    new_rejected = {int(s["raw_id"]): s["_reject"] for _, s in result.rejected.iterrows()}

    diffs = 0

    only_ref = set(ref_ok) - set(new_ok)
    only_new = set(new_ok) - set(ref_ok)
    for raw_id in sorted(only_ref)[:3]:
        diffs += 1
        print(f"{kind} raw_id={raw_id}: อ้างอิงผ่าน แต่ pipeline ปฏิเสธ "
              f"({new_rejected.get(raw_id)!r})")
    for raw_id in sorted(only_new)[:3]:
        diffs += 1
        print(f"{kind} raw_id={raw_id}: pipeline ผ่าน แต่อ้างอิงปฏิเสธ "
              f"({ref_rejected.get(raw_id)!r})")

    for raw_id in sorted(set(ref_ok) & set(new_ok)):
        a, b = ref_ok[raw_id], new_ok[raw_id]
        for key in a:
            if not _same(a[key], b.get(key)):
                diffs += 1
                if diffs <= 10:
                    print(f"{kind} raw_id={raw_id} {key}: อ้างอิง={a[key]!r} pipeline={b.get(key)!r}")

    verdict = "ตรงกัน" if diffs == 0 else f"ต่าง {diffs} จุด"
    print(f"{kind}: {len(rows)} แถว ผ่าน {len(ref_ok)} ปฏิเสธ {len(ref_rejected)} -> {verdict}")
    return diffs


def _base_pump(**over) -> dict:
    payload = {
        "msg_id": "M1", "ts": "2026-11-29T03:00:00Z", "device_id": "PUMP-1",
        "station_id": "ST-1", "dma_id": "DMA-1", "area_id": "AREA-1",
        "status": "RUNNING", "alarm": "NONE",
        "suction_bar": 2.0, "discharge_bar": 6.0, "flow_m3h": 120.0,
        "motor_temp_c": 55.0, "current_amp": 40.0, "voltage_v": 400.0,
        "power_kw": 22.0, "vibration_mms": 2.5, "rpm": 1450.0,
        "runtime_hours": 1200.0,
    }
    payload.update(over)
    return {k: v for k, v in payload.items() if v is not _DROP}


_DROP = object()


def _synthetic_cases() -> list[dict]:
    """payload ที่จงใจสร้างให้ครบทุก flag และทุกลำดับที่ flag เกิดได้

    ข้อมูลจริงเกือบทั้งหมดสะอาด การเทียบบนข้อมูลจริงจึงยังไม่พิสูจน์เรื่องลำดับของ
    `dq_flags` ชุดนี้พิสูจน์โดยตรง โดยเฉพาะสองเคสที่สลับลำดับ OUT_OF_RANGE กับ
    NULL_MEASURE ระหว่างค่าวัดตัวแรกกับตัวหลัง ซึ่งต้องได้ลำดับ flag กลับกัน
    """
    return [
        _base_pump(),
        _base_pump(flow_m3h="150.5"),                     # CAST_COERCED
        _base_pump(flow_m3h=None),                        # NULL_MEASURE
        _base_pump(flow_m3h=_DROP),                       # MISSING_MEASURE (core)
        _base_pump(suction_bar=_DROP),                    # ไม่ใช่ core ไม่ติด flag
        _base_pump(flow_m3h=-5.0),                        # NEGATIVE_VALUE
        _base_pump(motor_temp_c=9999.9),                  # OUT_OF_RANGE
        _base_pump(motor_temp_c=-20.0),                   # ช่วงนี้ allow ลบไม่ได้ -> NEGATIVE
        _base_pump(status="WEIRD"),                       # UNKNOWN_STATUS เก็บค่าเดิม
        _base_pump(status=None),                          # UNKNOWN_STATUS -> "UNKNOWN"
        _base_pump(alarm="NOT_A_REAL_ALARM"),             # UNKNOWN_ALARM
        _base_pump(ts="2026-11-29T23:59:59Z"),            # FUTURE_TIMESTAMP
        _base_pump(ts="2026-11-29T00:00:00Z"),            # LATE_ARRIVAL
        _base_pump(flow_m3h="-7.5"),                      # CAST_COERCED + NEGATIVE_VALUE
        _base_pump(flow_m3h="99999"),                     # CAST_COERCED + OUT_OF_RANGE
        _base_pump(flow_m3h="nan"),                       # CAST_COERCED ค่าเป็น nan แต่ยังนับว่ามี
        _base_pump(flow_m3h="inf"),                       # inf -> OUT_OF_RANGE
        _base_pump(flow_m3h=True),                        # bool ไม่ใช่ตัวเลข -> NULL_MEASURE
        _base_pump(flow_m3h="not-a-number"),              # แปลงไม่ได้ -> NULL_MEASURE ไม่ติด CAST
        # ลำดับ: ค่าวัดตัวแรก (suction_bar) หลุดช่วง ตัวหลัง (power_kw) เป็น null
        _base_pump(suction_bar=99.0, power_kw=None),
        # ลำดับกลับกัน ต้องได้ flag กลับลำดับ
        _base_pump(suction_bar=None, power_kw=999.0),
        # ครบหลาย flag พร้อมกัน
        _base_pump(ts="2026-11-29T00:00:00Z", status="X", alarm="Y",
                   suction_bar="1.5", discharge_bar=None, flow_m3h=_DROP,
                   motor_temp_c=9999.0, current_amp=-3.0),
        # แถวที่ต้องถูกปฏิเสธ
        _base_pump(device_id=_DROP),
        _base_pump(ts=_DROP),
        _base_pump(msg_id=_DROP),
        _base_pump(msg_id=_DROP, billing_id="B9"),        # billing_id ใช้แทนได้
        _base_pump(ts="ไม่ใช่เวลา"),
    ]


def compare_synthetic() -> int:
    ingest = pd.Timestamp("2026-11-29T03:00:05Z").to_pydatetime()
    cases = _synthetic_cases()
    rows = [
        {"raw_id": i, "ingest_ts": ingest, "topic": "t", "payload": p}
        for i, p in enumerate(cases)
    ]
    rows.append({"raw_id": len(cases), "ingest_ts": ingest, "topic": "t", "payload": "ไม่ใช่ object"})

    ref_ok: dict[int, dict] = {}
    ref_rejected: dict[int, str] = {}
    for r in rows:
        try:
            ref_ok[r["raw_id"]] = _reference_record("pump", r["payload"], r["raw_id"], r["ingest_ts"])
        except RowRejected as exc:
            ref_rejected[r["raw_id"]] = str(exc)

    result = build_pipeline("pump").run(pd.DataFrame(rows))
    new_ok = {int(s["raw_id"]): _pipeline_record("pump", s) for _, s in result.rows.iterrows()}
    new_rejected = {int(s["raw_id"]): s["_reject"] for _, s in result.rejected.iterrows()}

    diffs = 0
    for raw_id in sorted(set(ref_ok) ^ set(new_ok)):
        diffs += 1
        print(f"synthetic case {raw_id}: อ้างอิง{'ผ่าน' if raw_id in ref_ok else 'ปฏิเสธ'} "
              f"pipeline{'ผ่าน' if raw_id in new_ok else 'ปฏิเสธ'} "
              f"({ref_rejected.get(raw_id) or new_rejected.get(raw_id)!r})")
    for raw_id in sorted(set(ref_ok) & set(new_ok)):
        a, b = ref_ok[raw_id], new_ok[raw_id]
        for key in a:
            if not _same(a[key], b.get(key)):
                diffs += 1
                print(f"synthetic case {raw_id} {key}: อ้างอิง={a[key]!r} pipeline={b.get(key)!r}")

    flagged = sum(1 for r in ref_ok.values() if r["dq_flags"])
    print(f"synthetic: {len(rows)} เคส ผ่าน {len(ref_ok)} (มี flag {flagged}) "
          f"ปฏิเสธ {len(ref_rejected)} -> {'ตรงกัน' if diffs == 0 else f'ต่าง {diffs} จุด'}")
    return diffs


def main(argv: list[str]) -> int:
    if argv and argv[0] == "synthetic":
        total = compare_synthetic()
        if total:
            print(f"\nรวมความต่าง {total} จุด — ยังใช้ pipeline แทนไม่ได้")
            return 1
        print("\nทุกเคสตรงกัน")
        return 0

    kinds = [argv[0]] if argv else list(RAW_TABLE)
    limit = int(argv[1]) if len(argv) > 1 else 20_000
    total = compare_synthetic()
    for kind in kinds:
        total += compare(kind, limit)
    if total:
        print(f"\nรวมความต่าง {total} จุด — ยังใช้ pipeline แทนไม่ได้")
        return 1
    print("\nทุกชนิดตรงกันทุกแถว")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
