"""fact_work_order: ใบสั่งงานซ่อมจาก CMMS ผูกกับเครื่องสูบและ DMA
"""

from __future__ import annotations

from ....core import db, runlog

WORK_ORDER_SQL = """
INSERT INTO dw.fact_work_order (
    wo_number, asset_kind, asset_code, device_sk, dma_sk, area_sk, alarm_sk, date_sk,
    wo_type, priority, opened_at, started_at, closed_at, response_minutes, repair_minutes,
    labor_hours, part_cost_thb, labor_cost_thb, total_cost_thb,
    water_saved_m3_day, water_value_thb_year, status)
SELECT
    w.wo_number, lk.asset_kind, w.asset_code, lk.device_sk, lk.dma_sk, lk.area_sk,
    al.alarm_sk, dw.date_sk_at(w.opened_at),
    w.wo_type, w.priority, w.opened_at, w.started_at, w.closed_at,
    EXTRACT(EPOCH FROM (w.started_at - w.opened_at)) / 60.0,
    EXTRACT(EPOCH FROM (w.closed_at - COALESCE(w.started_at, w.opened_at))) / 60.0,
    w.labor_hours, w.part_cost_thb, w.labor_cost_thb,
    COALESCE(w.part_cost_thb, 0) + COALESCE(w.labor_cost_thb, 0),
    w.water_saved_m3_day,
    -- มูลค่าน้ำที่กู้คืนได้ต่อปี คิดจากค่าน้ำบวกต้นทางผลิตที่ไม่ต้องเสียเปล่า
    w.water_saved_m3_day * 365 * (COALESCE(a.tariff_thb_m3, 0) + COALESCE(a.production_cost_thb_m3, 0)),
    w.status
  FROM stg.work_order w
  JOIN dw.v_asset_lookup lk      ON lk.asset_code = w.asset_code
  JOIN dw.dim_service_area a     ON a.area_sk = lk.area_sk
  LEFT JOIN dw.dim_alarm al      ON al.alarm_code = w.alarm_code
 WHERE w.loaded_at > %(watermark)s
ON CONFLICT (wo_number) DO UPDATE SET
    started_at           = EXCLUDED.started_at,
    closed_at            = EXCLUDED.closed_at,
    response_minutes     = EXCLUDED.response_minutes,
    repair_minutes       = EXCLUDED.repair_minutes,
    labor_hours          = EXCLUDED.labor_hours,
    part_cost_thb        = EXCLUDED.part_cost_thb,
    labor_cost_thb       = EXCLUDED.labor_cost_thb,
    total_cost_thb       = EXCLUDED.total_cost_thb,
    water_saved_m3_day   = EXCLUDED.water_saved_m3_day,
    water_value_thb_year = EXCLUDED.water_value_thb_year,
    status               = EXCLUDED.status
"""


def load_work_orders() -> None:
    job = "load_work_orders"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=120)
        ctx.watermark_from = watermark
        with db.transaction() as conn:
            ctx.rows_written = conn.execute(WORK_ORDER_SQL, {"watermark": watermark}).rowcount or 0
            row = conn.execute(
                "SELECT max(loaded_at) AS hi, count(*) AS n FROM stg.work_order WHERE loaded_at > %s",
                (watermark,),
            ).fetchone()
        ctx.rows_read = row["n"] if row else 0
        if row and row["hi"]:
            ctx.watermark_to = row["hi"]
            runlog.set_watermark(job, row["hi"])
