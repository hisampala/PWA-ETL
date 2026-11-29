-- 013: ข้อมูลหลักที่ผู้กรอกเอง (manual master data)
--
-- เขตจ่ายน้ำและ DMA ส่วนใหญ่มาจาก feed `asset/master` ของระบบต้นทาง
-- แต่ของจริงมีกรณีที่ต้องกรอกมือ เช่น เปิด DMA ใหม่ที่ยังไม่เข้าระบบทะเบียนสินทรัพย์
-- หรือแก้ค่าที่ feed ส่งมาผิด
--
-- ออกแบบเป็น **append-only event log** ไม่ใช่ตารางที่แก้ทับ เพราะ
--   1. ได้ audit trail ว่าใครแก้อะไรเมื่อไร ซึ่ง master data ต้องมี
--   2. replay ได้ ถ้ากฎการนำไปใช้เปลี่ยน ก็ประมวลผล log เดิมใหม่ได้
--   3. form ไม่ต้องรู้กฎความสัมพันธ์ของข้อมูล หน้าที่นั้นอยู่ที่ Python ที่เดียว
--
-- Node-RED เขียนลงที่นี่เท่านั้น ไม่เขียน dw.dim_* โดยตรง
-- job `load_dimensions` เป็นคนตรวจกฎแล้วนำไปใช้ และเขียนผลกลับมาที่ ops.manual_master_result
--
-- ความหมายของ action:
--   UPSERT  เพิ่มหรือแก้ไข และ **ยึดค่านี้ไว้ถาวร** ทับค่าที่ feed asset/master ส่งมา
--           ETL จะนำไปใช้ซ้ำทุกรอบ ไม่อย่างนั้น feed จะเขียนทับคืนภายใน 1 นาที
--   DELETE  ลบออกจาก dimension (ทำได้เฉพาะเมื่อไม่มีอะไรอ้างอิงถึงและไม่มีข้อมูลย้อนหลัง)
--   RELEASE คืนสิทธิ์ให้ feed เป็นเจ้าของเรกคอร์ดนี้อีกครั้ง เลิกยึดค่าที่กรอกมือ

CREATE TABLE IF NOT EXISTS raw.manual_master (
    entry_id     BIGSERIAL   PRIMARY KEY,
    ingest_ts    TIMESTAMPTZ NOT NULL DEFAULT now(),
    entity       TEXT        NOT NULL,   -- SERVICE_AREA | DMA
    action       TEXT        NOT NULL,   -- UPSERT | DELETE | RELEASE
    entity_code  TEXT        NOT NULL,
    payload      JSONB       NOT NULL DEFAULT '{}'::jsonb,
    submitted_by TEXT,
    source       TEXT        NOT NULL DEFAULT 'node-red-form',
    CONSTRAINT manual_master_entity_chk CHECK (entity IN ('SERVICE_AREA', 'DMA')),
    CONSTRAINT manual_master_action_chk CHECK (action IN ('UPSERT', 'DELETE', 'RELEASE'))
);

-- ฐานข้อมูลที่สร้างก่อนจะมี action RELEASE ต้องขยาย constraint เดิม
ALTER TABLE raw.manual_master DROP CONSTRAINT IF EXISTS manual_master_action_chk;
ALTER TABLE raw.manual_master ADD CONSTRAINT manual_master_action_chk
    CHECK (action IN ('UPSERT', 'DELETE', 'RELEASE'));
CREATE INDEX IF NOT EXISTS manual_master_ingest_idx ON raw.manual_master (ingest_ts DESC);
CREATE INDEX IF NOT EXISTS manual_master_code_idx   ON raw.manual_master (entity, entity_code, ingest_ts DESC);

-- ผลการนำแต่ละรายการไปใช้ เป็นช่องทางที่ ETL ตอบกลับไปให้ form แสดง
-- การปฏิเสธไม่ใช่ error ของระบบ แต่เป็นคำตอบที่ผู้กรอกต้องเห็น
-- เช่น "ลบเขตนี้ไม่ได้ เพราะยังมี DMA อยู่ 2 DMA"
CREATE TABLE IF NOT EXISTS ops.manual_master_result (
    entry_id     BIGINT      PRIMARY KEY REFERENCES raw.manual_master(entry_id) ON DELETE CASCADE,
    applied_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    status       TEXT        NOT NULL,   -- APPLIED | REJECTED
    message      TEXT,
    CONSTRAINT manual_master_result_status_chk CHECK (status IN ('APPLIED', 'REJECTED'))
);
CREATE INDEX IF NOT EXISTS manual_master_result_applied_idx
    ON ops.manual_master_result (applied_at DESC);

