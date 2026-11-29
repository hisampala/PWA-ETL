-- 000: ลบ object รุ่นแรกที่ใช้กรอบ "โรงงานผลิตชิ้นงาน" ซึ่งผิด domain
--
-- project นี้คือระบบประปา (สูบจ่ายน้ำถึงครัวเรือน) ไม่ใช่สายการผลิต
-- แนวคิด OEE / good_units / scrap_units / ideal_cycle_seconds ใช้กับประปาไม่ได้
-- ของที่ถูกต้องคือ water balance, NRW, แรงดันบริการ และคุณภาพน้ำ
--
-- **สำคัญ**: schema ใหม่ใช้ชื่อตารางซ้ำกับของเดิมหลายตัว เช่น `dw.fact_alarm_episode`,
-- `dw.fact_work_order`, `dw.dim_device`, `mart.maintenance_priority`
-- ถ้าสั่ง DROP ตรง ๆ ทุกครั้งที่ ETL start ข้อมูลจริงจะหายทุกครั้งที่ restart
-- รวมถึงประวัติ SCD2 ของเครื่องสูบและช่วง alarm ที่ยังเปิดอยู่
--
-- จึงตรวจก่อนว่ายังมีร่องรอยของ schema เดิมอยู่หรือไม่
-- (dim_plant / oee_daily / stg.production / raw.telemetry มีเฉพาะใน domain เดิม)
-- ถ้าไม่มีแล้วก็ข้ามทั้งไฟล์ ผลคือการลบเกิดขึ้นครั้งเดียวตอนย้าย domain
-- และรันซ้ำได้อย่างปลอดภัยตลอดไป

DO $legacy$
DECLARE
    stmt TEXT;
    legacy_objects TEXT[] := ARRAY[
        -- view และ continuous aggregate ของ domain เดิม
        'DROP VIEW IF EXISTS mart.v_plant_live_kpi CASCADE',
        'DROP VIEW IF EXISTS mart.v_device_live CASCADE',
        'DROP VIEW IF EXISTS mart.v_alarm_active CASCADE',
        'DROP VIEW IF EXISTS mart.v_anomaly_recent CASCADE',
        'DROP VIEW IF EXISTS mart.v_pipeline_health CASCADE',
        'DROP VIEW IF EXISTS mart.v_etl_job_status CASCADE',
        'DROP VIEW IF EXISTS mart.v_device_trend_1m CASCADE',
        'DROP VIEW IF EXISTS mart.v_device_trend_1h CASCADE',
        'DROP MATERIALIZED VIEW IF EXISTS dw.cagg_telemetry_1m CASCADE',
        'DROP MATERIALIZED VIEW IF EXISTS dw.cagg_telemetry_1h CASCADE',
        'DROP MATERIALIZED VIEW IF EXISTS stg.cagg_ingest_lag_1m CASCADE',
        -- mart ที่เลิกใช้ และ mart ที่ใช้ชื่อซ้ำแต่โครงคอลัมน์เปลี่ยนทั้งหมด
        'DROP TABLE IF EXISTS mart.oee_daily CASCADE',
        'DROP TABLE IF EXISTS mart.energy_cost_daily CASCADE',
        'DROP TABLE IF EXISTS mart.device_health_daily CASCADE',
        'DROP TABLE IF EXISTS mart.alarm_pareto CASCADE',
        'DROP TABLE IF EXISTS mart.reliability_monthly CASCADE',
        'DROP TABLE IF EXISTS mart.maintenance_priority CASCADE',
        'DROP TABLE IF EXISTS mart.dq_daily CASCADE',
        -- fact และ dimension ของ domain เดิม
        'DROP TABLE IF EXISTS dw.fact_production_hourly CASCADE',
        'DROP TABLE IF EXISTS dw.fact_energy_hourly CASCADE',
        'DROP TABLE IF EXISTS dw.fact_work_order CASCADE',
        'DROP TABLE IF EXISTS dw.fact_alarm_episode CASCADE',
        'DROP TABLE IF EXISTS dw.fact_telemetry CASCADE',
        'DROP TABLE IF EXISTS dw.dim_device CASCADE',
        'DROP TABLE IF EXISTS dw.dim_line CASCADE',
        'DROP TABLE IF EXISTS dw.dim_plant CASCADE',
        -- staging ของ domain เดิม
        'DROP TABLE IF EXISTS stg.production CASCADE',
        'DROP TABLE IF EXISTS stg.telemetry CASCADE',
        'DROP TABLE IF EXISTS stg.device_event CASCADE',
        'DROP TABLE IF EXISTS stg.work_order CASCADE',
        -- landing zone ของ domain เดิม (raw.telemetry ถูกแทนด้วย raw.pump_telemetry)
        'DROP TABLE IF EXISTS raw.production CASCADE',
        'DROP TABLE IF EXISTS raw.telemetry CASCADE',
        -- ตารางของเวอร์ชันแรกสุด ก่อนจะมีการแบ่ง schema
        'DROP TABLE IF EXISTS public.pump_telemetry CASCADE'
    ];
