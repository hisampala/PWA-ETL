"""mart.maintenance_priority: ควรเข้าเครื่องสูบตัวไหนก่อน และอีกกี่วันสุขภาพจะตกถึงเกณฑ์ซ่อม

หาความชันของ health / ความสั่น / อุณหภูมิ / พลังงาน แล้วถ่วงน้ำหนักด้วยความสำคัญของเครื่อง
"""

from __future__ import annotations

from datetime import date, timedelta

from ....core import db, runlog
from ....core.config import settings
from ....core.logging_setup import get_logger

from ._math import days_since, round_or_none, slope

log = get_logger(__name__)


# ===========================================================================
# mart.maintenance_priority
# ===========================================================================

DEVICE_HISTORY_SQL = """
SELECT m.device_code, m.station_code, m.dma_code, m.area_code, m.criticality,
       m.full_date, m.avg_health_index, m.avg_vib_mms, m.avg_temp_c,
       m.specific_energy_kwh_m3, m.alarm_count, m.downtime_minutes
  FROM mart.device_health_daily m
 WHERE m.full_date >= %(lo)s
 ORDER BY m.device_code, m.full_date
"""

DEVICE_LIVE_SQL = """
SELECT v.device_code, v.device_name, v.health_index, v.runtime_hours, v.alarm_code,
       v.severity, v.recommended_action, v.comm_state, v.connection_count,
       d.overhaul_date, d.install_date,
       -- นับด้วย asset_code ไม่ใช่ device_sk เพราะ dim_device เป็น SCD Type 2
       -- ใบงานที่เปิดตอนอุปกรณ์ยังเป็นเวอร์ชันก่อนหน้า ชี้ไป device_sk ตัวเก่า
       -- ถ้าเทียบด้วย device_sk ของเวอร์ชันปัจจุบัน ใบงานเก่าจะหายไปจากการนับ
       (SELECT count(*) FROM dw.fact_work_order w
         WHERE w.asset_code = d.device_code AND w.status <> 'CLOSED') AS open_wo_count
  FROM mart.v_pump_live v
  JOIN dw.dim_device d ON d.device_code = v.device_code AND d.is_current
"""

DEVICE_RECENT_SQL = """
SELECT d.device_code,
       count(*) FILTER (WHERE ep.started_at > now() - INTERVAL '7 days') AS alarms_7d,
       sum(CASE WHEN ep.is_downtime AND ep.started_at > now() - INTERVAL '7 days'
                THEN COALESCE(ep.duration_seconds,
                     EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0
                ELSE 0 END) AS downtime_minutes_7d
  FROM dw.dim_device d
  -- เทียบด้วย asset_code ด้วยเหตุผลเดียวกับ open_wo_count ใน DEVICE_LIVE_SQL
  LEFT JOIN dw.fact_alarm_episode ep
         ON ep.asset_code = d.device_code AND ep.asset_kind = 'PUMP'
 WHERE d.is_current
 GROUP BY d.device_code
"""

UPSERT_PRIORITY_SQL = """
INSERT INTO mart.maintenance_priority (
    device_code, device_name, station_code, dma_code, area_code, criticality,
    health_index, health_slope_per_day, days_to_threshold, vib_slope_per_day,
    temp_slope_per_day, specific_energy_slope, alarms_7d, downtime_minutes_7d,
    runtime_hours, days_since_overhaul, open_wo_count, connections_at_risk,
    risk_score, risk_band, recommended_action, built_at)
VALUES (%(device_code)s, %(device_name)s, %(station_code)s, %(dma_code)s, %(area_code)s,
        %(criticality)s, %(health_index)s, %(health_slope)s, %(days_to_threshold)s,
        %(vib_slope)s, %(temp_slope)s, %(energy_slope)s, %(alarms_7d)s, %(downtime_7d)s,
        %(runtime_hours)s, %(days_since_overhaul)s, %(open_wo_count)s,
        %(connections_at_risk)s, %(risk_score)s, %(risk_band)s, %(action)s, now())
ON CONFLICT (device_code) DO UPDATE SET
    device_name           = EXCLUDED.device_name,
    station_code          = EXCLUDED.station_code,
    dma_code              = EXCLUDED.dma_code,
    area_code             = EXCLUDED.area_code,
    criticality           = EXCLUDED.criticality,
    health_index          = EXCLUDED.health_index,
    health_slope_per_day  = EXCLUDED.health_slope_per_day,
    days_to_threshold     = EXCLUDED.days_to_threshold,
    vib_slope_per_day     = EXCLUDED.vib_slope_per_day,
    temp_slope_per_day    = EXCLUDED.temp_slope_per_day,
    specific_energy_slope = EXCLUDED.specific_energy_slope,
    alarms_7d             = EXCLUDED.alarms_7d,
    downtime_minutes_7d   = EXCLUDED.downtime_minutes_7d,
    runtime_hours         = EXCLUDED.runtime_hours,
    days_since_overhaul   = EXCLUDED.days_since_overhaul,
    open_wo_count         = EXCLUDED.open_wo_count,
    connections_at_risk   = EXCLUDED.connections_at_risk,
    risk_score            = EXCLUDED.risk_score,
    risk_band             = EXCLUDED.risk_band,
    recommended_action    = EXCLUDED.recommended_action,
    built_at              = now()
"""