-- เรกคอร์ดที่ผู้กรอกมือยึดไว้อยู่ตอนนี้
-- ETL ใช้ view นี้นำค่าไปใช้ซ้ำทุกรอบ และ form ใช้แสดงว่าอันไหนถูกยึดไว้
-- "ยึดอยู่" คือรายการที่ action ล่าสุดเป็น UPSERT ที่นำไปใช้สำเร็จ
-- และยังไม่ถูก DELETE หรือ RELEASE ตามมาทีหลัง
CREATE OR REPLACE VIEW mart.v_manual_master_override AS
WITH latest AS (
    -- เอารายการที่นำไปใช้สำเร็จล่าสุดของแต่ละรหัส "ไม่ว่า action จะเป็นอะไร"
    -- ต้องเอาล่าสุดก่อนแล้วค่อยกรอง ไม่ใช่กรองก่อน
    -- ไม่อย่างนั้นถ้าล่าสุดเป็น RELEASE จะเผลอไปหยิบ UPSERT เก่ากว่ามาใช้ต่อ
    SELECT DISTINCT ON (m.entity, m.entity_code)
           m.entity, m.entity_code, m.action, m.payload, m.entry_id, m.ingest_ts, m.submitted_by
      FROM raw.manual_master m
      JOIN ops.manual_master_result r ON r.entry_id = m.entry_id AND r.status = 'APPLIED'
     ORDER BY m.entity, m.entity_code, m.entry_id DESC
)
SELECT entity, entity_code, payload, entry_id, ingest_ts, submitted_by
  FROM latest
 WHERE action = 'UPSERT';

-- view ให้ form อ่านสถานะล่าสุดของแต่ละรายการที่ส่งเข้ามา
CREATE OR REPLACE VIEW mart.v_manual_master_log AS
SELECT m.entry_id,
       m.ingest_ts,
       m.entity,
       m.action,
       m.entity_code,
       COALESCE(m.submitted_by, '-')                  AS submitted_by,
       COALESCE(r.status, 'PENDING')                  AS status,
       COALESCE(r.message, 'รอ job load_dimensions นำไปใช้') AS message,
       r.applied_at,
       m.payload
  FROM raw.manual_master m
  LEFT JOIN ops.manual_master_result r ON r.entry_id = m.entry_id
 ORDER BY m.ingest_ts DESC;

-- view ให้ form แสดงรายการเขตจ่ายน้ำที่ใช้งานอยู่ พร้อมจำนวนของที่อ้างอิงถึง
-- ตัวเลขอ้างอิงเป็นตัวบอกผู้กรอกว่าลบได้หรือไม่ ก่อนจะกดลบ
CREATE OR REPLACE VIEW mart.v_service_area_admin AS
SELECT a.area_code,
       a.area_name,
       a.province,
       a.region,
       a.energy_tariff_thb_kwh,
       a.production_cost_thb_m3,
       a.tariff_thb_m3,
       (SELECT count(*) FROM dw.dim_dma d WHERE d.area_sk = a.area_sk)    AS dma_count,
       (SELECT count(*) FROM dw.dim_station s WHERE s.area_sk = a.area_sk) AS station_count,
       (SELECT count(*) FROM dw.dim_device dv
         WHERE dv.area_sk = a.area_sk AND dv.is_current)                  AS device_count,
       a.updated_at
  FROM dw.dim_service_area a
 ORDER BY a.area_code;

CREATE OR REPLACE VIEW mart.v_dma_admin AS
SELECT d.dma_code,
       d.dma_name,
       a.area_code,
       d.customer_profile,
       d.connection_count,
       d.population_served,
       d.mains_length_km,
       d.service_line_length_km,
       d.avg_pipe_age_years,
       d.service_min_pressure_bar,
       d.service_max_pressure_bar,
       d.legit_night_use_l_conn_h,
       d.nrw_target_pct,
       (SELECT count(*) FROM dw.dim_station s WHERE s.dma_sk = d.dma_sk)  AS station_count,
       (SELECT count(*) FROM dw.dim_device dv
         WHERE dv.dma_sk = d.dma_sk AND dv.is_current)                    AS device_count,
       d.updated_at
  FROM dw.dim_dma d
  JOIN dw.dim_service_area a ON a.area_sk = d.area_sk
 ORDER BY d.dma_code;
