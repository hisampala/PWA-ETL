"""stg -> dw: ตาราง fact

การโหลด fact ใช้ SQL แบบ set-based โดยเจตนา การ lookup dimension การคำนวณค่าทางวิศวกรรม
และการทดสอบความผิดปกติทางสถิติ ทำในฐานข้อมูลทั้งหมด คือทำอยู่ข้างข้อมูล
ไม่ต้องดึงข้อมูลหลายล้านแถวเข้ามาใน Python
ฝั่ง Python รับผิดชอบเรื่องช่วงเวลา watermark และ log การรัน
"""

from __future__ import annotations

from .. import db, runlog
from ..config import settings
from ..logging_setup import get_logger

log = get_logger(__name__)


def _batch_window(job: str, table: str, watermark):
    """ขอบบนของ loaded_at สำหรับรอบนี้ ดูเหตุผลที่ runlog.batch_bound"""
    return runlog.batch_bound(job, table, "loaded_at", watermark)


def _finish(ctx, job: str, hi, read: int, written: int) -> None:
    ctx.rows_read = read
    ctx.rows_written = written
    ctx.watermark_to = hi
    runlog.set_watermark(job, hi)

# ---------------------------------------------------------------------------
# fact_pump_telemetry
# ---------------------------------------------------------------------------
# การเลือกแถวอิงจาก stg.loaded_at ไม่ใช่ event_ts ข้อความที่มาช้าเป็นนาทีจึงยังถูกหยิบไป
# และต้องอ่านช่วงแวดล้อมด้วย (ข้อมูล 10 นาทีของเครื่องเดียวกัน) เพราะทั้งระยะเวลาระหว่าง
# สองค่าวัด และค่า baseline แบบเลื่อนหน้าต่าง ต้องใช้แถวข้างเคียงในการคำนวณ
FACT_PUMP_SQL = """
WITH new_rows AS (
    SELECT msg_id, event_ts, device_code
      FROM stg.pump_telemetry
     WHERE loaded_at > %(watermark)s AND loaded_at <= %(hi)s AND is_valid
),
bounds AS (
    SELECT min(event_ts) - INTERVAL '5 minutes' AS lo, max(event_ts) AS hi FROM new_rows
),
context AS (
    SELECT s.*,
           lag(s.event_ts)                                  OVER w_order AS prev_ts,
           -- คำนวณค่าเฉลี่ยและส่วนเบี่ยงเบนจาก sum กับ sum ของกำลังสอง
           -- ไม่เรียก stddev_samp() บน moving frame โดยตรง
           --
           -- PostgreSQL มี inverse transition ให้ sum และ count จึงเลื่อนหน้าต่างได้ในเวลา O(1)
           -- แต่ไม่มีให้ stddev_samp ทำให้ต้องคำนวณใหม่ทั้งหน้าต่างทุกแถว
           -- วัดด้วย EXPLAIN ANALYZE (2026-11-27): WindowAgg ตัวที่มี stddev_samp
           -- ใช้ 7.3 วินาทีจากทั้งคำสั่ง 16.1 วินาที ขณะที่การอ่านข้อมูลใช้ 161 ms
           --
           -- sd = sqrt((sum(x^2) - sum(x)^2 / n) / (n - 1)) ซึ่งเท่ากับ stddev_samp
           -- GREATEST(0, ...) กันค่าติดลบเล็ก ๆ จากความคลาดเคลื่อนของเลขทศนิยม
           --
           -- ต้อง cast เป็น numeric ไม่ใช่ปล่อยเป็น double precision
           -- เพราะ PostgreSQL ให้ inverse transition เฉพาะ sum ของ numeric
           -- ส่วน sum ของ float8 ไม่มี (การลบ float ไม่แม่นพอ) ถ้าไม่ cast
           -- จะยังคำนวณใหม่ทั้งหน้าต่างทุกแถวเหมือนเดิม วัดแล้วไม่เร็วขึ้นเลย
           count(s.motor_temp_c)                                    OVER w_base AS temp_n,
           sum(s.motor_temp_c::numeric)                              OVER w_base AS temp_sum,
           sum((s.motor_temp_c::numeric) ^ 2)                        OVER w_base AS temp_sumsq,
           count(s.vibration_mms)                                   OVER w_base AS vib_n,
           sum(s.vibration_mms::numeric)                             OVER w_base AS vib_sum,
           sum((s.vibration_mms::numeric) ^ 2)                       OVER w_base AS vib_sumsq
      FROM stg.pump_telemetry s, bounds b
     WHERE s.is_valid AND s.event_ts >= b.lo AND s.event_ts <= b.hi
       -- พื้นล่างแบบคงที่จาก watermark ต้องมีคู่กับ b.lo ซึ่งเป็นค่าที่คำนวณตอนรัน
       -- PostgreSQL ตัด chunk ล่วงหน้าจากค่าคงที่ได้ แต่จาก b.lo ไม่ได้ (อยู่ใน Join Filter)
       -- ถ้าไม่มีบรรทัดนี้ chunk ของ stg ที่บีบอัดแล้วจะถูกคลายทีละ segment ทุกรอบ
       -- วัดเมื่อ 2026-11-28: 42 ms กลายเป็น 8 นาทีขึ้นไป (ดู etl/sql/020)
       -- 2 ชั่วโมงกว้างพอเสมอ เพราะ b.lo = min(event_ts ของ batch) - 5 นาที
       -- และ batch คือแถวที่ loaded_at เพิ่งเกิน watermark จึงห่างกันแค่ lag ไม่กี่วินาที
       AND s.event_ts >= %(watermark)s - INTERVAL '2 hours'
       AND s.device_code IN (SELECT device_code FROM new_rows)
    WINDOW w_order AS (PARTITION BY s.device_code ORDER BY s.event_ts),
           w_base  AS (PARTITION BY s.device_code ORDER BY s.event_ts
                       ROWS BETWEEN 90 PRECEDING AND 1 PRECEDING)
),
stats AS (
    SELECT c.*,
           (c.temp_sum / NULLIF(c.temp_n, 0))::double precision AS temp_base,
           (c.vib_sum  / NULLIF(c.vib_n, 0))::double precision  AS vib_base,
           sqrt(GREATEST(0, (c.temp_sumsq - c.temp_sum ^ 2 / NULLIF(c.temp_n, 0))
                            / NULLIF(c.temp_n - 1, 0)))::double precision AS temp_sd,
           sqrt(GREATEST(0, (c.vib_sumsq - c.vib_sum ^ 2 / NULLIF(c.vib_n, 0))
                            / NULLIF(c.vib_n - 1, 0)))::double precision  AS vib_sd
      FROM context c
),
joined AS (
    SELECT c.*,
           d.device_sk, d.station_sk, d.dma_sk, d.area_sk,
           d.temp_warn_c, d.temp_alarm_c, d.vib_warn_mms, d.vib_alarm_mms,
           d.current_warn_a, d.suction_min_bar, d.rated_power_kw, d.rated_flow_m3h,
           al.alarm_sk,
           LEAST(GREATEST(COALESCE(EXTRACT(EPOCH FROM (c.event_ts - c.prev_ts)), 2.0), 0.5), 120.0) AS dt_seconds
      FROM stats c
      JOIN new_rows n      ON n.msg_id = c.msg_id AND n.event_ts = c.event_ts
      JOIN dw.dim_device d ON d.device_code = c.device_code AND d.is_current
      JOIN dw.dim_alarm al ON al.alarm_code = c.alarm_code
),
derived AS (
    SELECT j.*,
           GREATEST(0, COALESCE(j.discharge_bar, 0) - COALESCE(j.suction_bar, 0)) AS head_bar,
           COALESCE(j.flow_m3h, 0) * j.dt_seconds / 3600.0                        AS volume_m3,
           COALESCE(j.power_kw, 0) * j.dt_seconds / 3600.0                        AS energy_kwh
      FROM joined j
),
measured AS (
    SELECT d.*,
           (d.head_bar * 1e5 * (COALESCE(d.flow_m3h, 0) / 3600.0)) / 1000.0 AS hydraulic_kw,
           -- kWh ต่อน้ำ 1 m3: kW หารด้วย m3/h ได้หน่วยนี้พอดี เป็น KPI หลักด้านพลังงาน
           CASE WHEN d.flow_m3h > 0.5 AND d.power_kw IS NOT NULL
                THEN d.power_kw / d.flow_m3h
           END AS specific_energy_kwh_m3,
           d.temp_alarm_c  - d.motor_temp_c  AS temp_margin_c,
           d.vib_alarm_mms - d.vibration_mms AS vib_margin_mms
      FROM derived d
),
scored AS (
    SELECT m.*,
           CASE WHEN m.power_kw > 0.2
                THEN LEAST(95.0, GREATEST(0.0, 100.0 * m.hydraulic_kw / m.power_kw))
           END AS efficiency_pct
      FROM measured m
),
final AS (
    SELECT s.*,
           -- health คิดเฉพาะตอนเดินเครื่อง: เครื่องที่จอดอยู่ไม่มีความร้อนและความสั่น
           -- ให้เป็น NULL จะดีกว่าให้ 100 เพราะไม่อย่างนั้นช่วงจอดจะดันค่าเฉลี่ยรายวันให้สวยเกินจริง
           CASE WHEN s.status IN ('RUNNING', 'FAULT') THEN
           GREATEST(0.0, 100.0
             - LEAST(35.0, 35.0 * GREATEST(0.0,
                 (COALESCE(s.motor_temp_c, 0) - s.temp_warn_c)
                 / NULLIF(s.temp_alarm_c - s.temp_warn_c, 0)))
             - LEAST(35.0, 35.0 * GREATEST(0.0,
                 (COALESCE(s.vibration_mms, 0) - s.vib_warn_mms)
                 / NULLIF(s.vib_alarm_mms - s.vib_warn_mms, 0)))
             - LEAST(20.0, 20.0 * GREATEST(0.0, (70.0 - COALESCE(s.efficiency_pct, 70.0)) / 70.0))
             - LEAST(10.0, 10.0 * GREATEST(0.0,
                 (COALESCE(s.current_amp, 0) - s.current_warn_a)
                 / NULLIF(s.current_warn_a * 0.3, 0)))
           ) END AS health_index,
           array_remove(ARRAY[
               CASE WHEN s.motor_temp_c  > s.temp_alarm_c    THEN 'TEMP_ABOVE_ALARM'    END,
               CASE WHEN s.vibration_mms > s.vib_alarm_mms   THEN 'VIB_ABOVE_ALARM'     END,
               CASE WHEN s.current_amp   > s.current_warn_a  THEN 'CURRENT_ABOVE_WARN'  END,
               CASE WHEN s.status = 'RUNNING' AND s.suction_bar < s.suction_min_bar
                    THEN 'SUCTION_BELOW_MIN' END,
               CASE WHEN s.temp_sd > 0.3  AND s.motor_temp_c  > s.temp_base + 3 * s.temp_sd
                    THEN 'TEMP_SPIKE_3SIGMA' END,
               CASE WHEN s.vib_sd  > 0.05 AND s.vibration_mms > s.vib_base  + 3 * s.vib_sd
                    THEN 'VIB_SPIKE_3SIGMA' END,
               CASE WHEN s.status = 'RUNNING' AND s.flow_m3h < s.rated_flow_m3h * 0.15
                    THEN 'FLOW_COLLAPSE' END,
               CASE WHEN s.status = 'RUNNING' AND s.efficiency_pct < 35 THEN 'EFFICIENCY_LOSS' END,
               CASE WHEN s.specific_energy_kwh_m3 > %(energy_benchmark)s * 1.6
                    THEN 'ENERGY_EXCESS' END,
               CASE WHEN s.dq_score < 0.6 THEN 'LOW_DATA_QUALITY' END
           ], NULL) AS anomaly_reasons
      FROM scored s
)
INSERT INTO dw.fact_pump_telemetry (
    event_ts, device_sk, station_sk, dma_sk, area_sk, alarm_sk, date_sk, shift_sk, status,
    suction_bar, discharge_bar, head_bar, flow_m3h, motor_temp_c, current_amp, voltage_v,
    power_kw, vibration_mms, rpm, runtime_hours, dt_seconds, volume_m3, energy_kwh,
    specific_energy_kwh_m3, hydraulic_kw, efficiency_pct, temp_margin_c, vib_margin_mms,
    health_index, is_running, is_anomaly, anomaly_reasons, dq_score, msg_id)
SELECT
    f.event_ts, f.device_sk, f.station_sk, f.dma_sk, f.area_sk, f.alarm_sk,
    dw.date_sk_at(f.event_ts), dw.shift_sk_at(f.event_ts), f.status,
    f.suction_bar, f.discharge_bar, f.head_bar, f.flow_m3h, f.motor_temp_c,
    f.current_amp, f.voltage_v, f.power_kw, f.vibration_mms, f.rpm, f.runtime_hours,
    f.dt_seconds, f.volume_m3, f.energy_kwh, f.specific_energy_kwh_m3, f.hydraulic_kw, f.efficiency_pct,
    f.temp_margin_c, f.vib_margin_mms, f.health_index,
    f.status = 'RUNNING',
    cardinality(f.anomaly_reasons) > 0,
    f.anomaly_reasons,
    f.dq_score,
    f.msg_id::uuid
FROM final f
ON CONFLICT (device_sk, event_ts, msg_id) DO UPDATE SET
    alarm_sk        = EXCLUDED.alarm_sk,
    status          = EXCLUDED.status,
    dt_seconds      = EXCLUDED.dt_seconds,
    energy_kwh      = EXCLUDED.energy_kwh,
    volume_m3       = EXCLUDED.volume_m3,
    efficiency_pct  = EXCLUDED.efficiency_pct,
    health_index    = EXCLUDED.health_index,
    is_anomaly      = EXCLUDED.is_anomaly,
    anomaly_reasons = EXCLUDED.anomaly_reasons,
    dq_score        = EXCLUDED.dq_score
"""


