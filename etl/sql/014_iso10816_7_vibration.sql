-- ปรับเกณฑ์ความสั่นของเครื่องสูบที่ยังค้างค่า default เดิม (4.5 / 7.1 mm/s)
--
-- ค่า 4.5 / 7.1 เดิมเป็นค่าเดียวใช้ทุกเครื่อง ซึ่งไม่ตรงกับ ISO 10816-7:2009
-- ที่แยกเกณฑ์ตาม category และกำลังพิกัด (ดู 012_helpers.sql)
--
-- อัปเดตเฉพาะแถวที่ยังมีค่าเท่ากับ default เดิมพอดีทั้งสองค่า
-- เพราะนั่นคือสัญญาณว่าไม่เคยมีใครตั้งค่านี้เอง
-- เครื่องที่คนตั้งเกณฑ์ไว้แล้วจะไม่ถูกแตะ
--
-- รันได้ครั้งเดียว ใช้แถวใน ops.watermark เป็นตัวกัน
-- ถ้าไม่กัน migration จะรันทุกครั้งที่ service start แล้วทับค่าที่ผู้ใช้
-- ตั้งเป็น 4.5 / 7.1 ด้วยความตั้งใจกลับคืนทุกครั้งแบบไม่มีคำอธิบาย
--
-- หมายเหตุเรื่อง SCD2: ขั้นนี้แก้แถว is_current โดยไม่เปิดเวอร์ชันใหม่
-- เพราะเป็นการแก้ค่า default ที่ตั้งไว้ผิดมาตรฐาน ไม่ใช่การเปลี่ยนของจริงที่หน้างาน
WITH guard AS (
    INSERT INTO ops.watermark (job_name, last_value)
    VALUES ('migrate_iso10816_7_vibration', now())
    ON CONFLICT (job_name) DO NOTHING
    RETURNING job_name
)
UPDATE dw.dim_device d
   SET vib_warn_mms  = dw.iso10816_7_vib_warn_mms(d.criticality, d.rated_power_kw),
       vib_alarm_mms = dw.iso10816_7_vib_alarm_mms(d.criticality, d.rated_power_kw),
       updated_at    = now()
 WHERE EXISTS (SELECT 1 FROM guard)
   AND d.is_current
   AND d.vib_warn_mms  = 4.5
   AND d.vib_alarm_mms = 7.1;
