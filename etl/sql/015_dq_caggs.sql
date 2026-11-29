-- 015: continuous aggregate สำหรับ mart.dq_daily
--
-- เดิม DQ_DAILY_SQL สแกน raw + stg + dw ของทั้งวัน (ราว 1.6 ล้านแถวต่อตาราง)
-- ทุกครั้งที่สร้างใหม่ ใช้เวลา 22–29 วินาที
--
-- วัดแล้วพบว่าต้นทุนคือจำนวนแถวที่สแกน ไม่ใช่ตัวนับตัวใดตัวหนึ่ง
-- (ตัวนับ array 'NULL_MEASURE' = ANY(dq_flags) เพิ่มเวลาในระดับที่วัดไม่ออก
--  เมื่ออยู่ใน scan เดียวกัน: 6 aggregates 5,999/8,410 ms เทียบ 8 aggregates 8,091/5,539 ms)
--
-- ทางแก้คือสรุปไว้ล่วงหน้า แล้วให้ dq_daily รวมผลสรุปแทนการสแกนตารางดิบ

-- ขนาด bucket เป็น 5 นาที ไม่ใช่ 1 ชั่วโมง
--
-- real-time aggregation ต้องคำนวณ bucket ที่ยังไม่ปิดจากตารางดิบทุกครั้งที่ query
-- ถ้า bucket เป็นรายชั่วโมง นั่นคือสแกนได้ถึงหนึ่งชั่วโมง (ราว 5 แสนแถว)
-- ซึ่งวัดได้ 4.6–5.1 วินาที ขณะที่ bucket 5 นาทีเหลือราว 4.5 หมื่นแถว
--
-- เคยสร้างเป็นรายชั่วโมงไว้ก่อน จึงต้องลบของเดิมทิ้ง (ชื่อลงท้าย _1h)
DROP MATERIALIZED VIEW IF EXISTS stg.cagg_pump_dq_1h;
DROP MATERIALIZED VIEW IF EXISTS raw.cagg_pump_landed_1h;

-- ใช้ sum(CASE ...) ไม่ใช่ count(*) FILTER เพราะรูปแบบแรกเป็น aggregate
-- ที่แยกส่วนได้แน่นอน (partializable) ซึ่งเป็นเงื่อนไขของ continuous aggregate
--
-- ไม่เก็บ avg โดยตรง เก็บ sum กับ count แล้วหารตอน query
-- เพราะค่าเฉลี่ยของค่าเฉลี่ยรายช่วงไม่เท่ากับค่าเฉลี่ยของทั้งวัน
-- ถ้าจำนวนแถวแต่ละช่วงไม่เท่ากัน
CREATE MATERIALIZED VIEW IF NOT EXISTS stg.cagg_pump_dq_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT time_bucket(INTERVAL '5 minutes', event_ts) AS bucket,
       count(*)                                              AS rows_staged,
       sum(CASE WHEN NOT is_valid THEN 1 ELSE 0 END)         AS invalid_rows,
       sum(CASE WHEN is_late     THEN 1 ELSE 0 END)          AS late_rows,
       sum(CASE WHEN 'NULL_MEASURE' = ANY(dq_flags) THEN 1 ELSE 0 END) AS null_measure_rows,
       sum(CASE WHEN 'OUT_OF_RANGE' = ANY(dq_flags) THEN 1 ELSE 0 END) AS out_of_range_rows,
       sum(dq_score)                                         AS dq_score_sum,
       count(dq_score)                                       AS dq_score_n,
       sum(lag_seconds)                                      AS lag_sum,
       count(lag_seconds)                                    AS lag_n,
       max(lag_seconds)                                      AS lag_max
  FROM stg.pump_telemetry
 GROUP BY bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy('stg.cagg_pump_dq_5m',
    start_offset => INTERVAL '3 days',
    end_offset   => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '5 minutes',
    if_not_exists => TRUE);

-- ชั้น raw: จำนวนแถวที่รับเข้า นับตามเวลาที่รับ ไม่ใช่เวลาในข้อความ
CREATE MATERIALIZED VIEW IF NOT EXISTS raw.cagg_pump_landed_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT time_bucket(INTERVAL '5 minutes', ingest_ts) AS bucket,
       count(*) AS rows_landed
  FROM raw.pump_telemetry
 GROUP BY bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy('raw.cagg_pump_landed_5m',
    start_offset => INTERVAL '3 days',
    end_offset   => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '5 minutes',
    if_not_exists => TRUE);