def load_fact_pump_telemetry() -> None:
    job = "load_fact_pump_telemetry"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=5)
        ctx.watermark_from = watermark
        hi, read = _batch_window(job, "stg.pump_telemetry", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_PUMP_SQL,
                {
                    "watermark": watermark,
                    "hi": hi,
                    "energy_benchmark": settings.energy_benchmark_kwh_m3,
                },
            ).rowcount or 0
        _finish(ctx, job, hi, read, written)


# ---------------------------------------------------------------------------
# fact_dma_flow — น้ำเข้า DMA และแรงดันบริการ
# ---------------------------------------------------------------------------
# การตรวจ FLOW_SURGE_3SIGMA ที่นี่คือกลไกจับท่อเมนแตกแบบอัตโนมัติ
# ท่อแตกทำให้น้ำเข้า DMA พุ่งขึ้นผิดปกติพร้อมกับแรงดันที่ตกลง สองสัญญาณนี้เกิดคู่กันเสมอ
FACT_DMA_FLOW_SQL = """
WITH new_rows AS (
    SELECT msg_id, event_ts, dma_code
      FROM stg.dma_flow
     WHERE loaded_at > %(watermark)s AND loaded_at <= %(hi)s AND is_valid
),
bounds AS (
    SELECT min(event_ts) - INTERVAL '6 minutes' AS lo, max(event_ts) AS hi FROM new_rows
),
context AS (
    SELECT s.*,
           lag(s.event_ts)                           OVER w_order AS prev_ts,
           -- เหตุผลของการใช้ sum กับ sum ของกำลังสองแทน stddev_samp
           -- และเหตุผลที่ต้อง cast เป็น numeric อยู่ที่ FACT_PUMP_SQL
           -- วัดบน 84,262 แถว: stddev_samp 4,577/2,937 ms, numeric 1,599/2,013 ms
           count(s.inlet_flow_m3h)                   OVER w_base AS flow_n,
           sum(s.inlet_flow_m3h::numeric)            OVER w_base AS flow_sum,
           sum((s.inlet_flow_m3h::numeric) ^ 2)      OVER w_base AS flow_sumsq,
           count(s.zone_pressure_bar)                OVER w_base AS pressure_n,
           sum(s.zone_pressure_bar::numeric)         OVER w_base AS pressure_sum,
           sum((s.zone_pressure_bar::numeric) ^ 2)   OVER w_base AS pressure_sumsq
      FROM stg.dma_flow s, bounds b
     WHERE s.is_valid AND s.event_ts >= b.lo AND s.event_ts <= b.hi
       -- พื้นล่างแบบคงที่จาก watermark ต้องมีคู่กับ b.lo ซึ่งเป็นค่าที่คำนวณตอนรัน
       -- PostgreSQL ตัด chunk ล่วงหน้าจากค่าคงที่ได้ แต่จาก b.lo ไม่ได้ (อยู่ใน Join Filter)
       -- ถ้าไม่มีบรรทัดนี้ chunk ของ stg ที่บีบอัดแล้วจะถูกคลายทีละ segment ทุกรอบ
       -- วัดเมื่อ 2026-11-28: 42 ms กลายเป็น 8 นาทีขึ้นไป (ดู etl/sql/020)
       -- 2 ชั่วโมงกว้างพอเสมอ เพราะ b.lo = min(event_ts ของ batch) - 5 นาที
       -- และ batch คือแถวที่ loaded_at เพิ่งเกิน watermark จึงห่างกันแค่ lag ไม่กี่วินาที
       AND s.event_ts >= %(watermark)s - INTERVAL '2 hours'
       AND s.dma_code IN (SELECT dma_code FROM new_rows)
    WINDOW w_order AS (PARTITION BY s.dma_code ORDER BY s.event_ts),
           w_base  AS (PARTITION BY s.dma_code ORDER BY s.event_ts
                       ROWS BETWEEN 120 PRECEDING AND 1 PRECEDING)
),
stats AS (
    SELECT c.*,
           (c.flow_sum / NULLIF(c.flow_n, 0))::double precision         AS flow_base,
           (c.pressure_sum / NULLIF(c.pressure_n, 0))::double precision AS pressure_base,
           sqrt(GREATEST(0, (c.flow_sumsq - c.flow_sum ^ 2 / NULLIF(c.flow_n, 0))
                            / NULLIF(c.flow_n - 1, 0)))::double precision     AS flow_sd,
           sqrt(GREATEST(0, (c.pressure_sumsq - c.pressure_sum ^ 2 / NULLIF(c.pressure_n, 0))
                            / NULLIF(c.pressure_n - 1, 0)))::double precision AS pressure_sd
      FROM context c
),
joined AS (
    SELECT c.*,
           dma.dma_sk, dma.area_sk, dma.service_min_pressure_bar, dma.service_max_pressure_bar,
           LEAST(GREATEST(COALESCE(EXTRACT(EPOCH FROM (c.event_ts - c.prev_ts)), 2.0), 0.5), 120.0) AS dt_seconds
      FROM stats c
      JOIN new_rows n   ON n.msg_id = c.msg_id AND n.event_ts = c.event_ts
      JOIN dw.dim_dma dma ON dma.dma_code = c.dma_code
),
final AS (
    SELECT j.*,
           COALESCE(j.inlet_flow_m3h, 0) * j.dt_seconds / 3600.0 AS volume_m3,
           j.zone_pressure_bar - j.service_min_pressure_bar      AS pressure_margin_bar,
           array_remove(ARRAY[
               CASE WHEN j.zone_pressure_bar < j.service_min_pressure_bar
                    THEN 'PRESSURE_BELOW_SERVICE' END,
               CASE WHEN j.zone_pressure_bar > j.service_max_pressure_bar
                    THEN 'PRESSURE_ABOVE_LIMIT' END,
               CASE WHEN j.flow_sd > 0.5 AND j.inlet_flow_m3h > j.flow_base + 3 * j.flow_sd
                    THEN 'FLOW_SURGE_3SIGMA' END,
               CASE WHEN j.pressure_sd > 0.02
                     AND j.zone_pressure_bar < j.pressure_base - 3 * j.pressure_sd
                    THEN 'PRESSURE_DROP_3SIGMA' END,
               CASE WHEN j.dq_score < 0.6 THEN 'LOW_DATA_QUALITY' END
           ], NULL) AS anomaly_reasons
      FROM joined j
)
INSERT INTO dw.fact_dma_flow (
    event_ts, dma_sk, area_sk, date_sk, shift_sk, inlet_flow_m3h, inlet_total_m3,
    dt_seconds, volume_m3, zone_pressure_bar, min_pressure_bar, is_pressure_ok,
    pressure_margin_bar, is_anomaly, anomaly_reasons, dq_score, msg_id)
SELECT
    f.event_ts, f.dma_sk, f.area_sk,
    dw.date_sk_at(f.event_ts), dw.shift_sk_at(f.event_ts),
    f.inlet_flow_m3h, f.inlet_total_m3, f.dt_seconds, f.volume_m3,
    f.zone_pressure_bar, f.min_pressure_bar,
    COALESCE(f.zone_pressure_bar >= f.service_min_pressure_bar, TRUE),
    f.pressure_margin_bar,
    cardinality(f.anomaly_reasons) > 0,
    f.anomaly_reasons,
    f.dq_score,
    f.msg_id::uuid
FROM final f
ON CONFLICT (dma_sk, event_ts, msg_id) DO UPDATE SET
    inlet_flow_m3h      = EXCLUDED.inlet_flow_m3h,
    dt_seconds          = EXCLUDED.dt_seconds,
    volume_m3           = EXCLUDED.volume_m3,
    zone_pressure_bar   = EXCLUDED.zone_pressure_bar,
    is_pressure_ok      = EXCLUDED.is_pressure_ok,
    pressure_margin_bar = EXCLUDED.pressure_margin_bar,
    is_anomaly          = EXCLUDED.is_anomaly,
    anomaly_reasons     = EXCLUDED.anomaly_reasons,
    dq_score            = EXCLUDED.dq_score
"""


