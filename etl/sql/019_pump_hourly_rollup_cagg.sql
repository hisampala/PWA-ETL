-- 019: continuous aggregate รายชั่วโมง ซ้อนบน dw.cagg_pump_5m
--
-- ปัญหาที่แก้
--   mart รายวันและรายเดือนอ่านหน้าต่างที่ยาวกว่า fact รายชั่วโมงมาก
--     DEVICE_HEALTH_SQL   7 วัน    ทุก 300 วินาที
--     RELIABILITY_SQL     2 เดือน  ทุก 300 วินาที
--   ถ้าอ่านจาก cagg ราย 5 นาที หน้าต่าง 7 วันยังเท่ากับ 604,800 แถว
--   และหน้าต่าง 2 เดือนเท่ากับ 5.2 ล้านแถว ซึ่งไม่ได้ดีขึ้นจริง
--
--   ชั้นรายชั่วโมงลดลงอีก 12 เท่า: 7 วันเหลือ 50,400 แถว 2 เดือนเหลือ 432,000 แถว
--
-- ทำไมซ้อนบน cagg แทนที่จะอ่าน fact ดิบ
--   TimescaleDB รองรับ cagg ซ้อน cagg (hierarchical) การ materialise ชั้นนี้
--   จึงอ่านจากชั้น 5 นาทีที่ย่อแล้ว ไม่ใช่สแกน fact ดิบซ้ำอีกรอบ
--   และ real-time aggregation ของชั้นนี้ก็อ่านต่อจากชั้น 5 นาทีด้วย จึงถูก
--
-- ทำไมไม่ใช้ dw.cagg_pump_1h ที่มีอยู่
--   ตัวนั้นเก็บ avg() ไว้แล้ว และไม่มี sum(dt_seconds)
--   เหตุผลเต็มอยู่ใน etl/sql/016_pump_energy_cagg.sql
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_pump_1h_roll
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '1 hour', bucket) AS bucket,
    device_sk,
    station_sk,
    dma_sk,
    area_sk,
    sum(sample_count)    AS sample_count,
    sum(running_samples) AS running_samples,
    sum(anomaly_samples) AS anomaly_samples,
    sum(total_seconds)   AS total_seconds,
    sum(running_seconds) AS running_seconds,
    sum(energy_kwh)      AS energy_kwh,
    sum(volume_m3)       AS volume_m3,
    sum(power_sum)       AS power_sum,
    sum(power_n)         AS power_n,
    sum(eff_sum)         AS eff_sum,
    sum(eff_n)           AS eff_n,
    sum(health_sum)      AS health_sum,
    sum(health_n)        AS health_n,
    min(min_health)      AS min_health,
    sum(temp_sum)        AS temp_sum,
    sum(temp_n)          AS temp_n,
    max(max_temp)        AS max_temp,
    sum(vib_sum)         AS vib_sum,
    sum(vib_n)           AS vib_n,
    max(max_vib)         AS max_vib
FROM dw.cagg_pump_5m
GROUP BY 1, 2, 3, 4, 5
WITH NO DATA;

-- start_offset 8 วัน กว้างกว่าหน้าต่าง 7 วันของ DEVICE_HEALTH_SQL
-- ข้อมูลที่มาช้าภายในหน้าต่างนั้นจึงถูกคิดเข้า mart รายวันด้วย
SELECT add_continuous_aggregate_policy('dw.cagg_pump_1h_roll',
    start_offset => INTERVAL '8 days',
    end_offset   => INTERVAL '1 hour',
    schedule_interval => INTERVAL '10 minutes',
    if_not_exists => TRUE);

-- ปิด real-time aggregation ของชั้นนี้โดยตั้งใจ (ค่าปริยายของ TimescaleDB รุ่นใหม่)
--
-- เคยลองเปิดแล้ววัดได้ว่าแพงกว่าที่คิดไว้มาก เพราะ real-time ของชั้นนี้
-- อ่านต่อจาก dw.cagg_pump_5m ซึ่งเปิด real-time อยู่ จึงไล่ลงไปสแกน fact ดิบจริง
--
--     Index Scan on _hyper_22_78_chunk  rows=77,147  actual time=0.380..13608.793
--
-- 13.6 วินาทีต่อการรัน DEVICE_HEALTH_SQL หนึ่งครั้ง เพื่อข้อมูลไม่เกิน 10 นาทีท้าย
--
-- ผู้ใช้ของชั้นนี้คือ mart รายวันกับรายเดือน ซึ่งไม่ต้องการความสดระดับนาที
-- ผลที่ยอมรับ: ตัวเลขของชั่วโมงที่กำลังเดินอยู่จะเข้า mart ช้าได้ถึง ~70 นาที
-- (end_offset 1 ชั่วโมง + schedule_interval 10 นาที)
-- ค่าที่ต้องสดระดับวินาทีอ่านจาก mart.v_pump_live ซึ่งอ่าน fact ตรง ๆ ไม่ผ่านชั้นนี้
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.continuous_aggregates
         WHERE view_schema = 'dw' AND view_name = 'cagg_pump_1h_roll'
           AND NOT materialized_only
    ) THEN
        BEGIN
            ALTER MATERIALIZED VIEW dw.cagg_pump_1h_roll
                SET (timescaledb.materialized_only = true);
        EXCEPTION WHEN others THEN
            RAISE NOTICE 'ข้าม dw.cagg_pump_1h_roll ไว้ก่อน (%)', SQLERRM;
        END;
    END IF;
END $$;

-- การเติมข้อมูลย้อนหลังครั้งแรกทำที่ etl/etl/core/migrate.py (_bootstrap_caggs)
