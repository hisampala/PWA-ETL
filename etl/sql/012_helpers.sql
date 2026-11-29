-- 012: ฟังก์ชันช่วยและตารางอ้างอิงเกณฑ์ ที่ทั้ง ETL และ dashboard ใช้ร่วมกัน

-- แปลง timestamp เป็น surrogate key ของกะ (กะกลางคืนคาบเกี่ยวเที่ยงคืน)
CREATE OR REPLACE FUNCTION dw.shift_sk_at(ts TIMESTAMPTZ, tz TEXT DEFAULT 'Asia/Bangkok')
RETURNS INTEGER
LANGUAGE sql STABLE PARALLEL SAFE AS $fn$
    SELECT s.shift_sk
    FROM dw.dim_shift s
    WHERE CASE
        WHEN s.start_hour < s.end_hour
            THEN EXTRACT(HOUR FROM ts AT TIME ZONE tz) >= s.start_hour
             AND EXTRACT(HOUR FROM ts AT TIME ZONE tz) <  s.end_hour
        ELSE EXTRACT(HOUR FROM ts AT TIME ZONE tz) >= s.start_hour
          OR EXTRACT(HOUR FROM ts AT TIME ZONE tz) <  s.end_hour
    END
    LIMIT 1;
$fn$;

CREATE OR REPLACE FUNCTION dw.date_sk_at(ts TIMESTAMPTZ, tz TEXT DEFAULT 'Asia/Bangkok')
RETURNS INTEGER
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    -- cast เป็น date ก่อนเรียก to_char
    --
    -- to_char บน timestamp ต้องตีความ format ของทั้งวันและเวลา
    -- ส่วน to_char บน date ทำงานน้อยกว่ามาก
    -- วัดบน stg.pump_telemetry 1.59 ล้านแถว (2026-11-27):
    --   to_char(ts AT TIME ZONE tz, 'YYYYMMDD')          22,001 ms
    --   to_char((ts AT TIME ZONE tz)::date, 'YYYYMMDD')   1,667 ms   <- ที่ใช้
    -- ผลลัพธ์เท่ากันทุกแถว
    --
    -- PARALLEL SAFE จำเป็น ถ้าไม่ระบุ PostgreSQL ถือว่า unsafe
    -- แล้ว query ที่เรียกฟังก์ชันนี้จะใช้ parallel plan ไม่ได้เลย
    SELECT to_char((ts AT TIME ZONE tz)::date, 'YYYYMMDD')::INTEGER;
$fn$;

