-- 008: นโยบายอายุข้อมูล ชั้น raw ทิ้งได้ไม่เสียดาย แต่ warehouse ทิ้งไม่ได้
--
-- ข้อมูลมาตรวัดน้ำผู้ใช้และ water balance เก็บยาวกว่าชุดอื่น
-- เพราะ NRW ต้องเทียบปีต่อปี และใบแจ้งหนี้ต้องย้อนตรวจได้

SELECT add_retention_policy('raw.pump_telemetry', INTERVAL '7 days',  if_not_exists => TRUE);
SELECT add_retention_policy('raw.dma_flow',       INTERVAL '7 days',  if_not_exists => TRUE);
SELECT add_retention_policy('raw.reservoir',      INTERVAL '7 days',  if_not_exists => TRUE);
SELECT add_retention_policy('raw.water_quality',  INTERVAL '30 days', if_not_exists => TRUE);
SELECT add_retention_policy('raw.device_event',   INTERVAL '30 days', if_not_exists => TRUE);
SELECT add_retention_policy('raw.ami_reading',    INTERVAL '90 days', if_not_exists => TRUE);

SELECT add_retention_policy('stg.pump_telemetry', INTERVAL '14 days', if_not_exists => TRUE);
SELECT add_retention_policy('stg.dma_flow',       INTERVAL '14 days', if_not_exists => TRUE);
SELECT add_retention_policy('stg.reservoir',      INTERVAL '14 days', if_not_exists => TRUE);
SELECT add_retention_policy('stg.water_quality',  INTERVAL '60 days', if_not_exists => TRUE);
SELECT add_retention_policy('stg.ami_reading',    INTERVAL '90 days', if_not_exists => TRUE);

ALTER TABLE dw.fact_pump_telemetry SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'device_sk',
    timescaledb.compress_orderby   = 'event_ts DESC'
);
SELECT add_compression_policy('dw.fact_pump_telemetry', INTERVAL '3 days', if_not_exists => TRUE);
SELECT add_retention_policy('dw.fact_pump_telemetry',   INTERVAL '365 days', if_not_exists => TRUE);

ALTER TABLE dw.fact_dma_flow SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'dma_sk',
    timescaledb.compress_orderby   = 'event_ts DESC'
);
SELECT add_compression_policy('dw.fact_dma_flow', INTERVAL '3 days', if_not_exists => TRUE);
SELECT add_retention_policy('dw.fact_dma_flow',   INTERVAL '730 days', if_not_exists => TRUE);

ALTER TABLE dw.fact_water_quality SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'point_sk',
    timescaledb.compress_orderby   = 'event_ts DESC'
);
SELECT add_compression_policy('dw.fact_water_quality', INTERVAL '7 days', if_not_exists => TRUE);
-- ผลคุณภาพน้ำเป็นหลักฐานตามกฎหมาย เก็บ 5 ปี
SELECT add_retention_policy('dw.fact_water_quality', INTERVAL '1825 days', if_not_exists => TRUE);

ALTER TABLE dw.fact_reservoir SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'station_sk',
    timescaledb.compress_orderby   = 'event_ts DESC'
);
SELECT add_compression_policy('dw.fact_reservoir', INTERVAL '3 days', if_not_exists => TRUE);
SELECT add_retention_policy('dw.fact_reservoir',   INTERVAL '365 days', if_not_exists => TRUE);
