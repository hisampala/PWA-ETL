"""fact_water_quality: เทียบผลวัดคุณภาพน้ำกับเกณฑ์ใน dw.ref_quality_limit ตอนโหลด
"""

from __future__ import annotations

from ....core import db, runlog

from ._common import batch_window, finish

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
        hi, read = batch_window(job, "stg.water_quality", watermark)
        if hi is None:
            return
        with db.transaction() as conn:
            written = conn.execute(
                FACT_QUALITY_SQL,
                {"watermark": watermark, "hi": hi},
            ).rowcount or 0
        finish(ctx, job, hi, read, written)
