"""fact_pump_telemetry: ค่าทางไฟฟ้า ไฮดรอลิก health index และการตรวจความผิดปกติของเครื่องสูบ
"""

from __future__ import annotations

from ....core import db, runlog
from ....core.config import settings

from ._common import batch_window, finish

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
        hi, read = batch_window(job, "stg.pump_telemetry", watermark)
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
        finish(ctx, job, hi, read, written)
