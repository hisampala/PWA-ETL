"""ตรวจคุณภาพข้อมูลระดับตาราง (table-level data quality)

ชั้น stg เก็บ flag ของแต่ละแถวไว้แล้ว โมดูลนี้ทำหน้าที่สรุปภาพรวม:
วัดเป็น 5 มิติ (completeness, validity, uniqueness, timeliness, consistency)
แล้วบันทึกผลลง ops.dq_result + mart.dq_daily เพื่อให้ dashboard เห็นสุขภาพ pipeline

ของระบบประปามี check ที่ domain อื่นไม่มี และสำคัญที่สุดคือ **water balance ต้องปิดได้**
ถ้าน้ำจำหน่ายมากกว่าน้ำที่เข้า DMA แปลว่าข้อมูลผิด ไม่ใช่ว่าการประปาทำกำไรจากอากาศ
check ตัวนั้นจับได้ทั้งมาตรวัดน้ำเข้า DMA เสีย ข้อมูล billing ซ้ำ และการ map DMA ผิด
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from psycopg.types.json import Json

from .. import db, runlog
from ..config import settings
from ..logging_setup import get_logger

log = get_logger(__name__)


@dataclass
class Check:
    """นิยาม check หนึ่งตัว: SQL ต้องคืน rows_total, rows_failed และ details"""

    name: str
    layer: str
    table: str
    dimension: str
    sql: str
    warn_ratio: float | None = None
    critical_ratio: float | None = None


# ที่ 100 DMA ข้อมูลเข้ามาประมาณ 200 แถวต่อวินาที
# หน้าต่าง 15 นาทีจึงเท่ากับสแกนแสนกว่าแถวต่อ check ซึ่งทำให้ job กินเวลาหลายสิบวินาที
# 5 นาทีก็ยังเป็นกลุ่มตัวอย่างที่ใหญ่พอจะตัดสินสัดส่วนข้อบกพร่องได้แม่น
WINDOW = "INTERVAL '5 minutes'"

CHECKS: list[Check] = [
    # --- completeness: วัดว่าค่าที่ควรมี หายไปมากแค่ไหน ---
    Check(
        name="pump_core_measures_present",
        layer="stg",
        table="stg.pump_telemetry",
        dimension="completeness",
        sql=f"""
        SELECT count(*) AS rows_total,
               count(*) FILTER (WHERE discharge_bar IS NULL OR flow_m3h IS NULL
                                   OR motor_temp_c IS NULL OR current_amp IS NULL) AS rows_failed,
               jsonb_build_object(
                 'null_discharge', count(*) FILTER (WHERE discharge_bar IS NULL),
                 'null_flow',      count(*) FILTER (WHERE flow_m3h IS NULL),
                 'null_temp',      count(*) FILTER (WHERE motor_temp_c IS NULL),
                 'null_current',   count(*) FILTER (WHERE current_amp IS NULL)
               ) AS details
          FROM stg.pump_telemetry
         WHERE event_ts > now() - {WINDOW}
        """,
    ),
    Check(
        name="dma_flow_measures_present",
        layer="stg",
        table="stg.dma_flow",
        dimension="completeness",
        sql=f"""
        SELECT count(*) AS rows_total,
               count(*) FILTER (WHERE inlet_flow_m3h IS NULL OR zone_pressure_bar IS NULL) AS rows_failed,
               jsonb_build_object(
                 'null_flow',     count(*) FILTER (WHERE inlet_flow_m3h IS NULL),
                 'null_pressure', count(*) FILTER (WHERE zone_pressure_bar IS NULL)
               ) AS details
          FROM stg.dma_flow
         WHERE event_ts > now() - {WINDOW}
        """,
    ),
    # --- validity: แถวที่ validator ปฏิเสธทั้งแถว ---
    Check(
        name="pump_rows_valid",
        layer="stg",
        table="stg.pump_telemetry",
        dimension="validity",
        sql=f"""
        SELECT count(*) AS rows_total,
               count(*) FILTER (WHERE NOT is_valid) AS rows_failed,
               jsonb_build_object(
                 'avg_dq_score', round(avg(dq_score)::numeric, 3),
                 'out_of_range', count(*) FILTER (WHERE 'OUT_OF_RANGE' = ANY(dq_flags)),
                 'coerced',      count(*) FILTER (WHERE 'CAST_COERCED' = ANY(dq_flags)),
                 'negative',     count(*) FILTER (WHERE 'NEGATIVE_VALUE' = ANY(dq_flags))
               ) AS details
          FROM stg.pump_telemetry
         WHERE event_ts > now() - {WINDOW}
        """,
    ),
    # --- uniqueness: ซ้ำซ้อนจาก gateway ที่ส่งซ้ำ ---
    Check(
        name="pump_msg_id_unique",
        layer="raw",
        table="raw.pump_telemetry",
        dimension="uniqueness",
        sql=f"""
        WITH ids AS (
            SELECT payload->>'msg_id' AS msg_id, count(*) AS n
              FROM raw.pump_telemetry
             WHERE ingest_ts > now() - {WINDOW} AND payload ? 'msg_id'
             GROUP BY 1
        )
        SELECT COALESCE(sum(n), 0) AS rows_total,
               COALESCE(sum(n - 1) FILTER (WHERE n > 1), 0) AS rows_failed,
               jsonb_build_object('duplicate_ids', count(*) FILTER (WHERE n > 1)) AS details
          FROM ids
        """,
    ),
    # --- timeliness: ข้อมูลมาช้ากว่าที่ยอมรับได้แค่ไหน ---
    Check(
        name="pump_arrival_lag",
        layer="stg",
        table="stg.pump_telemetry",
        dimension="timeliness",
        sql=f"""
        SELECT count(*) AS rows_total,
               count(*) FILTER (WHERE is_late) AS rows_failed,
               jsonb_build_object(
                 'avg_lag_seconds', round(avg(lag_seconds)::numeric, 2),
                 'p95_lag_seconds', round(percentile_cont(0.95) WITHIN GROUP (ORDER BY lag_seconds)::numeric, 2),
                 'max_lag_seconds', round(max(lag_seconds)::numeric, 2)
               ) AS details
          FROM stg.pump_telemetry
         WHERE event_ts > now() - {WINDOW}
        """,
        warn_ratio=0.05,
        critical_ratio=0.20,
    ),
    # --- timeliness: อุปกรณ์และ DMA ที่เงียบไป ---
    Check(
        name="pump_reporting_coverage",
        layer="dw",
        table="dw.dim_device",
        dimension="timeliness",
        sql="""
        SELECT count(*) AS rows_total,
               count(*) FILTER (WHERE comm_state <> 'LIVE') AS rows_failed,
               jsonb_build_object(
                 'offline', count(*) FILTER (WHERE comm_state = 'OFFLINE'),
                 'stale',   count(*) FILTER (WHERE comm_state = 'STALE')
               ) AS details
          FROM mart.v_pump_live
        """,
        warn_ratio=0.10,
        critical_ratio=0.34,
    ),
    Check(
        name="dma_reporting_coverage",
        layer="dw",
        table="dw.dim_dma",
        dimension="timeliness",
        sql="""
        SELECT count(*) AS rows_total,
               count(*) FILTER (WHERE comm_state <> 'LIVE') AS rows_failed,
               jsonb_build_object(
                 'offline', count(*) FILTER (WHERE comm_state = 'OFFLINE'),
                 'stale',   count(*) FILTER (WHERE comm_state = 'STALE')
               ) AS details
          FROM mart.v_dma_live
        """,
        warn_ratio=0.05,
        critical_ratio=0.25,
    ),
    # --- timeliness: ข้อมูล billing ต้องมาทันคิด water balance ---
    Check(
        name="billing_feed_freshness",
        layer="stg",
        table="stg.dma_billing",
        dimension="timeliness",
        sql="""
        SELECT (SELECT count(*) FROM dw.dim_dma) AS rows_total,
               (SELECT count(*) FROM dw.dim_dma dma
                 WHERE NOT EXISTS (
                     SELECT 1 FROM stg.dma_billing b
                      WHERE b.dma_code = dma.dma_code
                        AND b.event_ts > now() - INTERVAL '30 minutes')) AS rows_failed,
               jsonb_build_object(
                 'latest_billing_at', (SELECT max(event_ts) FROM stg.dma_billing)
               ) AS details
        """,
        warn_ratio=0.01,
        critical_ratio=0.50,
    ),
    # --- consistency: แถวที่ขึ้น stg แล้วแต่ไม่ไปถึง dw (dimension join หลุด) ---
    Check(
        name="staging_to_warehouse_parity",
        layer="dw",
        table="dw.fact_pump_telemetry",
        dimension="consistency",
        # ทั้งสองฝั่งต้องใช้หน้าต่างเวลาเดียวกัน
        #
        # เดิมฝั่ง stg ใช้ 20→2 นาที (18 นาที) แต่ฝั่ง dw ใช้ 10→2 นาที (8 นาที)
        # ทำให้ตัวหารกับตัวตั้งไม่ใช่ข้อมูลชุดเดียวกัน
        # check จึงรายงานว่าไม่ผ่านราว 55% ตลอดเวลาโดยที่ pipeline ไม่ได้มีปัญหา
        # ซึ่งเป็น alarm หลอกที่ทำให้คนเลิกเชื่อหน้า DQ ทั้งหน้า
        sql="""
        WITH s AS (
            SELECT count(*) AS n FROM stg.pump_telemetry
             WHERE is_valid AND event_ts > now() - INTERVAL '20 minutes'
                            AND event_ts < now() - INTERVAL '2 minutes'
        ), f AS (
            SELECT count(*) AS n FROM dw.fact_pump_telemetry
             WHERE event_ts > now() - INTERVAL '20 minutes'
                            AND event_ts < now() - INTERVAL '2 minutes'
        )
        SELECT s.n AS rows_total,
               GREATEST(0, s.n - f.n) AS rows_failed,
               jsonb_build_object('staged', s.n, 'warehoused', f.n) AS details
          FROM s, f
        """,
        # 2% แคบเกินไปสำหรับการทำงานปกติ
        #
        # fact load รันทุก 10 วินาทีและใช้เวลาราว 2.4 วินาที คิวที่ค้างระหว่างรอบ
        # จึงอยู่ที่ราว 20–30 วินาทีของข้อมูล = ราว 2.5% ของหน้าต่าง 18 นาที
        # วัดได้จริง 2.47% ขณะที่ pipeline ตามทัน (backlog ไม่โต)
        # ตั้ง 5% เพื่อให้เตือนเฉพาะเมื่อตามไม่ทันจริง
        warn_ratio=0.05,
        critical_ratio=0.10,
    ),
    # --- consistency: water balance ต้องปิดได้ ---
    # น้ำจำหน่ายมากกว่าน้ำที่เข้า DMA เป็นไปไม่ได้ทางกายภาพ
    # และ NRW เกิน 80% ก็สูงเกินกว่าที่ DMA จริงจะเป็นได้ ทั้งสองกรณีคือข้อมูลผิด
    Check(
        name="water_balance_closure",
        layer="dw",
        table="dw.fact_dma_hourly",
        dimension="consistency",
        sql="""
        SELECT count(*) AS rows_total,
               count(*) FILTER (
                   WHERE h.billed_m3 > h.system_input_m3 * 1.02
                      OR (h.system_input_m3 > 0
                          AND h.nrw_m3 / h.system_input_m3 > 0.80)
               ) AS rows_failed,
               jsonb_build_object(
                 'billed_exceeds_input', count(*) FILTER (WHERE h.billed_m3 > h.system_input_m3 * 1.02),
                 'nrw_above_80pct', count(*) FILTER (
                     WHERE h.system_input_m3 > 0 AND h.nrw_m3 / h.system_input_m3 > 0.80),
                 'avg_nrw_pct', round((100 * avg(h.nrw_m3 / NULLIF(h.system_input_m3, 0)))::numeric, 2)
               ) AS details
          FROM dw.fact_dma_hourly h
         WHERE h.hour_ts > now() - INTERVAL '3 hours'
           AND h.billed_m3 > 0
        """,
        warn_ratio=0.05,
        critical_ratio=0.25,
    ),
    # --- consistency: ค่าที่ขัดแย้งกันเอง ---
    Check(
        name="status_measure_agreement",
        layer="dw",
        table="dw.fact_pump_telemetry",
        dimension="consistency",
        sql=f"""
        SELECT count(*) AS rows_total,
               count(*) FILTER (
                   WHERE (status = 'RUNNING' AND COALESCE(flow_m3h, 0) < 0.5)
                      OR (status = 'STANDBY' AND COALESCE(current_amp, 0) > 1)
               ) AS rows_failed,
               jsonb_build_object(
                 'running_no_flow', count(*) FILTER (WHERE status = 'RUNNING' AND COALESCE(flow_m3h, 0) < 0.5),
                 'standby_with_current', count(*) FILTER (WHERE status = 'STANDBY' AND COALESCE(current_amp, 0) > 1)
               ) AS details
          FROM dw.fact_pump_telemetry
         WHERE event_ts > now() - {WINDOW}
        """,
    ),
    # --- consistency: ผลรวม flow ของเครื่องสูบควรใกล้เคียงมาตรวัดน้ำเข้า DMA ---
    # ต่างกันเกิน 15% แปลว่ามาตรวัดน้ำเข้า DMA คลาด หรือมีการจ่ายน้ำเข้า DMA จากทางอื่นที่ไม่ได้วัด
    Check(
        name="pump_vs_bulk_meter_agreement",
        layer="dw",
        table="dw.fact_dma_hourly",
        dimension="consistency",
        sql="""
        WITH pump AS (
            SELECT e.dma_sk, e.hour_ts, sum(e.volume_m3) AS pump_volume
              FROM dw.fact_energy_hourly e
             WHERE e.hour_ts > now() - INTERVAL '3 hours' AND e.dma_sk IS NOT NULL
             GROUP BY 1, 2
        )
        SELECT count(*) AS rows_total,
               count(*) FILTER (
                   WHERE h.system_input_m3 > 1
                     AND abs(p.pump_volume - h.system_input_m3) / h.system_input_m3 > 0.15
               ) AS rows_failed,
               jsonb_build_object(
                 'avg_abs_diff_pct', round((100 * avg(
                     abs(p.pump_volume - h.system_input_m3) / NULLIF(h.system_input_m3, 0)))::numeric, 2)
               ) AS details
          FROM dw.fact_dma_hourly h
          JOIN pump p ON p.dma_sk = h.dma_sk AND p.hour_ts = h.hour_ts
         WHERE h.system_input_m3 > 1
        """,
        warn_ratio=0.10,
        critical_ratio=0.40,
    ),
]

# DQ_DAILY_SQL อ่านจาก continuous aggregate รายชั่วโมง ไม่สแกนตารางดิบ
#
# เดิมสแกน raw + stg + dw ย้อนหลัง 2 วัน (ราว 4.8 ล้านแถว) ทุก 180 วินาที
# ใช้เวลา 29 วินาที วัดแล้วพบว่าต้นทุนคือจำนวนแถวที่สแกน ไม่ใช่ตัวนับตัวใด
#
# ตอนนี้รวมจาก 24 แถวต่อวันต่อแหล่ง
#   raw.cagg_pump_landed_5m  (migration 015, bucket 5 นาที)
#   stg.cagg_pump_dq_5m      (migration 015, bucket 5 นาที)
#   dw.cagg_pump_rows_5m     (migration 015, bucket 5 นาที)
#
# ไม่ใช้ dw.cagg_pump_1m ที่มี sample_count ให้แล้ว เพราะ cagg ตัวนั้น
# เก็บ partial ของ aggregate ราว 20 ตัวต่อแถว การสแกนเพื่อเอาคอลัมน์เดียว
# ใช้เวลา 10.6 วินาทีจากทั้งคำสั่ง 11.8 วินาที (วัดด้วย EXPLAIN ANALYZE)
#
# bucket เป็น 5 นาทีเพราะ real-time aggregation ต้องคำนวณ bucket ที่ยังไม่ปิด
# จากตารางดิบทุกครั้งที่ query ถ้า bucket เป็นรายชั่วโมงจะสแกนได้ถึง 5 แสนแถว
#
# ค่าเฉลี่ยคำนวณจาก sum ÷ count ไม่ใช่ avg ของ avg รายชั่วโมง
# เพราะจำนวนแถวแต่ละชั่วโมงไม่เท่ากัน
#
# สแกนเฉพาะวันนี้ แถวของเมื่อวานถูกคำนวณครบแล้วก่อนเที่ยงคืน
#
# ทุก CTE ประกาศเป็น MATERIALIZED
#
# PostgreSQL 12 ขึ้นไป inline CTE ที่ถูกอ้างครั้งเดียวโดยอัตโนมัติ
# แต่ cagg ที่เปิด real-time เป็น view ที่มี UNION ALL ข้างใน
# เมื่อถูก inline แล้ว join กับ dim_date planner เลือกแผนที่แย่กว่ามาก
# วัดได้ 23.3 วินาที ขณะที่ query แต่ละตัวแยกกันรวมเพียงราว 2.3 วินาที
# MATERIALIZED บังคับให้คำนวณแต่ละก้อนครั้งเดียวแล้วเก็บผลไว้

# แปลง timestamptz เป็น date_sk ด้วยนิพจน์ตรง ไม่เรียก dw.date_sk_at()
#
# ฟังก์ชันให้ผลเหมือนกันทุกแถว แต่ query นี้สแกน 1.6 ล้านแถวต่อตาราง
# และ PostgreSQL ไม่ inline ฟังก์ชันนี้ ทำให้จ่ายค่าเรียกฟังก์ชันทุกแถว
# วัดบน stg.pump_telemetry 1.59 ล้านแถว (2026-11-27) สลับวัดในเซสชันเดียวกัน:
#   dw.date_sk_at(event_ts)   8,455 ms / 5,503 ms
#   นิพจน์ตรงข้างล่าง         1,138 ms / 1,806 ms
# ส่วน count(*) เปล่า ๆ ใช้ 1,655 ms จึงเหลือค่าใช้จ่ายของการแปลงวันแทบไม่เหลือ
def _date_sk(col: str) -> str:
    return f"to_char(({col} AT TIME ZONE %(tz)s)::date, 'YYYYMMDD')::int"


DQ_DAILY_SQL = f"""
INSERT INTO mart.dq_daily (
    date_sk, full_date, rows_landed, rows_staged, rows_warehoused, rows_rejected,
    duplicate_rows, late_rows, invalid_rows, null_measure_rows, out_of_range_rows,
    avg_dq_score, avg_lag_seconds, max_lag_seconds, completeness_pct, built_at)
