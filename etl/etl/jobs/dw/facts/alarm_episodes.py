"""fact_alarm_episode: หนึ่งแถวต่อหนึ่งช่วงที่ alarm ติดค้าง (เปิด / ปิด / หมดอายุ)
"""

from __future__ import annotations

from ....core import db, runlog
from ....core.config import settings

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