-- ชั้น dw: จำนวนแถวที่ส่งต่อไป warehouse แล้ว
--
-- ไม่ใช้ dw.cagg_pump_1m ที่มีอยู่แล้ว ทั้งที่มีคอลัมน์ sample_count ให้
-- เพราะ cagg ตัวนั้นเก็บ partial ของ aggregate ราว 20 ตัวต่อแถว (avg, max, stddev ฯลฯ)
-- แถวจึงอ้วนมาก การสแกนเพื่อเอาคอลัมน์เดียวจึงอ่านข้อมูลทั้งแถว
-- วัดด้วย EXPLAIN ANALYZE: seq scan บน materialized hypertable ของ cagg_pump_1m
-- ใช้ 10.6 วินาทีจากทั้งคำสั่ง 11.8 วินาที สำหรับ 79,559 แถว
-- cagg แคบที่มีคอลัมน์เดียวใช้เวลาระดับสิบมิลลิวินาที
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_pump_rows_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT time_bucket(INTERVAL '5 minutes', event_ts) AS bucket,
       count(*) AS rows_warehoused
  FROM dw.fact_pump_telemetry
 GROUP BY bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_pump_rows_5m',
    start_offset => INTERVAL '3 days',
    end_offset   => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '5 minutes',
    if_not_exists => TRUE);

-- ---------------------------------------------------------------------------
-- เปิด real-time aggregation ให้ cagg รายนาทีที่ dashboard ใช้
-- ---------------------------------------------------------------------------
-- TimescaleDB รุ่นใหม่ตั้ง materialized_only = true เป็นค่าปริยาย
-- ตรวจเมื่อ 2026-11-27 พบว่า cagg ทั้ง 5 ตัวที่สร้างไว้ใน 007 เป็น true ทั้งหมด
-- ทั้งที่คอมเมนต์ในไฟล์นั้นเขียนว่าเปิด real-time ไว้
-- ผลคือกราฟบน dashboard ตามหลังของจริงตาม end_offset ของแต่ละตัว
-- ทำผ่าน DO block เพราะ ALTER MATERIALIZED VIEW บน cagg ชนกับ refresh policy ได้
-- ถ้าชนจะได้ error `tuple concurrently updated` ซึ่งทำให้ migration ทั้งไฟล์ล้ม
-- ตอน service start ทั้งที่ไม่มีอะไรเสีย
--
-- สองชั้นที่กันไว้: ข้ามถ้าค่าตรงอยู่แล้ว และจับ error ถ้ายังชนจนได้
-- รอบถัดไปที่ service start จะทำให้สำเร็จเอง
DO $$
DECLARE
    v RECORD;
BEGIN
    FOR v IN
        SELECT format('%I.%I', view_schema, view_name) AS cagg
          FROM timescaledb_information.continuous_aggregates
         WHERE (view_schema, view_name) IN (
                   ('dw', 'cagg_pump_1m'),
                   ('dw', 'cagg_dma_flow_1m'),
                   ('stg', 'cagg_ingest_lag_1m'))
           AND materialized_only
    LOOP
        BEGIN
            EXECUTE format(
                'ALTER MATERIALIZED VIEW %s SET (timescaledb.materialized_only = false)', v.cagg);
            RAISE NOTICE 'เปิด real-time aggregation ให้ %', v.cagg;
        EXCEPTION WHEN others THEN
            RAISE NOTICE 'ข้าม % ไว้ก่อน (%) รอบถัดไปจะทำให้สำเร็จ', v.cagg, SQLERRM;
        END;
    END LOOP;
END $$;

-- cagg รายชั่วโมงของ dw ยังเป็น materialized_only = true โดยตั้งใจ
-- การเปิด real-time จะทำให้กราฟช่วงยาวต้องสแกนข้อมูลดิบถึงหนึ่งชั่วโมงทุกครั้ง
-- ข้อแลกเปลี่ยนคือ v_pump_trend_1h / v_dma_trend_1h / v_quality_trend_1h
-- ตามหลังของจริงได้ถึงราวหนึ่งชั่วโมง ซึ่งยอมรับได้สำหรับกราฟรายชั่วโมง
