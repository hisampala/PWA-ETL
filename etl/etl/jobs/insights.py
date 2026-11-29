"""mart ชั้นที่ต้องใช้แบบจำลอง — เขียนด้วย Python

สอง mart ในไฟล์นี้ตอบคำถามที่ผู้จัดการต้องตัดสินใจจริง:

 1. `mart.leakage_candidates` — ควรส่งทีมสำรวจหาท่อรั่วไป DMA ไหนก่อน
    และถ้าซ่อมแล้วจะได้น้ำคืนเท่าไร คิดเป็นเงินปีละเท่าไร
 2. `mart.maintenance_priority` — ควรเข้าเครื่องสูบตัวไหนก่อน
    และอีกกี่วันสุขภาพจะตกถึงเกณฑ์ที่ต้องซ่อม

ทั้งสองอย่างต้องหาความชันของแนวโน้มและถ่วงน้ำหนักหลายปัจจัย ซึ่งเขียนใน Python
อ่านและแก้ง่ายกว่าการซ้อน window function หลายชั้นใน SQL
"""

from __future__ import annotations

from datetime import date, timedelta

from .. import db, runlog
from ..config import settings
from ..logging_setup import get_logger

log = get_logger(__name__)


def _slope(points: list[tuple[float, float]]) -> float | None:
    """ความชันแบบ least squares ของ y เทียบ x คืน None ถ้าคำนวณไม่ได้"""
    n = len(points)
    if n < 3:
        return None
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    if sxx == 0:
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    return sxy / sxx


# ===========================================================================
# mart.leakage_candidates
# ===========================================================================

NRW_HISTORY_SQL = """
SELECT n.dma_code, n.dma_name, n.area_code, n.full_date,
       n.connection_count, n.mains_length_km,
       n.nrw_pct, n.ili, n.real_loss_m3, n.real_loss_l_conn_day, n.real_loss_m3_km_day,
       n.mnf_m3h, n.net_night_flow_m3h, n.avg_pressure_bar,
       n.uarl_l_day, n.leakage_from_mnf_m3_day, n.total_loss_cost_thb,
       a.tariff_thb_m3, a.production_cost_thb_m3
  FROM mart.nrw_daily n
  JOIN dw.dim_service_area a ON a.area_code = n.area_code
 WHERE n.full_date >= %(lo)s
 ORDER BY n.dma_code, n.full_date
"""

LEAK_CONTEXT_SQL = """
-- surge นับแบบรวมรอบเดียวแล้ว LEFT JOIN ไม่ใช่ subquery ต่อ DMA
-- dw.fact_dma_flow ไม่มีดัชนีบน dma_sk (มีแต่ event_ts) subquery แบบ correlated
-- จึงสแกนหน้าต่าง 24 ชั่วโมงทั้งก้อนซ้ำ 100 รอบ วัดเมื่อ 2026-11-28:
-- 1,797,738 แถว x 100 รอบ = 57.4 วินาที จาก statement เดียว
-- แบบรวมรอบเดียวให้ผลเท่ากันทุกตัวเลข (ตรวจแล้ว: 14,689 แถว, 100 DMA)
WITH surge AS (
    SELECT f.dma_sk, count(*) AS n
      FROM dw.fact_dma_flow f
     WHERE f.event_ts > now() - INTERVAL '24 hours'
       AND f.is_anomaly
       AND 'FLOW_SURGE_3SIGMA' = ANY(f.anomaly_reasons)
     GROUP BY f.dma_sk
)
SELECT dma.dma_code,
       (SELECT count(*) FROM dw.fact_work_order w
         WHERE w.dma_sk = dma.dma_sk AND w.wo_type = 'LEAK_REPAIR' AND w.status <> 'CLOSED')
           AS open_leak_wo_count,
       (SELECT max(w.closed_at) FROM dw.fact_work_order w
         WHERE w.dma_sk = dma.dma_sk AND w.wo_type = 'LEAK_REPAIR' AND w.status = 'CLOSED')
           AS last_repair_at,
       EXISTS (SELECT 1 FROM dw.fact_alarm_episode ep
                JOIN dw.dim_alarm al ON al.alarm_sk = ep.alarm_sk
               WHERE ep.dma_sk = dma.dma_sk AND ep.is_open AND al.alarm_code = 'BURST_MAIN')
           AS burst_open,
       COALESCE(s.n, 0) AS surge_samples_24h
  FROM dw.dim_dma dma
  LEFT JOIN surge s ON s.dma_sk = dma.dma_sk
"""