-- แปลงเป็นตัวเลขอย่างปลอดภัย: JSON จากหน้างานอาจเป็น string, null หรือค่าขยะ
CREATE OR REPLACE FUNCTION stg.to_num(v JSONB)
RETURNS DOUBLE PRECISION
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $fn$
BEGIN
    IF v IS NULL OR jsonb_typeof(v) = 'null' THEN
        RETURN NULL;
    END IF;
    RETURN (v #>> '{}')::DOUBLE PRECISION;
EXCEPTION WHEN others THEN
    RETURN NULL;
END;
$fn$;

-- เกณฑ์คุณภาพน้ำประปา อ้างอิงเกณฑ์น้ำประปาดื่มได้ของไทยและแนวทางของ WHO
-- เก็บเป็นตารางเพื่อให้แก้เกณฑ์ได้โดยไม่ต้องแก้โค้ด และให้ dashboard อ่านเกณฑ์เดียวกัน
CREATE TABLE IF NOT EXISTS dw.ref_quality_limit (
    param_code   TEXT        PRIMARY KEY,
    param_name   TEXT        NOT NULL,
    unit         TEXT        NOT NULL,
    min_value    DOUBLE PRECISION,
    max_value    DOUBLE PRECISION,
    -- ค่าที่ควรอยู่ในเกณฑ์ที่ดี (ไม่ใช่เกณฑ์บังคับ) ใช้ทำแถบสีบน dashboard
    ideal_min    DOUBLE PRECISION,
    ideal_max    DOUBLE PRECISION,
    violation_code TEXT      NOT NULL,
    reference    TEXT,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO dw.ref_quality_limit
    (param_code, param_name, unit, min_value, max_value, ideal_min, ideal_max, violation_code, reference)
VALUES
    ('chlorine',     'คลอรีนอิสระคงเหลือ', 'mg/L',  0.20, 1.00, 0.30, 0.80, 'LOW_CHLORINE',      'เกณฑ์น้ำประปา: ปลายท่อต้องไม่ต่ำกว่า 0.2 mg/L'),
    ('turbidity',    'ความขุ่น',          'NTU',   NULL, 4.00, NULL, 1.00, 'HIGH_TURBIDITY',    'เกณฑ์น้ำประปาดื่มได้ ไม่เกิน 4 NTU (WHO แนะนำ < 1)'),
    ('ph',           'ความเป็นกรด-ด่าง',   '-',     6.50, 8.50, 7.00, 8.00, 'PH_OUT_OF_RANGE',   'เกณฑ์น้ำประปาดื่มได้ 6.5-8.5'),
    ('conductivity', 'ค่าการนำไฟฟ้า',      'µS/cm', NULL, 1200, NULL, 600,  'HIGH_CONDUCTIVITY', 'ใช้แทนค่า TDS โดยประมาณ')
ON CONFLICT (param_code) DO UPDATE SET
    param_name     = EXCLUDED.param_name,
    unit           = EXCLUDED.unit,
    min_value      = EXCLUDED.min_value,
    max_value      = EXCLUDED.max_value,
    ideal_min      = EXCLUDED.ideal_min,
    ideal_max      = EXCLUDED.ideal_max,
    violation_code = EXCLUDED.violation_code,
    reference      = EXCLUDED.reference,
    updated_at     = now();

-- UARL ตามสูตรของ IWA: ปริมาณน้ำรั่วที่หลีกเลี่ยงไม่ได้ (ลิตร/วัน)
--   UARL = (18 x ความยาวท่อเมน km + 0.8 x จำนวนราย + 25 x ความยาวท่อบริการ km) x แรงดันเฉลี่ย (เมตร)
-- ใช้เป็นตัวหารของ ILI เพื่อเทียบ DMA ที่ขนาดและแรงดันต่างกันได้อย่างเป็นธรรม
CREATE OR REPLACE FUNCTION dw.uarl_l_day(
    mains_km DOUBLE PRECISION,
    connections INTEGER,
    service_line_km DOUBLE PRECISION,
    avg_pressure_m DOUBLE PRECISION
) RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT CASE
        WHEN COALESCE(avg_pressure_m, 0) <= 0 THEN NULL
        ELSE (18.0 * COALESCE(mains_km, 0)
            + 0.8  * COALESCE(connections, 0)
            + 25.0 * COALESCE(service_line_km, 0)) * avg_pressure_m
    END;
$fn$;

-- แปลงแรงดัน bar เป็นเมตรน้ำ (1 bar ≈ 10.197 เมตร) เพราะสูตร IWA ใช้หน่วยเมตร
CREATE OR REPLACE FUNCTION dw.bar_to_m(p DOUBLE PRECISION)
RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT p * 10.197;
$fn$;

-- ตารางค้นหาสินทรัพย์แบบรวมทุกชนิด
--
-- alarm ในระบบประปาเกิดได้กับเครื่องสูบ DMA ถังเก็บน้ำ จุดเก็บตัวอย่าง และมาตรวัดน้ำผู้ใช้
-- ทุกชนิดมีรหัสของตัวเองแต่ต้อง map กลับไปหา DMA และเขตจ่ายน้ำเดียวกัน
-- view นี้รวมการ map ทั้งหมดไว้ที่เดียว ทำให้ job ที่สร้าง fact ไม่ต้องเขียน CASE ซ้ำ
CREATE OR REPLACE VIEW dw.v_asset_lookup AS
SELECT d.device_code       AS asset_code,
       'PUMP'              AS asset_kind,
       d.device_sk,
       d.station_sk,
       d.dma_sk,
       d.area_sk
  FROM dw.dim_device d
 WHERE d.is_current
UNION ALL
SELECT dma.dma_code, 'DMA', NULL::int, NULL::int, dma.dma_sk, dma.area_sk
  FROM dw.dim_dma dma
UNION ALL
-- ใบสั่งงานซ่อมท่อรั่วใช้รหัสนำหน้าด้วย LEAK- เพื่อแยกจาก alarm ของ DMA
SELECT 'LEAK-' || dma.dma_code, 'DMA', NULL::int, NULL::int, dma.dma_sk, dma.area_sk
  FROM dw.dim_dma dma
UNION ALL
SELECT s.reservoir_code, 'RESERVOIR', NULL::int, s.station_sk, s.dma_sk, s.area_sk
  FROM dw.dim_station s
 WHERE s.reservoir_code IS NOT NULL
UNION ALL
SELECT sp.point_code, 'SAMPLE_POINT', NULL::int, NULL::int, sp.dma_sk, sp.area_sk
  FROM dw.dim_sample_point sp
UNION ALL
SELECT m.meter_code, 'METER', NULL::int, NULL::int, m.dma_sk, m.area_sk
  FROM dw.dim_customer_meter m;

-- ---------------------------------------------------------------------------
-- เกณฑ์ความสั่นตาม ISO 10816-7:2009
-- ---------------------------------------------------------------------------
-- ISO 10816-7:2009 คือมาตรฐานที่ตรงกับเครื่องสูบ rotodynamic กำลังเกิน 1 kW
-- (ไม่ใช่ ISO 10816-3 หรือ ISO 20816-3 ซึ่งระบุชัดว่าไม่ครอบคลุมเครื่องสูบ
--  ที่ใบพัดติดตั้งบนเพลามอเตอร์โดยตรง)
--
-- มาตรฐานแยกเกณฑ์ตาม 2 ตัวแปร ไม่ใช่ค่าเดียวทุกเครื่อง
--   1) Category 1 = เครื่องที่ต้องการความเชื่อถือได้สูง  Category 2 = งานทั่วไป
--   2) กำลังพิกัด ≤ 200 kW หรือ > 200 kW
--
-- ขอบเขตโซนความเร็วความสั่น (mm/s rms, วัดที่ชิ้นส่วนไม่หมุน):
--
--   โซน                    Cat 1 ≤200kW  Cat 1 >200kW  Cat 2 ≤200kW  Cat 2 >200kW
--   A/B (เครื่องใหม่)            2.5           3.5           3.2           4.2
--   B/C (เดินต่อเนื่องได้)        4.0           5.0           5.1           6.1
--   C/D (เสี่ยงเสียหาย)          6.6           7.6           8.5           9.5
--
-- ระบบนี้ใช้ขอบ B/C เป็น warn (เลยจุดที่เดินต่อเนื่องระยะยาวได้)
-- และขอบ C/D เป็น alarm (เข้าโซนที่ความสั่นรุนแรงพอจะทำให้เครื่องเสียหาย)
--
-- การจับคู่ criticality กับ category เป็นข้อตกลงของโครงการนี้ ไม่ใช่ของมาตรฐาน:
--   criticality A -> Category 1   (เครื่องที่หยุดแล้วน้ำไม่ถึงผู้ใช้น้ำ)
--   criticality B, C, NULL -> Category 2
--
-- แหล่งอ้างอิง: docs/references/03-hydraulics-pumps.md และ 07-sources.md
CREATE OR REPLACE FUNCTION dw.iso10816_7_category(p_criticality TEXT)
RETURNS SMALLINT
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT CASE WHEN upper(COALESCE(p_criticality, 'C')) = 'A' THEN 1 ELSE 2 END::smallint;
$fn$;

