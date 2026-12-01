-- 020: บีบอัดชั้น raw และ stg ทั้งหมด
--
-- ก่อนไฟล์นี้ มีแต่ dw ที่บีบอัด ชั้น raw กับ stg มีเพียง retention
-- (008) คุมขนาด ซึ่งไม่พอ: วัดเมื่อ 2026-11-28 ข้อมูลแค่ 1.1 วัน
-- raw.pump_telemetry โตถึง 4,159 MB และ raw+stg รวมกันเป็น 8.6 GB จาก
-- ฐานข้อมูล 10.0 GB ถ้าปล่อยถึง retention เต็ม 7/14 วัน ดิสก์ตันแน่
--
-- วัดจริงบน chunk 2026-11-27 เต็มวัน รวม 6 chunk: 4,354 MB -> 612 MB = 7.1 เท่า
--   raw.pump_telemetry  2,330 MB -> 266 MB  = 8.8 เท่า (2 นาที 59 วินาที)
--   raw.dma_flow          499 MB ->  75 MB  = 6.7 เท่า
--   raw.reservoir         101 MB ->  15 MB  = 6.6 เท่า
--   stg.pump_telemetry  1,082 MB -> 190 MB  = 5.7 เท่า
--   stg.dma_flow          291 MB ->  55 MB  = 5.3 เท่า
--   stg.reservoir          51 MB ->  11 MB  = 4.8 เท่า
--
-- JSONB ของ raw บีบได้ดีกว่าคอลัมน์ double precision ของ stg เพราะคีย์ JSON
-- ซ้ำกันทุกแถว ส่วนตัวเลขของ stg ต่างกันจริงแล้ว
--
-- ## หลักการเลือก segmentby
--
-- เลือกคอลัมน์ที่ทำให้แต่ละ segment มีแถวมากพอต่อ chunk (เป้า >= 1000 แถว)
-- เพราะ TimescaleDB บีบอัดเป็นชุดละไม่เกิน 1000 แถวต่อ segment
-- segment เล็กเกินไป = ชุดละไม่กี่แถว = อัตราบีบอัดตก
--
--   raw ทุกตาราง  segmentby = topic   (1 topic = 1 อุปกรณ์/จุดวัด)
--     pump_telemetry   300 topic  chunk 1 วัน  ~9,000 แถว/segment
--     dma_flow         100 topic  chunk 1 วัน ~16,700 แถว/segment
--     reservoir        100 topic  chunk 1 วัน  ~3,400 แถว/segment
--     water_quality    200 topic  chunk 7 วัน  ~3,900 แถว/segment
--     device_event     516 topic  chunk 7 วัน  ~3,100 แถว/segment
--     ami_reading    4,000 topic  chunk 7 วัน    ~700 แถว/segment
--
--   stg ทุกตาราง  segmentby = รหัสสินทรัพย์ตามสายข้อมูล
--
-- ## ทำไม orderby ต้องมีคอลัมน์ของ primary key ด้วย
--
-- ทั้ง raw และ stg มี primary key (raw_id, ingest_ts) / (msg_id, event_ts)
-- TimescaleDB บังคับว่าคอลัมน์ในดัชนี unique ต้องอยู่ใน segmentby หรือ orderby
-- ไม่งั้น ALTER TABLE ... SET (timescaledb.compress) ล้ม
-- raw_id กับ msg_id เป็นค่าไม่ซ้ำกันทุกแถว เอาไปใส่ segmentby ไม่ได้เด็ดขาด
-- (จะได้ segment ละ 1 แถว) จึงใส่เป็นคอลัมน์รองใน orderby ซึ่งแทบไม่มีผล
-- เพราะ event_ts/ingest_ts เกือบไม่ซ้ำอยู่แล้ว
--
-- ## ทำไม orderby ของ stg ต้องนำด้วย loaded_at ไม่ใช่ event_ts
--
-- กับดักที่เสียเวลาที่สุดของงานนี้ รุ่นแรกใช้ orderby = 'event_ts DESC, msg_id'
-- ซึ่งดูถูกต้องเพราะ event_ts เป็นแกนเวลาของ hypertable ผลคือ
-- load_fact_pump_telemetry พุ่งจาก ~1 วินาทีเป็น **14 นาที** ทันทีที่ chunk
-- ของ stg.pump_telemetry ถูกบีบอัด และ job อื่นค้างรอ lock ต่อกันเป็นลูกโซ่
-- จนความหน่วงของข้อมูลขึ้นไป 897 วินาที
--
-- เหตุผล: job โหลด fact ทุกตัวเลือกแถวด้วย `WHERE loaded_at > watermark`
-- ไม่ใช่ `event_ts` (ตั้งใจ เพื่อให้ข้อความที่มาช้ายังถูกหยิบไป ดูคอมเมนต์
-- เหนือ FACT_PUMP_SQL ใน etl/etl/jobs/dw/facts/pump.py)
--
-- chunk ที่บีบอัดแล้วไม่มีดัชนีเหลืออยู่ TimescaleDB ข้ามชุดข้อมูลได้เฉพาะจาก
-- คอลัมน์ min/max ที่สร้างให้คอลัมน์ใน orderby เท่านั้น ถ้า loaded_at ไม่อยู่ใน
-- orderby ก็ไม่มี metadata ให้ตัด ต้องคลายทุก segment ทุกครั้งที่ job รัน
--
-- แก้ด้วยการให้ loaded_at เป็นคอลัมน์แรกของ orderby ไม่กระทบอัตราบีบอัด
-- เพราะ loaded_at = event_ts + lag ไม่กี่วินาที ลำดับจึงแทบเหมือนเดิม
--
-- บทเรียน: เลือก orderby ตาม **คอลัมน์ที่ query ใช้กรอง** ไม่ใช่ตามแกนเวลา
-- ของ hypertable การตัด chunk ทั้งก้อนใช้แกนเวลา แต่การตัดชุดข้อมูลในก้อน
-- ที่บีบแล้วใช้ orderby
--
-- ## ทำไม compress_after ของ raw สั้นกว่า stg
--
-- raw เขียนด้วย ingest_ts = now() จาก Node-RED เท่านั้น ไม่มีข้อมูลย้อนหลัง
-- มาแทรก chunk เก่าได้เลย และผู้อ่านรายเดียวคือ job stage_* ที่ตาม watermark
-- ห่างจากปัจจุบันไม่เกินไม่กี่วินาที จึงบีบอัดเร็วได้ 12 ชั่วโมง
-- (ยัง rollback ได้ถ้า ETL ค้างไม่เกิน 12 ชั่วโมง ยาวกว่านั้นยังอ่านได้ แค่ช้าลง)
--
-- stg ใช้ event_ts เป็นแกนเวลา ข้อมูลมาช้า (is_late) ลงไป chunk เก่าได้
-- จึงเผื่อไว้ 1 วัน  ข้อมูลที่มาช้ากว่านั้นยัง INSERT ได้ (TimescaleDB 2.32
-- รองรับ INSERT ... ON CONFLICT บน chunk ที่บีบอัดแล้ว) แต่ช้ากว่าปกติ
--
-- ## ต้นทุนที่ยอมรับ
--
-- งานบีบอัดกิน I/O หนัก ขณะรัน job ETL ช้าลง 3-10 เท่าชั่วคราวแต่ไม่ล้ม
-- chunk รายวันทุกตารางรวมกันประมาณ 4.5 GB ใช้เวลาราว 6 นาทีต่อวัน
-- schedule_interval 1 ชั่วโมง ทำให้ chunk ถูกบีบอัดภายใน 1 ชั่วโมงหลังครบกำหนด