UPSERT_LEAKAGE_SQL = """
INSERT INTO mart.leakage_candidates (
    dma_code, dma_name, area_code, connection_count, mains_length_km,
    nrw_pct, ili, real_loss_m3_day, real_loss_l_conn_day, real_loss_m3_km_day,
    mnf_m3h, net_night_flow_m3h, mnf_slope_m3h_day, burst_suspected,
    days_since_last_repair, open_leak_wo_count, avg_pressure_bar,
    recoverable_m3_day, recoverable_thb_year, priority_score, priority_band,
    recommended_action, built_at)
VALUES (%(dma_code)s, %(dma_name)s, %(area_code)s, %(connection_count)s, %(mains_length_km)s,
        %(nrw_pct)s, %(ili)s, %(real_loss_m3_day)s, %(real_loss_l_conn_day)s,
        %(real_loss_m3_km_day)s, %(mnf_m3h)s, %(net_night_flow_m3h)s, %(mnf_slope)s,
        %(burst_suspected)s, %(days_since_last_repair)s, %(open_leak_wo_count)s,
        %(avg_pressure_bar)s, %(recoverable_m3_day)s, %(recoverable_thb_year)s,
        %(priority_score)s, %(priority_band)s, %(action)s, now())
ON CONFLICT (dma_code) DO UPDATE SET
    dma_name               = EXCLUDED.dma_name,
    area_code              = EXCLUDED.area_code,
    connection_count       = EXCLUDED.connection_count,
    mains_length_km        = EXCLUDED.mains_length_km,
    nrw_pct                = EXCLUDED.nrw_pct,
    ili                    = EXCLUDED.ili,
    real_loss_m3_day       = EXCLUDED.real_loss_m3_day,
    real_loss_l_conn_day   = EXCLUDED.real_loss_l_conn_day,
    real_loss_m3_km_day    = EXCLUDED.real_loss_m3_km_day,
    mnf_m3h                = EXCLUDED.mnf_m3h,
    net_night_flow_m3h     = EXCLUDED.net_night_flow_m3h,
    mnf_slope_m3h_day      = EXCLUDED.mnf_slope_m3h_day,
    burst_suspected        = EXCLUDED.burst_suspected,
    days_since_last_repair = EXCLUDED.days_since_last_repair,
    open_leak_wo_count     = EXCLUDED.open_leak_wo_count,
    avg_pressure_bar       = EXCLUDED.avg_pressure_bar,
    recoverable_m3_day     = EXCLUDED.recoverable_m3_day,
    recoverable_thb_year   = EXCLUDED.recoverable_thb_year,
    priority_score         = EXCLUDED.priority_score,
    priority_band          = EXCLUDED.priority_band,
    recommended_action     = EXCLUDED.recommended_action,
    built_at               = now()
"""

# อัตราที่ทีมสำรวจหาจุดรั่วกู้คืนน้ำได้จริง จากประสบการณ์งาน active leakage control
# ไม่มีใครกู้คืนได้ 100% เพราะรอยรั่วเล็กกระจายทั่วเครือข่ายหาไม่หมด
LEAK_RECOVERY_RATE = 0.70