def load_fact_dma_flow() -> None:
    job = "load_fact_dma_flow"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=5)
        ctx.watermark_from = watermark
        hi, read = _batch_window(job, "stg.dma_flow", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_DMA_FLOW_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        _finish(ctx, job, hi, read, written)


# ---------------------------------------------------------------------------
# fact_water_quality — เทียบเกณฑ์ตอนโหลดเข้า warehouse
# ---------------------------------------------------------------------------
# เกณฑ์อ่านจาก dw.ref_quality_limit ไม่ได้ hardcode ไว้ใน SQL
# แก้เกณฑ์ในตารางเดียว แล้วทั้ง fact และ dashboard เปลี่ยนตามพร้อมกัน
FACT_QUALITY_SQL = """
WITH lim AS (
    SELECT
        max(CASE WHEN param_code = 'chlorine'     THEN min_value END) AS cl_min,
        max(CASE WHEN param_code = 'chlorine'     THEN max_value END) AS cl_max,
        max(CASE WHEN param_code = 'turbidity'    THEN max_value END) AS turb_max,
        max(CASE WHEN param_code = 'ph'           THEN min_value END) AS ph_min,
        max(CASE WHEN param_code = 'ph'           THEN max_value END) AS ph_max,
        max(CASE WHEN param_code = 'conductivity' THEN max_value END) AS cond_max
      FROM dw.ref_quality_limit
),
new_rows AS (
    SELECT s.*
      FROM stg.water_quality s
     WHERE s.loaded_at > %(watermark)s AND s.loaded_at <= %(hi)s AND s.is_valid
),
checked AS (
    SELECT n.*,
           sp.point_sk, sp.dma_sk, sp.area_sk,
           CASE WHEN n.chlorine_mg_l IS NULL THEN NULL
                ELSE n.chlorine_mg_l >= lim.cl_min AND n.chlorine_mg_l <= lim.cl_max END AS chlorine_ok,
           CASE WHEN n.turbidity_ntu IS NULL THEN NULL
                ELSE n.turbidity_ntu <= lim.turb_max END AS turbidity_ok,
           CASE WHEN n.ph IS NULL THEN NULL
                ELSE n.ph >= lim.ph_min AND n.ph <= lim.ph_max END AS ph_ok,
           CASE WHEN n.conductivity_us_cm IS NULL THEN NULL
                ELSE n.conductivity_us_cm <= lim.cond_max END AS conductivity_ok,
           array_remove(ARRAY[
               CASE WHEN n.chlorine_mg_l < lim.cl_min      THEN 'LOW_CHLORINE'      END,
               CASE WHEN n.chlorine_mg_l > lim.cl_max      THEN 'HIGH_CHLORINE'     END,
               CASE WHEN n.turbidity_ntu > lim.turb_max    THEN 'HIGH_TURBIDITY'    END,
               CASE WHEN n.ph < lim.ph_min OR n.ph > lim.ph_max THEN 'PH_OUT_OF_RANGE' END,
               CASE WHEN n.conductivity_us_cm > lim.cond_max THEN 'HIGH_CONDUCTIVITY' END
           ], NULL) AS violation_codes
      FROM new_rows n
      CROSS JOIN lim
      JOIN dw.dim_sample_point sp ON sp.point_code = n.point_code
)
INSERT INTO dw.fact_water_quality (
    event_ts, point_sk, dma_sk, area_sk, date_sk, chlorine_mg_l, turbidity_ntu, ph,
    conductivity_us_cm, water_temp_c, chlorine_ok, turbidity_ok, ph_ok, conductivity_ok,
    all_params_ok, violation_codes, dq_score, msg_id)
SELECT
    c.event_ts, c.point_sk, c.dma_sk, c.area_sk, dw.date_sk_at(c.event_ts),
    c.chlorine_mg_l, c.turbidity_ntu, c.ph, c.conductivity_us_cm, c.water_temp_c,
    c.chlorine_ok, c.turbidity_ok, c.ph_ok, c.conductivity_ok,
    -- ค่าที่เซ็นเซอร์ไม่ส่งมาให้ถือว่า "ไม่รู้" ไม่ใช่ "ไม่ผ่าน" จึงไม่ถ่วงผลรวม
    COALESCE(c.chlorine_ok, TRUE) AND COALESCE(c.turbidity_ok, TRUE)
        AND COALESCE(c.ph_ok, TRUE) AND COALESCE(c.conductivity_ok, TRUE),
    c.violation_codes,
    c.dq_score,
    c.msg_id::uuid
FROM checked c
ON CONFLICT (point_sk, event_ts, msg_id) DO UPDATE SET
    chlorine_mg_l   = EXCLUDED.chlorine_mg_l,
    turbidity_ntu   = EXCLUDED.turbidity_ntu,
    ph              = EXCLUDED.ph,
    chlorine_ok     = EXCLUDED.chlorine_ok,
    turbidity_ok    = EXCLUDED.turbidity_ok,
    ph_ok           = EXCLUDED.ph_ok,
    conductivity_ok = EXCLUDED.conductivity_ok,
    all_params_ok   = EXCLUDED.all_params_ok,
    violation_codes = EXCLUDED.violation_codes
"""


def load_fact_water_quality() -> None:
    job = "load_fact_water_quality"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=30)
        ctx.watermark_from = watermark
        hi, read = _batch_window(job, "stg.water_quality", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_QUALITY_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        _finish(ctx, job, hi, read, written)


# ---------------------------------------------------------------------------
# fact_reservoir — ความมั่นคงของการจ่ายน้ำ
# ---------------------------------------------------------------------------
FACT_RESERVOIR_SQL = """
WITH new_rows AS (
    SELECT s.* FROM stg.reservoir s
     WHERE s.loaded_at > %(watermark)s AND s.loaded_at <= %(hi)s AND s.is_valid
)
INSERT INTO dw.fact_reservoir (
    event_ts, station_sk, dma_sk, area_sk, date_sk, level_m, volume_m3, pct_full,
    inflow_m3h, outflow_m3h, net_m3h, hours_of_storage, is_low, msg_id)
SELECT
    n.event_ts, st.station_sk, st.dma_sk, st.area_sk, dw.date_sk_at(n.event_ts),
    n.level_m, n.volume_m3, n.pct_full, n.inflow_m3h, n.outflow_m3h,
    COALESCE(n.inflow_m3h, 0) - COALESCE(n.outflow_m3h, 0),
    -- ชั่วโมงที่จ่ายน้ำได้ถ้าน้ำต้นทางหยุดมา เป็นตัวเลขที่ศูนย์ควบคุมใช้ตัดสินใจ
    CASE WHEN COALESCE(n.outflow_m3h, 0) > 1 THEN n.volume_m3 / n.outflow_m3h END,
    COALESCE(n.pct_full, 100) < 20,
    n.msg_id::uuid
FROM new_rows n
JOIN dw.dim_station st ON st.reservoir_code = n.reservoir_code
ON CONFLICT (station_sk, event_ts, msg_id) DO UPDATE SET
    level_m          = EXCLUDED.level_m,
    volume_m3        = EXCLUDED.volume_m3,
    pct_full         = EXCLUDED.pct_full,
    inflow_m3h       = EXCLUDED.inflow_m3h,
    outflow_m3h      = EXCLUDED.outflow_m3h,
    net_m3h          = EXCLUDED.net_m3h,
    hours_of_storage = EXCLUDED.hours_of_storage,
    is_low           = EXCLUDED.is_low
"""


def load_fact_reservoir() -> None:
    job = "load_fact_reservoir"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=10)
        ctx.watermark_from = watermark
        hi, read = _batch_window(job, "stg.reservoir", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_RESERVOIR_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        _finish(ctx, job, hi, read, written)


# ---------------------------------------------------------------------------
# fact_meter_reading_hourly — ข้อมูลฝั่งผู้ใช้น้ำ
# ---------------------------------------------------------------------------
# flag ที่มาตรรายงานมาเองถูกเก็บไว้ แต่ ETL ตรวจซ้ำด้วยเกณฑ์ของตัวเองด้วย
# เพราะมาตรต่างรุ่นตีความ "ไหลต่อเนื่อง" ไม่เหมือนกัน warehouse ต้องมีนิยามเดียว
FACT_METER_SQL = """
WITH new_rows AS (
    SELECT s.* FROM stg.ami_reading s
     WHERE s.loaded_at > %(watermark)s AND s.loaded_at <= %(hi)s AND s.is_valid
),
-- รอบอ่านมาตรอาจสั้นกว่าหนึ่งชั่วโมง จึงต้องยุบหลายค่าอ่านให้เป็นหนึ่งแถวต่อชั่วโมงก่อน
-- ถ้าไม่ยุบ ON CONFLICT จะชนกันเองเพราะ primary key คือ (meter_sk, hour_ts)
flags AS (
    SELECT n.meter_code,
           time_bucket(INTERVAL '1 hour', n.event_ts) AS hour_ts,
           array_agg(DISTINCT fl) AS meter_flags
      FROM new_rows n, unnest(n.meter_flags) AS fl
     GROUP BY 1, 2
),
hourly AS (
    SELECT m.meter_sk, m.dma_sk, m.area_sk,
           n.meter_code,
           time_bucket(INTERVAL '1 hour', n.event_ts)              AS hour_ts,
           -- ตัวเลขหน้ามาตรเป็นค่าสะสม จึงเอาค่าอ่านล่าสุดของชั่วโมงนั้น
           (array_agg(n.index_m3 ORDER BY n.event_ts DESC))[1]      AS index_m3,
           sum(n.consumption_m3)                                    AS consumption_m3,
           -- flow_lph จากอุปกรณ์เป็นอัตราต่อชั่วโมงอยู่แล้ว เฉลี่ยได้ตรง ๆ
           avg(n.flow_lph)                                          AS flow_lph,
           min(n.battery_pct)                                       AS battery_pct,
           bool_or('CONTINUOUS_FLOW' = ANY(n.meter_flags))          AS continuous_flow,
           bool_or('REVERSE_FLOW' = ANY(n.meter_flags))             AS reverse_flow
      FROM new_rows n
      JOIN dw.dim_customer_meter m ON m.meter_code = n.meter_code
     GROUP BY m.meter_sk, m.dma_sk, m.area_sk, n.meter_code, 5
),
scored AS (
    SELECT h.*,
           avg(h.consumption_m3) OVER (
               PARTITION BY h.meter_sk ORDER BY h.hour_ts
               ROWS BETWEEN 24 PRECEDING AND 1 PRECEDING) AS avg_prev
      FROM hourly h
)
INSERT INTO dw.fact_meter_reading_hourly (
    hour_ts, meter_sk, dma_sk, area_sk, date_sk, index_m3, consumption_m3, flow_lph,
    battery_pct, is_continuous_flow, is_zero_consumption, is_reverse_flow, is_spike, meter_flags)
SELECT
    s.hour_ts, s.meter_sk, s.dma_sk, s.area_sk, dw.date_sk_at(s.hour_ts),
    s.index_m3, s.consumption_m3, s.flow_lph, s.battery_pct,
    s.continuous_flow,
    COALESCE(s.consumption_m3, 0) <= 0.0001 AND NOT s.reverse_flow,
    COALESCE(s.consumption_m3, 0) < 0 OR s.reverse_flow,
    -- ใช้น้ำพุ่งเกิน 4 เท่าของค่าเฉลี่ย 24 ชั่วโมงก่อนหน้า ถือว่าผิดปกติ
    s.avg_prev IS NOT NULL AND s.avg_prev > 0.001 AND s.consumption_m3 > s.avg_prev * 4,
    COALESCE(f.meter_flags, ARRAY[]::text[])
FROM scored s
LEFT JOIN flags f ON f.meter_code = s.meter_code AND f.hour_ts = s.hour_ts
ON CONFLICT (meter_sk, hour_ts) DO UPDATE SET
    index_m3            = EXCLUDED.index_m3,
    consumption_m3      = EXCLUDED.consumption_m3,
    flow_lph            = EXCLUDED.flow_lph,
    battery_pct         = EXCLUDED.battery_pct,
    is_continuous_flow  = EXCLUDED.is_continuous_flow,
    is_zero_consumption = EXCLUDED.is_zero_consumption,
    is_reverse_flow     = EXCLUDED.is_reverse_flow,
    is_spike            = EXCLUDED.is_spike,
    meter_flags         = EXCLUDED.meter_flags
"""


def load_fact_meter_readings() -> None:
    job = "load_fact_meter_readings"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=60)
        ctx.watermark_from = watermark
        hi, read = _batch_window(job, "stg.ami_reading", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_METER_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        _finish(ctx, job, hi, read, written)


# ---------------------------------------------------------------------------
# fact_alarm_episode — หนึ่งแถวต่อหนึ่งช่วงที่ alarm เปิดจนถึงเคลียร์
# ---------------------------------------------------------------------------
# ครอบทุกชนิดสินทรัพย์ ใช้ dw.v_asset_lookup map รหัสสินทรัพย์กลับไปหา DMA และเขตจ่ายน้ำ
OPEN_EPISODES_SQL = """
INSERT INTO dw.fact_alarm_episode (
    asset_kind, asset_code, device_sk, station_sk, dma_sk, area_sk, alarm_sk,
    date_sk, shift_sk, started_at, is_open, is_downtime, affects_service, connections_affected)
SELECT DISTINCT ON (e.device_code, al.alarm_sk)
       lk.asset_kind, e.device_code, lk.device_sk, lk.station_sk, lk.dma_sk, lk.area_sk,
       al.alarm_sk, dw.date_sk_at(e.event_ts), dw.shift_sk_at(e.event_ts),
       e.event_ts, TRUE, al.is_downtime, al.affects_service,
       CASE WHEN al.affects_service THEN COALESCE(dma.connection_count, 0) ELSE 0 END
  FROM stg.device_event e
  JOIN dw.v_asset_lookup lk ON lk.asset_code = e.device_code
  JOIN dw.dim_alarm al      ON al.alarm_code = e.alarm_code
  LEFT JOIN dw.dim_dma dma  ON dma.dma_sk = lk.dma_sk
 WHERE e.event_type = 'ALARM_RAISED'
   AND e.loaded_at > %(watermark)s
   AND NOT EXISTS (
         SELECT 1 FROM dw.fact_alarm_episode x
          WHERE x.asset_code = e.device_code AND x.alarm_sk = al.alarm_sk AND x.is_open)
 ORDER BY e.device_code, al.alarm_sk, e.event_ts DESC
ON CONFLICT DO NOTHING
"""

CLOSE_EPISODES_SQL = """
WITH clears AS (
    SELECT DISTINCT ON (e.device_code, al.alarm_sk)
           e.device_code, al.alarm_sk, e.event_ts
      FROM stg.device_event e
      JOIN dw.dim_alarm al ON al.alarm_code = e.alarm_code
     WHERE e.event_type = 'ALARM_CLEARED'
       AND e.loaded_at > %(watermark)s
     ORDER BY e.device_code, al.alarm_sk, e.event_ts DESC
)
UPDATE dw.fact_alarm_episode ep
   SET ended_at = c.event_ts,
       duration_seconds = EXTRACT(EPOCH FROM (c.event_ts - ep.started_at)),
       is_open = FALSE,
       updated_at = now()
  FROM clears c
 WHERE ep.asset_code = c.device_code
   AND ep.alarm_sk   = c.alarm_sk
   AND ep.is_open
   AND c.event_ts >= ep.started_at
"""

# ช่วง alarm ที่ไม่เคยได้รับ event เคลียร์ จะค้างเปิดตลอดไปและทำให้ตัวเลขความพร้อมใช้
# และเวลาที่ผู้ใช้น้ำเดือดร้อนเพี้ยนทั้งหมด จึงต้องปิดให้เมื่อสินทรัพย์กลับมารายงานค่าปกติ
EXPIRE_EPISODES_SQL = """
UPDATE dw.fact_alarm_episode ep
   SET ended_at = COALESCE(last_seen.ts, now()),
       duration_seconds = EXTRACT(EPOCH FROM (COALESCE(last_seen.ts, now()) - ep.started_at)),
       is_open = FALSE,
       updated_at = now()
  FROM (
    SELECT f.device_sk, max(f.event_ts) AS ts
      FROM dw.fact_pump_telemetry f
     WHERE f.event_ts > now() - INTERVAL '30 minutes'
     GROUP BY f.device_sk
  ) last_seen
 WHERE ep.device_sk = last_seen.device_sk
   AND ep.asset_kind = 'PUMP'
   AND ep.is_open
   AND ep.started_at < now() - INTERVAL '15 minutes'
   AND NOT EXISTS (
         SELECT 1 FROM dw.fact_pump_telemetry f2
          WHERE f2.device_sk = ep.device_sk
            AND f2.alarm_sk  = ep.alarm_sk
            AND f2.event_ts  > now() - INTERVAL '5 minutes')
"""

# เติมค่าสูงสุดแบบเพิ่มทีละช่วง ไม่คิดใหม่ทั้ง episode ทุกรอบ
# ต้นทุนเดิมโตตามอายุ episode ที่เปิดอยู่ เหตุผลเต็มอยู่ใน
# etl/sql/018_alarm_episode_enrich.sql
#
# GREATEST ใน PostgreSQL ข้ามค่า NULL ให้ จึงใช้กับแถวที่ยังไม่มี peak ได้ตรง ๆ
# ทางออกสุดท้ายของ episode ที่ปิดด้วยวิธีอื่นไม่ได้
#
# EXPIRE ทั้งสองตัวข้างบนต้องเห็นข้อมูลใหม่ของอุปกรณ์ก่อนจึงปิดให้
# อุปกรณ์ที่เงียบหายไปตอนที่ยังเตือนอยู่ จึงไม่เข้าเงื่อนไขทั้งสองตัว
# และ episode จะเปิดค้างถาวร พร้อม downtime_minutes ที่โตขึ้นเองทุกวินาที
#
# ปิดด้วยเวลาที่เห็นข้อมูลล่าสุดจริงของอุปกรณ์นั้น ไม่ใช่ now()
# เพราะช่วงที่อุปกรณ์เงียบ ไม่มีหลักฐานว่า alarm ยังอยู่หรือหายไปแล้ว
# การใช้ now() จะนับเวลาเงียบเป็นเวลาที่ผู้ใช้น้ำเดือดร้อนไปด้วย
EXPIRE_STALE_EPISODES_SQL = """
UPDATE dw.fact_alarm_episode ep
   SET ended_at = s.ts,
       duration_seconds = EXTRACT(EPOCH FROM (s.ts - ep.started_at)),
       is_open = FALSE,
       updated_at = now()
  FROM (
    SELECT e.episode_id,
           COALESCE(
             CASE e.asset_kind
               WHEN 'PUMP' THEN
                 (SELECT max(f.event_ts) FROM dw.fact_pump_telemetry f
                   WHERE f.device_sk = e.device_sk
                     AND f.event_ts >= e.started_at AND f.event_ts < now())
               WHEN 'DMA' THEN
                 (SELECT max(f.event_ts) FROM dw.fact_dma_flow f
                   WHERE f.dma_sk = e.dma_sk
                     AND f.event_ts >= e.started_at AND f.event_ts < now())
               WHEN 'SAMPLE_POINT' THEN
                 (SELECT max(f.event_ts) FROM dw.fact_water_quality f
                    JOIN dw.dim_sample_point sp ON sp.point_sk = f.point_sk
                   WHERE sp.point_code = e.asset_code
                     AND f.event_ts >= e.started_at AND f.event_ts < now())
               ELSE NULL
             END,
             e.started_at) AS ts
      FROM dw.fact_alarm_episode e
     WHERE e.is_open
       AND e.started_at < now() - make_interval(hours => %(max_open_hours)s)
  ) s
 WHERE ep.episode_id = s.episode_id
"""

ENRICH_EPISODES_SQL = """
UPDATE dw.fact_alarm_episode ep
   SET peak_temp_c      = GREATEST(ep.peak_temp_c, s.peak_temp),
       peak_vib_mms     = GREATEST(ep.peak_vib_mms, s.peak_vib),
       peak_current_amp = GREATEST(ep.peak_current_amp, s.peak_current),
       sample_count     = ep.sample_count + s.n,
       enriched_through = s.hi,
       updated_at       = now()
  FROM (
    SELECT ep2.episode_id,
           max(f.motor_temp_c)  AS peak_temp,
           max(f.vibration_mms) AS peak_vib,
           max(f.current_amp)   AS peak_current,
           count(*)             AS n,
           max(f.event_ts)      AS hi
      FROM dw.fact_alarm_episode ep2
      JOIN dw.fact_pump_telemetry f
        ON f.device_sk = ep2.device_sk
       -- สแกนแค่ช่วงที่ยังไม่เคยคิด ไม่ใช่ตั้งแต่ started_at
       AND f.event_ts >= GREATEST(ep2.started_at,
                                  ep2.enriched_through + INTERVAL '1 microsecond')
       AND f.event_ts <= COALESCE(ep2.ended_at, now())
     WHERE ep2.asset_kind = 'PUMP'
       AND (ep2.updated_at > now() - INTERVAL '10 minutes' OR ep2.is_open)
     GROUP BY ep2.episode_id
  ) s
 WHERE ep.episode_id = s.episode_id
"""

# episode ของสินทรัพย์ที่ไม่ใช่เครื่องสูบ ไม่เคยถูกปิดเลยก่อนหน้านี้
#
# EXPIRE_EPISODES_SQL ครอบเฉพาะ asset_kind = 'PUMP' ผลคือ episode ของ DMA
# และจุดเก็บตัวอย่างน้ำค้างเปิดถาวร วัดเมื่อ 2026-11-28 พบ DMA ค้าง 13 ตัว
# อายุสูงสุด 1,286 นาที และ SAMPLE_POINT 19 ตัว อายุสูงสุด 1,170 นาที
#
# ผลเสียไม่ใช่แค่ตัวเลขค้าง: downtime_minutes ของ episode ที่เปิดอยู่คิดจาก
# now() - started_at จึงโตขึ้นเองทุกวินาทีและทำให้ availability ของ DMA เพี้ยน
#
# ใช้ stg.device_event เป็นตัวตัดสินว่า "ยังเตือนอยู่ไหม" แทนที่จะอ่าน alarm_sk
# จากตาราง fact เพราะ fact_dma_flow กับ fact_water_quality ไม่มีคอลัมน์นั้น
EXPIRE_OTHER_EPISODES_SQL = """
WITH last_seen AS (
    SELECT 'DMA'::text AS asset_kind, dma.dma_code AS asset_code, max(f.event_ts) AS ts
      FROM dw.fact_dma_flow f
      JOIN dw.dim_dma dma ON dma.dma_sk = f.dma_sk
     WHERE f.event_ts > now() - INTERVAL '30 minutes'
     GROUP BY 1, 2
    UNION ALL
    SELECT 'SAMPLE_POINT'::text, sp.point_code, max(f.event_ts)
      FROM dw.fact_water_quality f
      JOIN dw.dim_sample_point sp ON sp.point_sk = f.point_sk
     WHERE f.event_ts > now() - INTERVAL '30 minutes'
     GROUP BY 1, 2
)
UPDATE dw.fact_alarm_episode ep
   SET ended_at = ls.ts,
       duration_seconds = EXTRACT(EPOCH FROM (ls.ts - ep.started_at)),
       is_open = FALSE,
       updated_at = now()
  FROM last_seen ls
 WHERE ep.asset_code = ls.asset_code
   AND ep.asset_kind = ls.asset_kind
   AND ep.is_open
   AND ep.started_at < now() - INTERVAL '15 minutes'
   AND ls.ts >= ep.started_at
   AND NOT EXISTS (
         SELECT 1
           FROM stg.device_event e
           JOIN dw.dim_alarm al ON al.alarm_code = e.alarm_code
          WHERE e.device_code = ep.asset_code
            AND al.alarm_sk   = ep.alarm_sk
            AND e.event_type  = 'ALARM_RAISED'
            AND e.event_ts    > now() - INTERVAL '5 minutes')
"""


def load_alarm_episodes() -> None:
    job = "load_alarm_episodes"
    with runlog.job_run(job) as ctx:
        watermark = runlog.read_window(job, grace_seconds=60)
        ctx.watermark_from = watermark
        params = {"watermark": watermark}

        with db.transaction() as conn:
            opened = conn.execute(OPEN_EPISODES_SQL, params).rowcount or 0
            closed = conn.execute(CLOSE_EPISODES_SQL, params).rowcount or 0
            expired = conn.execute(EXPIRE_EPISODES_SQL).rowcount or 0
            expired += conn.execute(EXPIRE_OTHER_EPISODES_SQL).rowcount or 0
            stale = conn.execute(
                EXPIRE_STALE_EPISODES_SQL,
                {"max_open_hours": settings.alarm_episode_max_open_hours},
            ).rowcount or 0
            expired += stale
            conn.execute(ENRICH_EPISODES_SQL)
            row = conn.execute(
                "SELECT max(loaded_at) AS hi, count(*) AS n FROM stg.device_event WHERE loaded_at > %s",
                (watermark,),
            ).fetchone()

        ctx.rows_read = row["n"] if row else 0
        ctx.rows_written = opened + closed
        ctx.add_metric("opened", opened)
        ctx.add_metric("closed", closed)
        ctx.add_metric("expired", expired)
        ctx.add_metric("expired_stale", stale)
        if row and row["hi"]:
            ctx.watermark_to = row["hi"]
            runlog.set_watermark(job, row["hi"])


# ---------------------------------------------------------------------------
# fact รายชั่วโมง: พลังงาน และ water balance ของ DMA
# ---------------------------------------------------------------------------
ENERGY_HOURLY_SQL = """
INSERT INTO dw.fact_energy_hourly (
    hour_ts, device_sk, station_sk, dma_sk, area_sk, date_sk, shift_sk,
    energy_kwh, energy_cost_thb, volume_m3, specific_energy_kwh_m3,
    running_seconds, avg_power_kw, avg_efficiency_pct)
-- อ่านจาก continuous aggregate ราย 5 นาที ไม่ใช่ fact ดิบ
-- fact ดิบของหน้าต่าง 5 ชั่วโมงคือ ~1,970,000 แถว (4,817 ms)
-- cagg เดียวกันคือ ~12,000 แถว เหตุผลเต็มอยู่ใน etl/sql/016_pump_energy_cagg.sql
--
-- avg คิดจากผลรวมหารจำนวน ไม่ใช่เฉลี่ยของเฉลี่ย จึงได้ค่าเท่ากับ avg() บนข้อมูลดิบ
-- แม้บาง bucket มีจำนวนตัวอย่างไม่เท่ากันหรือมีค่า NULL
SELECT
    time_bucket(INTERVAL '1 hour', c.bucket) AS hour_ts,
    c.device_sk, max(c.station_sk), max(c.dma_sk), max(c.area_sk),
    dw.date_sk_at(time_bucket(INTERVAL '1 hour', c.bucket)),
    dw.shift_sk_at(time_bucket(INTERVAL '1 hour', c.bucket)),
    sum(c.energy_kwh),
    sum(c.energy_kwh) * max(a.energy_tariff_thb_kwh),
    sum(c.volume_m3),
    CASE WHEN sum(c.volume_m3) > 0.01 THEN sum(c.energy_kwh) / sum(c.volume_m3) END,
    COALESCE(round(sum(c.running_seconds))::bigint, 0),
    sum(c.power_sum) / NULLIF(sum(c.power_n), 0),
    sum(c.eff_sum)   / NULLIF(sum(c.eff_n), 0)
  FROM dw.cagg_pump_5m c
  JOIN dw.dim_service_area a ON a.area_sk = c.area_sk
 WHERE c.bucket >= %(lo)s AND c.bucket < %(hi)s
 GROUP BY 1, 2
ON CONFLICT (device_sk, hour_ts) DO UPDATE SET
    energy_kwh             = EXCLUDED.energy_kwh,
    energy_cost_thb        = EXCLUDED.energy_cost_thb,
    volume_m3              = EXCLUDED.volume_m3,
    specific_energy_kwh_m3 = EXCLUDED.specific_energy_kwh_m3,
    running_seconds        = EXCLUDED.running_seconds,
    avg_power_kw           = EXCLUDED.avg_power_kw,
    avg_efficiency_pct     = EXCLUDED.avg_efficiency_pct
"""

# water balance รายชั่วโมงต่อ DMA
#   ด้านน้ำเข้า   : ปริมาตรจากมาตรวัดน้ำที่ทางเข้า DMA
#   ด้านน้ำจำหน่าย: ปริมาณที่ระบบ billing รายงาน
#   ส่วนต่าง      : น้ำสูญเสีย ซึ่งจะถูกแยกเป็น apparent/real ในชั้น mart
DMA_HOURLY_SQL = """
INSERT INTO dw.fact_dma_hourly (
    hour_ts, dma_sk, area_sk, date_sk, shift_sk, system_input_m3, billed_m3,
    unbilled_authorized_m3, ami_metered_m3, water_loss_m3, nrw_m3,
    avg_pressure_bar, min_pressure_bar, pressure_ok_samples, pressure_samples,
    energy_kwh, covered_seconds, min_flow_m3h, avg_flow_m3h)
-- อ่านจาก continuous aggregate ราย 5 นาที ไม่ใช่ fact ดิบ (665,194 แถว · 761 ms)
-- เหตุผลเต็มอยู่ใน etl/sql/017_dma_inlet_cagg.sql
WITH inlet AS (
    SELECT time_bucket(INTERVAL '1 hour', c.bucket) AS hour_ts,
           c.dma_sk, c.area_sk,
           sum(c.volume_m3)                            AS system_input_m3,
           sum(c.covered_seconds)                      AS covered_seconds,
           sum(c.pressure_sum) / NULLIF(sum(c.pressure_n), 0) AS avg_pressure_bar,
           min(c.min_pressure_bar)                     AS min_pressure_bar,
           sum(c.pressure_ok_samples)                  AS pressure_ok_samples,
           sum(c.pressure_samples)                     AS pressure_samples,
           min(c.min_flow_m3h)                         AS min_flow_m3h,
           sum(c.flow_sum) / NULLIF(sum(c.flow_n), 0)  AS avg_flow_m3h
      FROM dw.cagg_dma_inlet_5m c
     WHERE c.bucket >= %(lo)s AND c.bucket < %(hi)s
     GROUP BY 1, 2, 3
), billing AS (
    SELECT time_bucket(INTERVAL '1 hour', b.event_ts) AS hour_ts,
           dma.dma_sk,
           sum(b.billed_m3)              AS billed_m3,
           sum(b.unbilled_authorized_m3) AS unbilled_authorized_m3
      FROM stg.dma_billing b
      JOIN dw.dim_dma dma ON dma.dma_code = b.dma_code
     WHERE b.event_ts >= %(lo)s AND b.event_ts < %(hi)s
     GROUP BY 1, 2
), ami AS (
    SELECT m.hour_ts, m.dma_sk, sum(m.consumption_m3) AS ami_metered_m3
      FROM dw.fact_meter_reading_hourly m
     WHERE m.hour_ts >= %(lo)s AND m.hour_ts < %(hi)s
     GROUP BY 1, 2
), energy AS (
    SELECT e.hour_ts, e.dma_sk, sum(e.energy_kwh) AS energy_kwh
      FROM dw.fact_energy_hourly e
     WHERE e.hour_ts >= %(lo)s AND e.hour_ts < %(hi)s AND e.dma_sk IS NOT NULL
     GROUP BY 1, 2
)
SELECT
    i.hour_ts, i.dma_sk, i.area_sk, dw.date_sk_at(i.hour_ts), dw.shift_sk_at(i.hour_ts),
    i.system_input_m3,
    COALESCE(b.billed_m3, 0),
    COALESCE(b.unbilled_authorized_m3, 0),
    COALESCE(a.ami_metered_m3, 0),
    i.system_input_m3 - COALESCE(b.billed_m3, 0) - COALESCE(b.unbilled_authorized_m3, 0),
    i.system_input_m3 - COALESCE(b.billed_m3, 0),
    i.avg_pressure_bar, i.min_pressure_bar, i.pressure_ok_samples, i.pressure_samples,
    COALESCE(en.energy_kwh, 0),
    COALESCE(i.covered_seconds, 0),
    i.min_flow_m3h, i.avg_flow_m3h
  FROM inlet i
  LEFT JOIN billing b ON b.hour_ts = i.hour_ts AND b.dma_sk = i.dma_sk
  LEFT JOIN ami a     ON a.hour_ts = i.hour_ts AND a.dma_sk = i.dma_sk
  LEFT JOIN energy en ON en.hour_ts = i.hour_ts AND en.dma_sk = i.dma_sk
ON CONFLICT (dma_sk, hour_ts) DO UPDATE SET
    system_input_m3        = EXCLUDED.system_input_m3,
    billed_m3              = EXCLUDED.billed_m3,
    unbilled_authorized_m3 = EXCLUDED.unbilled_authorized_m3,
    ami_metered_m3         = EXCLUDED.ami_metered_m3,
    water_loss_m3          = EXCLUDED.water_loss_m3,
    nrw_m3                 = EXCLUDED.nrw_m3,
    avg_pressure_bar       = EXCLUDED.avg_pressure_bar,
    min_pressure_bar       = EXCLUDED.min_pressure_bar,
    pressure_ok_samples    = EXCLUDED.pressure_ok_samples,
    pressure_samples       = EXCLUDED.pressure_samples,
    energy_kwh             = EXCLUDED.energy_kwh,
    covered_seconds        = EXCLUDED.covered_seconds,
    min_flow_m3h           = EXCLUDED.min_flow_m3h,
    avg_flow_m3h           = EXCLUDED.avg_flow_m3h
"""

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


def load_hourly_facts() -> None:
    """สร้าง fact สรุปรายชั่วโมงของไม่กี่ชั่วโมงล่าสุดใหม่

    เลือกสร้างทับทั้งช่วงแทนการเขียนต่อท้าย เพราะถ้าข้อมูลมาช้าแล้วตกลงในชั่วโมง
    ที่สรุปไปแล้ว ตัวเลขจะยังถูกต้อง สำคัญมากกับ water balance เพราะข้อมูล billing
    และข้อมูลมาตรวัดน้ำผู้ใช้มาช้ากว่าข้อมูลมาตรวัดน้ำเข้า DMA เสมอ
    """
    job = "load_hourly_facts"
    with runlog.job_run(job) as ctx:
        row = db.fetch_one(
            """
            SELECT date_trunc('hour', now() - INTERVAL '4 hours') AS lo,
                   date_trunc('hour', now()) + INTERVAL '1 hour'  AS hi
            """
        )
        params = {"lo": row["lo"], "hi": row["hi"]}
        ctx.watermark_from, ctx.watermark_to = row["lo"], row["hi"]

        with db.transaction() as conn:
            energy = conn.execute(ENERGY_HOURLY_SQL, params).rowcount or 0
            # ต้องรันหลัง energy เพราะ water balance ดึง energy_kwh ต่อ DMA จากตารางนั้น
            dma_rows = conn.execute(DMA_HOURLY_SQL, params).rowcount or 0

        ctx.add_metric("energy_rows", energy)
        ctx.add_metric("dma_hourly_rows", dma_rows)
        ctx.rows_written = energy + dma_rows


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


# หมายเหตุ: เคยมี job `refresh_caggs` ที่เรียก refresh_continuous_aggregate เองทุก 60 วินาที
# ถูกถอดออกเพราะสองเหตุผล
#   1. policy ของ TimescaleDB รีเฟรชให้อยู่แล้ว (ทุก 1 นาทีสำหรับ cagg ราย 1 นาที)
#      และเปิด real-time aggregation ไว้ ช่วงท้ายที่ยังไม่ materialise จึงถูกอ่านสด ๆ อยู่แล้ว
#   2. การเรียกเองพร้อมกับ policy ทำให้ชนกันจริง เกิด
#      LockNotAvailable: could not refresh continuous aggregate due to a concurrent refresh
#      ซึ่งทำให้ job ล้มเป็นระยะโดยไม่ได้ประโยชน์อะไรเพิ่ม