-- ---------------------------------------------------------------- ชั้น raw

ALTER TABLE raw.pump_telemetry SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.pump_telemetry', INTERVAL '12 hours',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE raw.dma_flow SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.dma_flow', INTERVAL '12 hours',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE raw.reservoir SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.reservoir', INTERVAL '12 hours',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

-- chunk ของสามตารางนี้กว้าง 7 วัน compress_after 1 วันจึงหมายถึง
-- "บีบอัด 1 วันหลัง chunk ปิด" ไม่ใช่ 1 วันหลังข้อมูลเข้า
ALTER TABLE raw.water_quality SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.water_quality', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE raw.device_event SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.device_event', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE raw.ami_reading SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.ami_reading', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

-- สองตารางนี้ยังไม่มี retention policy เลย (ตั้งใจ: ใบแจ้งหนี้และใบสั่งงาน
-- ต้องย้อนตรวจได้) ยิ่งต้องบีบอัด เพราะไม่มีอะไรมาลบให้
ALTER TABLE raw.dma_billing SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.dma_billing', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE raw.work_order SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'topic',
    timescaledb.compress_orderby   = 'ingest_ts DESC, raw_id'
);
SELECT add_compression_policy('raw.work_order', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

-- ---------------------------------------------------------------- ชั้น stg

ALTER TABLE stg.pump_telemetry SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'device_code',
    timescaledb.compress_orderby   = 'loaded_at DESC, event_ts DESC, msg_id'
);
SELECT add_compression_policy('stg.pump_telemetry', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE stg.dma_flow SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'dma_code',
    timescaledb.compress_orderby   = 'loaded_at DESC, event_ts DESC, msg_id'
);
SELECT add_compression_policy('stg.dma_flow', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE stg.reservoir SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'reservoir_code',
    timescaledb.compress_orderby   = 'loaded_at DESC, event_ts DESC, msg_id'
);
SELECT add_compression_policy('stg.reservoir', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE stg.water_quality SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'point_code',
    timescaledb.compress_orderby   = 'loaded_at DESC, event_ts DESC, msg_id'
);
SELECT add_compression_policy('stg.water_quality', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE stg.ami_reading SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'meter_code',
    timescaledb.compress_orderby   = 'loaded_at DESC, event_ts DESC, msg_id'
);
SELECT add_compression_policy('stg.ami_reading', INTERVAL '1 day',
       schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);
