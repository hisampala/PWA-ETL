-- 001: extension และ schema แบ่งตามชั้นข้อมูล (แนว medallion)
CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
-- pg_stat_statements ต้องอยู่ใน shared_preload_libraries ด้วย (ดู compose.yaml)
-- ถ้าไม่ได้โหลดไว้ คำสั่งนี้จะล้ม แต่ migrate.py ข้ามให้ (token อยู่ใน _IGNORABLE)
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- raw  : ชั้นรับข้อมูลดิบ เขียนต่อท้ายเท่านั้น เก็บตามที่หน้างานส่งมาจริง
-- stg  : แปลงชนิดข้อมูล ล้าง ตัดข้อมูลซ้ำ และติด flag คุณภาพข้อมูลไว้ทุกแถว
-- dw   : data warehouse ตามแบบ star schema ของ Kimball
-- mart : data mart สำหรับฝ่ายธุรกิจ สรุปไว้ล่วงหน้าให้ BI เรียกเร็ว
-- ops  : ชั้นควบคุม ETL (log การรัน, watermark, ผลตรวจคุณภาพข้อมูล)
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS stg;
CREATE SCHEMA IF NOT EXISTS dw;
CREATE SCHEMA IF NOT EXISTS mart;
CREATE SCHEMA IF NOT EXISTS ops;

COMMENT ON SCHEMA raw  IS 'ชั้นรับข้อมูลดิบ เก็บ payload จาก MQTT ตามเดิม เขียนต่อท้ายเท่านั้น';
COMMENT ON SCHEMA stg  IS 'ชั้นเตรียมข้อมูล แปลงชนิด ล้าง ตัดข้อมูลซ้ำ พร้อม flag คุณภาพข้อมูล';
COMMENT ON SCHEMA dw   IS 'Data warehouse มี dimension มาตรฐานและตาราง fact (star schema)';
COMMENT ON SCHEMA mart IS 'Data mart สรุปล่วงหน้าสำหรับ dashboard และฝ่ายธุรกิจ';
COMMENT ON SCHEMA ops  IS 'ชั้นควบคุม ETL: log การรัน, watermark, ผลตรวจคุณภาพข้อมูล';