BEGIN
    IF to_regclass('dw.dim_plant') IS NULL
       AND to_regclass('mart.oee_daily') IS NULL
       AND to_regclass('stg.production') IS NULL
       AND to_regclass('raw.telemetry') IS NULL
       AND to_regclass('public.pump_telemetry') IS NULL THEN
        RAISE NOTICE 'ไม่พบ object ของ domain เดิม ข้ามการลบ';
        RETURN;
    END IF;

    RAISE NOTICE 'พบ schema ของ domain เดิม กำลังลบเพื่อย้ายไป domain ประปา';
    FOREACH stmt IN ARRAY legacy_objects LOOP
        EXECUTE stmt;
    END LOOP;

    -- watermark และผลตรวจคุณภาพของ job/check ที่ไม่มีอยู่แล้ว
    -- ถ้าไม่ลบ view จะยังโชว์ผลครั้งสุดท้ายของ check ที่เลิกใช้ค้างไว้
    IF to_regclass('ops.watermark') IS NOT NULL THEN
        DELETE FROM ops.watermark
         WHERE job_name IN ('stage_production', 'stage_telemetry',
                            'load_fact_telemetry', 'load_hourly_facts');
    END IF;
    IF to_regclass('ops.dq_result') IS NOT NULL THEN
        DELETE FROM ops.dq_result
         WHERE check_name IN ('telemetry_core_measures_present', 'telemetry_rows_valid',
                              'telemetry_msg_id_unique', 'telemetry_arrival_lag',
                              'device_reporting_coverage');
    END IF;
END
$legacy$;

-- watermark ของ job ที่ไม่มีอยู่ในโค้ดแล้ว ต้องลบทุกครั้งที่ migrate
-- ไม่ใช่เฉพาะครั้งที่ยังพบ object ของ domain เดิม เพราะ DO block ข้างบน RETURN
-- ทันทีเมื่อไม่พบ ทำให้แถวที่ค้างอยู่แล้วไม่เคยถูกลบ
-- ผลของแถวค้าง: `make status` รายงาน cursor ที่ตามหลัง 43 ชั่วโมง
-- ทั้งที่ job นั้นไม่มีอยู่ในระบบแล้ว กลบ cursor ตัวที่ค้างจริง
--
-- `load_hourly_facts` ไม่อยู่ในรายการนี้โดยเจตนา เพราะ domain ประปาใช้ชื่อเดิมซ้ำ
-- ลบทุกรอบจะทำให้ job นั้นไล่ข้อมูลใหม่ตั้งแต่ต้นทุกครั้งที่ migrate
DELETE FROM ops.watermark
 WHERE job_name IN ('stage_production', 'stage_telemetry', 'load_fact_telemetry');