WITH landed AS MATERIALIZED (
    SELECT {_date_sk('bucket')} AS date_sk, sum(rows_landed) AS n
      FROM raw.cagg_pump_landed_5m
     WHERE bucket >= current_date
     GROUP BY 1
), staged AS MATERIALIZED (
    SELECT {_date_sk('bucket')} AS date_sk,
           sum(rows_staged)                              AS n,
           sum(invalid_rows)                             AS invalid,
           sum(late_rows)                                AS late,
           sum(null_measure_rows)                        AS null_measures,
           sum(out_of_range_rows)                        AS out_of_range,
           sum(dq_score_sum) / NULLIF(sum(dq_score_n), 0) AS avg_score,
           sum(lag_sum) / NULLIF(sum(lag_n), 0)           AS avg_lag,
           max(lag_max)                                   AS max_lag
      FROM stg.cagg_pump_dq_5m
     WHERE bucket >= current_date
     GROUP BY 1
), warehoused AS MATERIALIZED (
    SELECT {_date_sk('bucket')} AS date_sk, sum(rows_warehoused) AS n
      FROM dw.cagg_pump_rows_5m
     WHERE bucket >= current_date
     GROUP BY 1
), rejected AS MATERIALIZED (
    SELECT {_date_sk('created_at')} AS date_sk, count(*) AS n
      FROM ops.dead_letter
     WHERE created_at >= current_date
     GROUP BY 1
)
SELECT dd.date_sk,
       dd.full_date,
       COALESCE(l.n, 0),
       COALESCE(s.n, 0),
       COALESCE(w.n, 0),
       COALESCE(r.n, 0),
       GREATEST(0, COALESCE(l.n, 0) - COALESCE(s.n, 0) - COALESCE(r.n, 0)),
       COALESCE(s.late, 0),
       COALESCE(s.invalid, 0),
       COALESCE(s.null_measures, 0),
       COALESCE(s.out_of_range, 0),
       round(s.avg_score::numeric, 4),
       round(s.avg_lag::numeric, 2),
       round(s.max_lag::numeric, 2),
       round((100.0 * COALESCE(w.n, 0) / NULLIF(COALESCE(l.n, 0), 0))::numeric, 2),
       now()
  FROM dw.dim_date dd
  LEFT JOIN landed l     ON l.date_sk = dd.date_sk
  LEFT JOIN staged s     ON s.date_sk = dd.date_sk
  LEFT JOIN warehoused w ON w.date_sk = dd.date_sk
  LEFT JOIN rejected r   ON r.date_sk = dd.date_sk
 WHERE dd.full_date = current_date