def build_leakage_candidates() -> None:
    """จัดอันดับ DMA ที่ควรส่งทีมสำรวจหาท่อรั่วก่อน

    คะแนนมาจากห้าสัญญาณ:
      - ILI: น้ำสูญเสียทางกายภาพเทียบกับระดับที่หลีกเลี่ยงไม่ได้ของ DMA นั้น เทียบข้าม DMA ได้อย่างเป็นธรรม
      - NRW เทียบเป้าของ DMA
      - ความชันของ MNF: รั่วกำลังโตขึ้นหรือทรงตัว
      - สัญญาณท่อแตกที่ยังไม่ปิด
      - มูลค่าน้ำที่กู้คืนได้ เพราะ DMA ใหญ่คุ้มกว่า DMA เล็กที่รั่วเท่ากันเป็นเปอร์เซ็นต์
    """
    job = "build_leakage_candidates"
    with runlog.job_run(job) as ctx:
        lo = date.today() - timedelta(days=14)
        history = db.fetch_all(NRW_HISTORY_SQL, {"lo": lo})
        context = {r["dma_code"]: r for r in db.fetch_all(LEAK_CONTEXT_SQL)}
        ctx.rows_read = len(history)
        if not history:
            return

        series: dict[str, dict] = {}
        for row in history:
            bucket = series.setdefault(row["dma_code"], {"rows": [], "mnf": []})
            bucket["rows"].append(row)
            if row["net_night_flow_m3h"] is not None:
                bucket["mnf"].append((row["full_date"].toordinal(), float(row["net_night_flow_m3h"])))

        today = date.today()
        payloads = []
        for dma_code, info in series.items():
            latest = info["rows"][-1]
            ctxrow = context.get(dma_code, {})

            # ปรับค่าของวันล่าสุดให้เป็นอัตราต่อวันเต็ม ถ้าวันนี้ยังไม่จบ
            real_loss_day = _as_daily_rate(info["rows"])
            uarl_m3_day = (float(latest["uarl_l_day"]) / 1000.0) if latest["uarl_l_day"] else None
            ili = float(latest["ili"]) if latest["ili"] is not None else None
            nrw_pct = float(latest["nrw_pct"]) if latest["nrw_pct"] is not None else None
            mnf_slope = _slope(info["mnf"])

            burst_suspected = bool(ctxrow.get("burst_open")) or int(ctxrow.get("surge_samples_24h") or 0) > 3

            # น้ำที่กู้คืนได้คือส่วนที่เกินระดับหลีกเลี่ยงไม่ได้ ไม่ใช่น้ำรั่วทั้งก้อน
            recoverable = None
            if real_loss_day is not None:
                avoidable = real_loss_day - (uarl_m3_day or 0)
                recoverable = max(0.0, avoidable) * LEAK_RECOVERY_RATE

            water_value = float(latest["tariff_thb_m3"] or 0) + float(latest["production_cost_thb_m3"] or 0)
            recoverable_thb_year = recoverable * 365 * water_value if recoverable is not None else None

            score = 0.0
            if ili is not None:
                # ILI 8 ขึ้นไปถือว่าแย่มาก ให้คะแนนเต็มส่วนนี้
                score += min(35.0, ili / settings.ili_poor * 35.0)
            if nrw_pct is not None:
                over_target = nrw_pct - float(latest["nrw_target_pct"] or settings.nrw_good_pct) \
                    if latest.get("nrw_target_pct") is not None else nrw_pct - settings.nrw_good_pct
                score += min(25.0, max(0.0, over_target) * 1.5)
            if mnf_slope is not None and mnf_slope > 0:
                score += min(15.0, mnf_slope * 10.0)
            if burst_suspected:
                score += 20.0
            if recoverable_thb_year:
                # มูลค่าปีละ 1 ล้านบาทขึ้นไปถือว่าคุ้มสูงสุด
                score += min(15.0, recoverable_thb_year / 1_000_000 * 15.0)
            score = round(min(100.0, score), 1)

            band = (
                "CRITICAL" if score >= 70
                else "HIGH" if score >= 50
                else "MEDIUM" if score >= 30
                else "LOW"
            )

            payloads.append(
                {
                    "dma_code": dma_code,
                    "dma_name": latest["dma_name"],
                    "area_code": latest["area_code"],
                    "connection_count": latest["connection_count"],
                    "mains_length_km": latest["mains_length_km"],
                    "nrw_pct": _r(nrw_pct, 2),
                    "ili": _r(ili, 2),
                    "real_loss_m3_day": _r(real_loss_day, 2),
                    "real_loss_l_conn_day": latest["real_loss_l_conn_day"],
                    "real_loss_m3_km_day": latest["real_loss_m3_km_day"],
                    "mnf_m3h": latest["mnf_m3h"],
                    "net_night_flow_m3h": latest["net_night_flow_m3h"],
                    "mnf_slope": _r(mnf_slope, 4),
                    "burst_suspected": burst_suspected,
                    "days_since_last_repair": _days_since(ctxrow.get("last_repair_at"), today),
                    "open_leak_wo_count": int(ctxrow.get("open_leak_wo_count") or 0),
                    "avg_pressure_bar": latest["avg_pressure_bar"],
                    "recoverable_m3_day": _r(recoverable, 2),
                    "recoverable_thb_year": _r(recoverable_thb_year, 0),
                    "priority_score": score,
                    "priority_band": band,
                    "action": _leak_action(band, burst_suspected, ili, mnf_slope,
                                           recoverable_thb_year, ctxrow),
                }
            )

        if payloads:
            with db.transaction() as conn, conn.cursor() as cur:
                cur.executemany(UPSERT_LEAKAGE_SQL, payloads)
            ctx.rows_written = len(payloads)
        ctx.add_metric("critical", sum(1 for p in payloads if p["priority_band"] == "CRITICAL"))
        ctx.add_metric("burst_suspected", sum(1 for p in payloads if p["burst_suspected"]))


