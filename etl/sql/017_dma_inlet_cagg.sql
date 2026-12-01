-- 017: continuous aggregate สำหรับ water balance รายชั่วโมงของ DMA
--
-- ส่วนที่แก้คือ CTE `inlet` ใน DMA_HOURLY_SQL ซึ่งอ่าน dw.fact_dma_flow ดิบ
-- ย้อนหลัง 5 ชั่วโมงทุกครั้งที่ job load_hourly_facts ทำงาน (ทุก 120 วินาที)
-- วัดเมื่อ 2026-11-28 บนข้อมูลจริง
--
--     Index Scan  rows=665,194    Execution Time 761 ms
--
-- แพงน้อยกว่าฝั่งพลังงาน (4,817 ms) แต่เป็นงานซ้ำแบบเดียวกัน
-- และ job เดียวกันรันทั้งสอง statement ต่อกันในหนึ่ง transaction
--
-- หลักการเดียวกับ 016: เก็บผลรวมกับจำนวนแยกกัน ไม่เก็บค่าเฉลี่ย
-- เพราะ avg ของ avg ให้ค่าเท่าเดิมเฉพาะเมื่อทุก bucket มีจำนวนตัวอย่างเท่ากัน
-- และไม่มีค่า NULL ซึ่งไม่จริง เพราะ zone_pressure_bar กับ inlet_flow_m3h
-- เป็นคอลัมน์ที่ยอมให้ NULL ได้ ส่วน count(*) ของ pressure_samples ต้องเป็น
-- จำนวนแถวทั้งหมด ไม่ใช่จำนวนแถวที่มีค่าแรงดัน จึงเก็บแยกจาก pressure_n
--
-- ทำไมไม่ใช้ dw.cagg_dma_flow_1m ที่มีอยู่
--   ตัวนั้นเก็บ avg_pressure_bar กับ avg_flow_m3h เป็นค่าเฉลี่ยไปแล้ว
--   และไม่มี sum(dt_seconds) ซึ่ง covered_seconds ต้องใช้
CREATE MATERIALIZED VIEW IF NOT EXISTS dw.cagg_dma_inlet_5m
WITH (timescaledb.continuous) AS
SELECT
    time_bucket(INTERVAL '5 minutes', event_ts) AS bucket,
    dma_sk,
    area_sk,
    sum(volume_m3)                            AS volume_m3,
    sum(dt_seconds)                           AS covered_seconds,
    sum(zone_pressure_bar)                    AS pressure_sum,
    count(zone_pressure_bar)                  AS pressure_n,
    min(zone_pressure_bar)                    AS min_pressure_bar,
    count(*) FILTER (WHERE is_pressure_ok)    AS pressure_ok_samples,
    count(*)                                  AS pressure_samples,
    sum(inlet_flow_m3h)                       AS flow_sum,
    count(inlet_flow_m3h)                     AS flow_n,
    min(inlet_flow_m3h)                       AS min_flow_m3h
FROM dw.fact_dma_flow
GROUP BY bucket, dma_sk, area_sk
WITH NO DATA;

SELECT add_continuous_aggregate_policy('dw.cagg_dma_inlet_5m',
    start_offset => INTERVAL '6 hours',
    end_offset   => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '5 minutes',
    if_not_exists => TRUE);

-- เปิด real-time aggregation ด้วยเหตุผลเดียวกับ 016
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM timescaledb_information.continuous_aggregates
         WHERE view_schema = 'dw' AND view_name = 'cagg_dma_inlet_5m'
           AND materialized_only
    ) THEN
        BEGIN
            ALTER MATERIALIZED VIEW dw.cagg_dma_inlet_5m
                SET (timescaledb.materialized_only = false);
        EXCEPTION WHEN others THEN
            RAISE NOTICE 'ข้าม dw.cagg_dma_inlet_5m ไว้ก่อน (%)', SQLERRM;
        END;
    END IF;
END $$;

-- การเติมข้อมูลย้อนหลังครั้งแรกทำที่ etl/etl/core/migrate.py (_bootstrap_caggs)
