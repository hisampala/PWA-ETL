-- 016: continuous aggregate ราย 5 นาทีของ fact เครื่องสูบ
--
-- ปัญหาที่แก้
--   mart และ fact รายชั่วโมงหลายตัวอ่าน dw.fact_pump_telemetry ดิบซ้ำ ๆ
--   วัดเมื่อ 2026-11-28 บนข้อมูลจริง (3.6 ล้านแถว ตาราง 1,536 MB)
--
--     ENERGY_HOURLY_SQL  หน้าต่าง 5 ชั่วโมง ทุก 120 วินาที   4,817 ms
--     DEVICE_HEALTH_SQL  หน้าต่าง 7 วัน     ทุก 300 วินาที  70,378 ms
--     RELIABILITY_SQL    หน้าต่าง 2 เดือน   ทุก 300 วินาที
--
--   ทั้งสาม statement ต้องการแค่ผลรวมรายช่วงต่อเครื่อง ไม่ใช่แถวดิบ
--
-- ทำไมไม่ใช้ dw.cagg_pump_1m หรือ dw.cagg_pump_1h ที่มีอยู่
--   สองตัวนั้นเก็บ avg() ไว้แล้ว การเอาค่าเฉลี่ยมาเฉลี่ยอีกชั้นให้ผลเท่าเดิม
--   เฉพาะเมื่อทุก bucket มีจำนวนตัวอย่างเท่ากันและไม่มีค่า NULL
--   ซึ่งไม่จริงในระบบนี้ (เซ็นเซอร์ขาดบางค่าได้)
--   และทั้งสองตัวไม่มี sum(dt_seconds) ซึ่งเวลาเดินเครื่องกับความพร้อมใช้ต้องใช้
--   จะประมาณจาก running_samples * 2 วินาทีไม่ได้ เพราะคาบส่งจริงไม่คงที่
--   (เป็นบั๊กเดิมที่แก้ไปแล้วใน RELIABILITY_SQL และ DEVICE_HEALTH_SQL)
--
-- จึงเก็บเป็น "ผลรวมกับจำนวน" แยกกัน ไม่เก็บค่าเฉลี่ย
--   avg ของช่วงใหญ่ = sum(ผลรวมของ bucket) / sum(จำนวนของ bucket)
--   ซึ่งเท่ากับ avg() บนข้อมูลดิบทุกกรณี รวมกรณีที่มี NULL
--   ส่วน min กับ max รวมย้อนหลังได้ตรง ๆ
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_pump_5m
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '5 minutes', event_ts) AS bucket,
    device_sk,
    station_sk,
    dma_sk,
    area_sk,
    count(*)                                     AS sample_count,
    count(*) FILTER (WHERE is_running)           AS running_samples,
    count(*) FILTER (WHERE is_anomaly)           AS anomaly_samples,
    sum(dt_seconds)                              AS total_seconds,
    sum(dt_seconds) FILTER (WHERE is_running)    AS running_seconds,
    sum(energy_kwh)                              AS energy_kwh,
    sum(volume_m3)                               AS volume_m3,
    sum(power_kw)                                AS power_sum,
    count(power_kw)                              AS power_n,
    sum(efficiency_pct)                          AS eff_sum,
    count(efficiency_pct)                        AS eff_n,
    sum(health_index)                            AS health_sum,
    count(health_index)                          AS health_n,
    min(health_index)                            AS min_health,
    sum(motor_temp_c)                            AS temp_sum,
    count(motor_temp_c)                          AS temp_n,
    max(motor_temp_c)                            AS max_temp,
    sum(vibration_mms)                           AS vib_sum,
    count(vibration_mms)                         AS vib_n,
    max(vibration_mms)                           AS max_vib
FROM dw.fact_pump_telemetry
GROUP BY bucket, device_sk, station_sk, dma_sk, area_sk
WITH NO DATA;

-- start_offset 6 ชั่วโมง กว้างกว่าหน้าต่าง 5 ชั่วโมงของ load_hourly_facts
-- เพื่อให้ข้อมูลที่มาช้าในชั่วโมงที่ job ยังสร้างทับอยู่ ถูกคิดเข้าไปด้วย
SELECT add_continuous_aggregate_policy('dw.cagg_pump_5m',
    start_offset => INTERVAL '6 hours',
    end_offset   => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '5 minutes',
    if_not_exists => TRUE);

-- เปิด real-time aggregation: ช่วงท้ายที่ยังไม่ materialise (ไม่เกิน ~10 นาที)
-- จะถูกอ่านจากข้อมูลดิบสด ๆ ให้ ทำให้ชั่วโมงที่กำลังเดินอยู่ไม่ตกหล่น
-- ต้นทุนของการเปิดคือสแกนดิบไม่เกิน ~10 นาที (~60,000 แถว) ต่อครั้ง
-- ต่างจาก cagg รายชั่วโมงที่เปิด real-time แล้วต้องสแกนดิบถึง 1 ชั่วโมง
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.continuous_aggregates
         WHERE view_schema = 'dw' AND view_name = 'cagg_pump_5m'
           AND materialized_only
    ) THEN
        BEGIN
            ALTER MATERIALIZED VIEW dw.cagg_pump_5m
                SET (timescaledb.materialized_only = false);
        EXCEPTION WHEN others THEN
            -- ชนกับ refresh policy ที่กำลังทำงานได้ รอบ start ถัดไปจะทำสำเร็จ
            RAISE NOTICE 'ข้าม dw.cagg_pump_5m ไว้ก่อน (%)', SQLERRM;
        END;
    END IF;
END $$;

-- cagg ตัวแรกของงานนี้ชื่อ cagg_pump_energy_5m และเก็บเฉพาะคอลัมน์ฝั่งพลังงาน
-- cagg_pump_5m ครอบคลุมทุกคอลัมน์ที่ตัวนั้นมี จึงไม่มีผู้ใช้เหลือแล้ว
DROP MATERIALIZED VIEW IF EXISTS dw.cagg_pump_energy_5m;

-- การเติมข้อมูลย้อนหลังครั้งแรกทำที่ etl/etl/core/migrate.py (_bootstrap_caggs)
-- ไม่ทำที่นี่ เพราะ refresh_continuous_aggregate() เป็น procedure
-- ที่รันใน DO block ไม่ได้ (ต้องไม่อยู่ใน transaction)