-- ขอบโซน B/C = เกณฑ์เตือน
CREATE OR REPLACE FUNCTION dw.iso10816_7_vib_warn_mms(
    p_criticality TEXT, p_rated_power_kw DOUBLE PRECISION)
RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    -- กำลังพิกัดที่เป็น NULL ให้ถือว่า ≤ 200 kW ซึ่งเป็นเกณฑ์ที่เข้มกว่า
    -- เตือนเร็วเกินไปยังตรวจสอบได้ แต่เตือนช้าเกินไปคือเครื่องเสียหายแล้ว
    SELECT CASE
        WHEN dw.iso10816_7_category(p_criticality) = 1
             AND COALESCE(p_rated_power_kw, 0) > 200 THEN 5.0
        WHEN dw.iso10816_7_category(p_criticality) = 1 THEN 4.0
        WHEN COALESCE(p_rated_power_kw, 0) > 200 THEN 6.1
        ELSE 5.1
    END;
$fn$;

-- ขอบโซน C/D = เกณฑ์ alarm
CREATE OR REPLACE FUNCTION dw.iso10816_7_vib_alarm_mms(
    p_criticality TEXT, p_rated_power_kw DOUBLE PRECISION)
RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT CASE
        WHEN dw.iso10816_7_category(p_criticality) = 1
             AND COALESCE(p_rated_power_kw, 0) > 200 THEN 7.6
        WHEN dw.iso10816_7_category(p_criticality) = 1 THEN 6.6
        WHEN COALESCE(p_rated_power_kw, 0) > 200 THEN 9.5
        ELSE 8.5
    END;
$fn$;