ON CONFLICT (date_sk) DO UPDATE SET
    rows_landed       = EXCLUDED.rows_landed,
    rows_staged       = EXCLUDED.rows_staged,
    rows_warehoused   = EXCLUDED.rows_warehoused,
    rows_rejected     = EXCLUDED.rows_rejected,
    duplicate_rows    = EXCLUDED.duplicate_rows,
    late_rows         = EXCLUDED.late_rows,
    invalid_rows      = EXCLUDED.invalid_rows,
    null_measure_rows = EXCLUDED.null_measure_rows,
    out_of_range_rows = EXCLUDED.out_of_range_rows,
    avg_dq_score      = EXCLUDED.avg_dq_score,
    avg_lag_seconds   = EXCLUDED.avg_lag_seconds,
    max_lag_seconds   = EXCLUDED.max_lag_seconds,
    completeness_pct  = EXCLUDED.completeness_pct,
    built_at          = now()
"""


def run_quality_checks() -> None:
    """รัน check ทุกตัว บันทึกผล แล้ว log เตือนเฉพาะตัวที่ไม่ผ่าน"""
    job = "run_quality_checks"
    with runlog.job_run(job) as ctx:
        failed_critical = 0
        failed_warning = 0

        for check in CHECKS:
            row = db.fetch_one(check.sql)
            if row is None:
                continue
            rows_total = int(row.get("rows_total") or 0)
            rows_failed = int(row.get("rows_failed") or 0)
            ratio = (rows_failed / rows_total) if rows_total else 0.0

            warn = check.warn_ratio if check.warn_ratio is not None else settings.dq_warn_ratio
            crit = check.critical_ratio if check.critical_ratio is not None else settings.dq_critical_ratio

            if ratio >= crit:
                severity, passed = "critical", False
                failed_critical += 1
            elif ratio >= warn:
                severity, passed = "warning", False
                failed_warning += 1
            else:
                severity, passed = "info", True

            details = row.get("details") or {}
            if isinstance(details, str):
                details = json.loads(details)

            db.execute(
                """
                INSERT INTO ops.dq_result (
                    run_id, layer, table_name, check_name, dimension, severity,
                    passed, rows_total, rows_failed, threshold, details)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    ctx.run_id, check.layer, check.table, check.name, check.dimension,
                    severity, passed, rows_total, rows_failed, warn, Json(details),
                ),
            )
            ctx.rows_read += rows_total
            if not passed:
                log.warning(
                    "DQ %s [%s] %s: ไม่ผ่าน %d/%d (%.2f%%) %s",
                    severity.upper(), check.dimension, check.name,
                    rows_failed, rows_total, ratio * 100, details,
                )

        # job นี้รันทุก 180 วินาที แต่ dq_daily เป็นภาพรวมรายวัน
        # ไม่จำเป็นต้องสร้างใหม่ถี่เท่ากัน จึงเว้นระยะตาม DQ_DAILY_SECONDS
        # ใช้ built_at ของแถวเองเป็นตัวจำ ไม่ต้องเพิ่ม watermark หรือ job ใหม่
        fresh = db.fetch_one(
            """
            SELECT built_at > now() - make_interval(secs => %(every)s) AS fresh
              FROM mart.dq_daily
             WHERE date_sk = dw.date_sk_at(now(), %(tz)s)
            """,
            {"every": settings.dq_daily_interval_seconds, "tz": settings.timezone},
        )
        if fresh and fresh["fresh"]:
            ctx.add_metric("dq_daily", "skipped")
        else:
            db.execute(DQ_DAILY_SQL, {"tz": settings.timezone})
            ctx.add_metric("dq_daily", "rebuilt")
        ctx.rows_written = len(CHECKS)
        ctx.add_metric("critical_failures", failed_critical)
        ctx.add_metric("warnings", failed_warning)