CRITICALITY_WEIGHT = {"A": 1.0, "B": 0.75, "C": 0.5}


def build_maintenance_priority() -> None:
    """จัดอันดับเครื่องสูบตามความเร่งด่วนที่ต้องเข้าดูแล

    ต่างจากโรงงานทั่วไปตรงที่ความเสี่ยงของการประปาถ่วงด้วย "จำนวนผู้ใช้น้ำที่ DMA นั้นรับผิดชอบ"
    เครื่องสูบของ DMA ที่มีผู้ใช้น้ำสามพันรายสำคัญกว่าเครื่องที่กำลังเท่ากันใน DMA ที่มีเก้าร้อยราย

    ค่า "วันถึงเกณฑ์" แปลงความชันของสุขภาพให้เป็นตัวเลขที่ผู้วางแผนเอาไปลงปฏิทินได้จริง
    """
    job = "build_maintenance_priority"
    with runlog.job_run(job) as ctx:
        lo = date.today() - timedelta(days=14)
        history = db.fetch_all(DEVICE_HISTORY_SQL, {"lo": lo})
        live = {r["device_code"]: r for r in db.fetch_all(DEVICE_LIVE_SQL)}
        recent = {r["device_code"]: r for r in db.fetch_all(DEVICE_RECENT_SQL)}
        ctx.rows_read = len(history)
        if not history:
            return

        max_connections = max((int(r.get("connection_count") or 0) for r in live.values()), default=0) or 1

        series: dict[str, dict] = {}
        for row in history:
            bucket = series.setdefault(
                row["device_code"],
                {
                    "station_code": row["station_code"],
                    "dma_code": row["dma_code"],
                    "area_code": row["area_code"],
                    "criticality": row["criticality"],
                    "health": [],
                    "vib": [],
                    "temp": [],
                    "energy": [],
                },
            )
            day = row["full_date"].toordinal()
            for key, column in (
                ("health", "avg_health_index"),
                ("vib", "avg_vib_mms"),
                ("temp", "avg_temp_c"),
                ("energy", "specific_energy_kwh_m3"),
            ):
                if row[column] is not None:
                    bucket[key].append((day, float(row[column])))

        today = date.today()
        payloads = []
        for device_code, info in series.items():
            live_row = live.get(device_code, {})
            recent_row = recent.get(device_code, {})

            health_now = live_row.get("health_index")
            if health_now is None and info["health"]:
                health_now = info["health"][-1][1]
            health_now = float(health_now) if health_now is not None else None

            health_slope = slope(info["health"])
            vib_slope = slope(info["vib"])
            temp_slope = slope(info["temp"])
            energy_slope = slope(info["energy"])

            # จำนวนวันจนกว่า health จะตกถึงเกณฑ์ที่ต้องเข้าซ่อม คิดเฉพาะกรณีที่กำลังตก
            days_to_threshold = None
            if health_slope is not None and health_slope < -0.01 and health_now is not None:
                remaining = health_now - settings.health_action_threshold
                days_to_threshold = round(remaining / abs(health_slope), 1) if remaining > 0 else 0.0

            alarms_7d = int(recent_row.get("alarms_7d") or 0)
            downtime_7d = float(recent_row.get("downtime_minutes_7d") or 0.0)
            connections = int(live_row.get("connection_count") or 0)

            weight = CRITICALITY_WEIGHT.get(info["criticality"], 0.6)
            # ถ่วงเพิ่มตามสัดส่วนผู้ใช้น้ำที่ได้รับผลกระทบถ้าเครื่องนี้หยุด
            impact_weight = 0.7 + 0.3 * (connections / max_connections)

            risk = 0.0
            risk += (100 - (health_now if health_now is not None else 100)) * 0.45
            risk += min(20.0, alarms_7d * 4.0)
            risk += min(15.0, downtime_7d / 8.0)
            if health_slope is not None:
                risk += min(15.0, max(0.0, -health_slope) * 3.0)
            if days_to_threshold is not None and days_to_threshold <= 7:
                risk += 10.0
            # พลังงานจำเพาะที่ไหลขึ้นเรื่อย ๆ คือสัญญาณใบพัดสึกก่อนที่ความสั่นจะบอก
            if energy_slope is not None and energy_slope > 0.002:
                risk += min(8.0, energy_slope * 800)
            risk *= weight * impact_weight
            if live_row.get("comm_state") == "OFFLINE":
                risk = max(risk, 45.0)
            risk = round(min(100.0, max(0.0, risk)), 1)

            band = (
                "CRITICAL" if risk >= 70
                else "HIGH" if risk >= 50
                else "MEDIUM" if risk >= 30
                else "LOW"
            )

            payloads.append(
                {
                    "device_code": device_code,
                    "device_name": live_row.get("device_name") or device_code,
                    "station_code": info["station_code"],
                    "dma_code": info["dma_code"],
                    "area_code": info["area_code"],
                    "criticality": info["criticality"],
                    "health_index": round_or_none(health_now, 2),
                    "health_slope": round_or_none(health_slope, 4),
                    "days_to_threshold": days_to_threshold,
                    "vib_slope": round_or_none(vib_slope, 4),
                    "temp_slope": round_or_none(temp_slope, 4),
                    "energy_slope": round_or_none(energy_slope, 5),
                    "alarms_7d": alarms_7d,
                    "downtime_7d": round(downtime_7d, 2),
                    "runtime_hours": live_row.get("runtime_hours"),
                    "days_since_overhaul": days_since(
                        live_row.get("overhaul_date") or live_row.get("install_date"), today
                    ),
                    "open_wo_count": int(live_row.get("open_wo_count") or 0),
                    "connections_at_risk": connections,
                    "risk_score": risk,
                    "risk_band": band,
                    "action": _pump_action(band, live_row, vib_slope, temp_slope,
                                           energy_slope, days_to_threshold, connections),
                }
            )

        if payloads:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(UPSERT_PRIORITY_SQL, payloads)
            ctx.rows_written = len(payloads)
        ctx.add_metric("critical", sum(1 for p in payloads if p["risk_band"] == "CRITICAL"))
        ctx.add_metric("high", sum(1 for p in payloads if p["risk_band"] == "HIGH"))


