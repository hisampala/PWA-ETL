-- 018: ทำให้การเติมค่าสูงสุดของ alarm episode เป็นแบบเพิ่มทีละช่วง
--
-- ปัญหาที่แก้
--   ENRICH_EPISODES_SQL เดิมคำนวณค่าสูงสุดของทุก episode ที่ยังเปิดใหม่ทั้งหมด
--   ทุกครั้งที่ job load_alarm_episodes ทำงาน (ทุก 60 วินาที) โดยสแกน
--   dw.fact_pump_telemetry จาก started_at ถึง now()
--
--   ต้นทุนจึงโตตามอายุของ episode ที่เปิดอยู่ วัดเมื่อ 2026-11-28
--     มี episode เปิด 4 ตัว   →   26 ms
--     มี episode เปิด 148 ตัว (อายุเฉลี่ย 129 นาที สูงสุด 1,285 นาที)  →  job 24,626 ms
--
-- วิธีแก้
--   max() กับ count() รวมย้อนหลังได้ ค่าสูงสุดของทั้ง episode เท่ากับ
--   ค่าสูงสุดของค่าที่เก็บไว้แล้ว เทียบกับค่าสูงสุดของช่วงใหม่เท่านั้น
--   จึงเก็บว่าเคยคิดถึงเวลาใดไว้ใน enriched_through แล้วสแกนแค่ช่วงหลังจากนั้น
--   ต้นทุนเปลี่ยนจาก O(อายุ episode) เป็น O(ข้อมูลใหม่ 60 วินาที)
--
-- ข้อจำกัดที่ต้องรู้
--   ข้อมูลที่มาช้าและมี event_ts ก่อน enriched_through จะไม่ถูกนับเข้า
--   peak และ sample_count ของ episode นั้น ยอมรับข้อนี้เพราะ
--   ค่าสูงสุดของ episode ใช้จัดลำดับความรุนแรง ไม่ใช่ตัวเลขทางบัญชี
--   ถ้าต้องการคิดใหม่ทั้งหมด ตั้ง enriched_through = NULL ของแถวนั้น
ALTER TABLE dw.fact_alarm_episode
    ADD COLUMN IF NOT EXISTS enriched_through TIMESTAMPTZ;

COMMENT ON COLUMN dw.fact_alarm_episode.enriched_through IS
    'คิด peak กับ sample_count ไปถึง event_ts นี้แล้ว NULL = ยังไม่เคยคิด';

-- แถวที่มีอยู่ก่อน migration นี้ ถูกคิด sample_count มาแบบคิดใหม่ทั้ง episode
-- ถ้าปล่อยให้ enriched_through เป็น NULL รอบแรกของแบบเพิ่มทีละช่วง
-- จะบวกจำนวนของทั้ง episode ทับลงไปอีกครั้ง ทำให้ sample_count เป็นสองเท่า
--
-- จึงบอกว่าแถวเหล่านั้น "คิดไปถึงตอนนี้แล้ว" เสียก่อน
-- ผลข้างเคียงครั้งเดียว: แถวที่ยังเปิดอยู่จะไม่ได้นับข้อมูลช่วงสั้น ๆ
-- ระหว่างรอบ enrich ครั้งสุดท้ายถึงเวลาที่รัน migration นี้
UPDATE dw.fact_alarm_episode
   SET enriched_through = COALESCE(ended_at, now())
 WHERE enriched_through IS NULL AND sample_count > 0;
