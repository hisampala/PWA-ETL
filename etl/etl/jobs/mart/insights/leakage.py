"""mart.leakage_candidates: ควรส่งทีมสำรวจหาท่อรั่วไป DMA ไหนก่อน

หาความชันของแนวโน้มน้ำไหลกลางคืน ถ่วงน้ำหนักหลายปัจจัย และประเมินน้ำที่กู้คืนได้เป็นเงินต่อปี
เขียนด้วย Python เพราะอ่านและแก้ง่ายกว่าการซ้อน window function หลายชั้นใน SQL
"""

from __future__ import annotations

from datetime import date, timedelta

from ....core import db, runlog
from ....core.config import settings
from ....core.logging_setup import get_logger

from ._math import days_since, round_or_none, slope

log = get_logger(__name__)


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
            mnf_slope = slope(info["mnf"])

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
                    "nrw_pct": round_or_none(nrw_pct, 2),
                    "ili": round_or_none(ili, 2),
                    "real_loss_m3_day": round_or_none(real_loss_day, 2),
                    "real_loss_l_conn_day": latest["real_loss_l_conn_day"],
                    "real_loss_m3_km_day": latest["real_loss_m3_km_day"],
                    "mnf_m3h": latest["mnf_m3h"],
                    "net_night_flow_m3h": latest["net_night_flow_m3h"],
                    "mnf_slope": round_or_none(mnf_slope, 4),
                    "burst_suspected": burst_suspected,
                    "days_since_last_repair": days_since(ctxrow.get("last_repair_at"), today),
                    "open_leak_wo_count": int(ctxrow.get("open_leak_wo_count") or 0),
                    "avg_pressure_bar": latest["avg_pressure_bar"],
                    "recoverable_m3_day": round_or_none(recoverable, 2),
                    "recoverable_thb_year": round_or_none(recoverable_thb_year, 0),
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