def _pump_action(band, live_row, vib_slope, temp_slope, energy_slope,
                 days_to_threshold, connections) -> str:
    if live_row.get("comm_state") == "OFFLINE":
        return "ไม่มีข้อมูลเข้ามา ตรวจ gateway, broker และไฟเลี้ยงอุปกรณ์ก่อนเชื่อตัวเลขอื่น"
    if band == "LOW":
        return "ยังไม่ต้องทำอะไร เดินตามแผนบำรุงรักษาเชิงป้องกันต่อไป"

    reasons = []
    if vib_slope is not None and vib_slope > 0.05:
        reasons.append("ความสั่นเพิ่มขึ้น ควรวางแผนตรวจแบริ่ง")
    if temp_slope is not None and temp_slope > 0.2:
        reasons.append("อุณหภูมิไหลขึ้นเรื่อย ๆ ตรวจระบบระบายความร้อนและโหลด")
    if energy_slope is not None and energy_slope > 0.002:
        reasons.append("พลังงานต่อน้ำ 1 ลบ.ม. เพิ่มขึ้น สัญญาณใบพัดหรือซีลสึก")
    if live_row.get("severity") in {"CRITICAL", "WARNING"} and live_row.get("recommended_action"):
        reasons.append(str(live_row["recommended_action"]))
    if days_to_threshold is not None and days_to_threshold <= 7:
        reasons.append(f"สุขภาพจะตกถึงเกณฑ์ต้องซ่อมในอีกประมาณ {days_to_threshold:g} วัน")
    if int(live_row.get("open_wo_count") or 0) > 0:
        reasons.append("มีใบสั่งงานเปิดอยู่แล้ว ให้ตามความคืบหน้า")
    if connections > 0:
        reasons.append(f"ถ้าหยุดจะกระทบผู้ใช้น้ำประมาณ {connections:,} ราย")
    if not reasons:
        reasons.append("แนวโน้มการเสื่อมสภาพเกินที่ยอมรับ ควรนัดตรวจสภาพเครื่อง")

    prefix = "ต้องจัดการทันที" if band == "CRITICAL" else "ควรนัดเข้าดูเร็ว ๆ นี้"
    return f"{prefix}: " + " / ".join(reasons[:3])