def _as_daily_rate(rows: list[dict]) -> float | None:
    """น้ำสูญเสียทางกายภาพเป็น m3 ต่อวันเต็ม

    ใช้ค่าของวันที่ข้อมูลครบล่าสุดถ้ามี ไม่อย่างนั้นปรับค่าของวันนี้ขึ้นเป็นอัตราต่อวัน
    เพราะวันที่ยังไม่จบจะทำให้ตัวเลขดูดีเกินจริง
    """
    for row in reversed(rows):
        if row["real_loss_l_conn_day"] is not None and row["connection_count"]:
            # real_loss_l_conn_day ถูกปรับเป็นอัตราต่อวันเต็มไว้แล้วในชั้น mart
            return float(row["real_loss_l_conn_day"]) * float(row["connection_count"]) / 1000.0
    last = rows[-1]
    return float(last["real_loss_m3"]) if last["real_loss_m3"] is not None else None


def _leak_action(band, burst_suspected, ili, mnf_slope, recoverable_thb_year, ctxrow) -> str:
    if burst_suspected:
        return ("สงสัยท่อเมนแตก น้ำเข้า DMA พุ่งขึ้นผิดปกติ "
                "ส่งทีมออกสำรวจทันทีและเตรียมแจ้งผู้ใช้น้ำในพื้นที่")
    if int(ctxrow.get("open_leak_wo_count") or 0) > 0:
        return "มีใบสั่งงานซ่อมท่อรั่วเปิดอยู่แล้ว ให้ตามความคืบหน้าก่อนเปิดงานใหม่"
    if band == "LOW":
        return "น้ำสูญเสียอยู่ในระดับที่รับได้ เดินตามแผนตรวจสอบปกติ"

    reasons = []
    if ili is not None and ili > settings.ili_acceptable:
        reasons.append(f"ILI {ili:.1f} สูงกว่าระดับที่ยอมรับได้ ({settings.ili_acceptable:.0f})")
    if mnf_slope is not None and mnf_slope > 0.02:
        reasons.append("น้ำไหลกลางคืนมีแนวโน้มเพิ่มขึ้นต่อเนื่อง แปลว่ารอยรั่วกำลังโต")
    if recoverable_thb_year and recoverable_thb_year > 100_000:
        reasons.append(f"ถ้าซ่อมได้จะคุ้มประมาณ {recoverable_thb_year/1000:,.0f} พันบาทต่อปี")
    if not reasons:
        reasons.append("น้ำสูญเสียเกินเป้าของ DMA ควรทำ step test ช่วงกลางคืน")

    prefix = "จัดทีมสำรวจทันที" if band == "CRITICAL" else "จัดคิวสำรวจในสัปดาห์นี้"
    return f"{prefix}: " + " / ".join(reasons[:3])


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

            health_slope = _slope(info["health"])
            vib_slope = _slope(info["vib"])
            temp_slope = _slope(info["temp"])
            energy_slope = _slope(info["energy"])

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
                    "health_index": _r(health_now, 2),
                    "health_slope": _r(health_slope, 4),
                    "days_to_threshold": days_to_threshold,
                    "vib_slope": _r(vib_slope, 4),
                    "temp_slope": _r(temp_slope, 4),
                    "energy_slope": _r(energy_slope, 5),
                    "alarms_7d": alarms_7d,
                    "downtime_7d": round(downtime_7d, 2),
                    "runtime_hours": live_row.get("runtime_hours"),
                    "days_since_overhaul": _days_since(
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


def _r(value, digits: int):
    return round(value, digits) if value is not None else None


def _days_since(value, today: date) -> int | None:
    if value is None:
        return None
    if hasattr(value, "date"):
        value = value.date()
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return None
    return (today - value).days
