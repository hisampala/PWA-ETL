-- 021: ถอน index ซ้ำบน raw.pump_telemetry
--
-- 003 เคยสร้าง raw_pump_telemetry_ingest_idx (ingest_ts DESC) ทั้งที่ create_hypertable
-- สร้าง pump_telemetry_ingest_ts_idx นิยามเดียวกันให้แล้ว (ตรวจเมื่อ 2026-11-29)
-- ตัวซ้ำทำให้ทุก INSERT บนตารางที่เขียนถี่ที่สุดต้องอัปเดต index สองตัวโดยไม่ได้อะไร
--
-- DROP ต้องขอ lock ระดับสูงสุดบน hypertable และ chunk ทั้งหมด ซึ่งชนกับ policy_compression()
-- จึงจำกัดเวลารอด้วย lock_timeout เฉพาะ transaction นี้ (SET LOCAL ไม่รั่วไปคำสั่งอื่น)
-- ถ้ารอไม่ได้ให้ข้ามไปก่อน แล้วรอบ start ถัดไปจะลองใหม่เอง
-- เมื่อ index ถูกถอนแล้ว คำสั่งนี้ไม่ขอ lock อีก เพราะเช็ก to_regclass ก่อน
DO $$
BEGIN
    IF to_regclass('raw.raw_pump_telemetry_ingest_idx') IS NOT NULL THEN
        SET LOCAL lock_timeout = '5s';
        DROP INDEX raw.raw_pump_telemetry_ingest_idx;
    END IF;
EXCEPTION
    WHEN lock_not_available THEN
        RAISE NOTICE 'ข้ามการถอน raw_pump_telemetry_ingest_idx รอบนี้ (lock ไม่ว่าง) จะลองใหม่ตอน start ครั้งหน้า';
END
$$;
