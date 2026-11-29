-- รันครั้งเดียวตอน initdb ของ volume ใหม่เท่านั้น
--
-- ที่นี่ทำแค่เปิด extension ส่วน schema ทั้งหมด (raw / stg / dw / mart / ops)
-- เป็นหน้าที่ของ migration ฝั่ง Python ที่ etl/sql/*.sql ซึ่งรันทุกครั้งที่ ETL start
-- ทำแบบนี้เพราะ init.sql จะไม่รันซ้ำเมื่อ volume มีข้อมูลอยู่แล้ว การวาง schema ไว้ที่นี่
-- จะทำให้ของจริงกับ repo ไม่ตรงกัน
CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
