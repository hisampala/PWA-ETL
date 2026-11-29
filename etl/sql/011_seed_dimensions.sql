-- 011: ข้อมูลตั้งต้นของ dimension ที่ไม่เปลี่ยนตามเวลา

INSERT INTO dw.dim_shift (shift_code, shift_name, start_hour, end_hour, planned_minutes) VALUES
    ('A', 'กะเช้า (06-14)',   6, 14, 480),
    ('B', 'กะบ่าย (14-22)',  14, 22, 480),
    ('C', 'กะกลางคืน (22-06)', 22,  6, 480)
ON CONFLICT (shift_code) DO UPDATE SET shift_name = EXCLUDED.shift_name;

-- alarm ของระบบประปา แยกตามชนิดสินทรัพย์
-- affects_service = กระทบผู้ใช้น้ำโดยตรง ใช้คิดจำนวนรายที่เดือดร้อนและชั่วโมงที่น้ำไม่ไหล
INSERT INTO dw.dim_alarm
    (alarm_code, alarm_name, severity, category, asset_kind, failure_mode, is_downtime, affects_service, recommended_action)
VALUES
    ('NONE',            'ไม่มี alarm',              'NONE',     'NONE',          'PUMP',   NULL,                     FALSE, FALSE, NULL),
    ('UNKNOWN',         'ไม่รู้จัก / ไม่มีรหัส',       'INFO',     'SENSOR',        'PUMP',   'ข้อมูลขาดช่วง',           FALSE, FALSE, 'ตรวจการ map ของ edge gateway'),
    -- เครื่องสูบน้ำ
    ('OVER_TEMP',       'มอเตอร์ร้อนเกินกำหนด',      'CRITICAL', 'ELECTRICAL',    'PUMP',   'ฉนวนขดลวดเสื่อม',        TRUE,  TRUE,  'หยุดเครื่อง สลับไปเครื่องสำรอง ตรวจพัดลมระบายความร้อนและขดลวด'),
    ('OVER_CURRENT',    'กระแสมอเตอร์เกินกำหนด',     'CRITICAL', 'ELECTRICAL',    'PUMP',   'โรเตอร์ติดขัด / โหลดเกิน', TRUE,  TRUE,  'ตรวจสิ่งอุดตันที่ใบพัดและแรงดันไฟที่จ่ายเข้า'),
    ('HIGH_VIBRATION',  'ความสั่นสะเทือนสูง',        'WARNING',  'MECHANICAL',    'PUMP',   'แบริ่งเสีย หรือไม่สมดุล',  FALSE, FALSE, 'นัดวิเคราะห์การสั่น และตรวจการตั้งศูนย์เพลา'),
    ('BEARING_WEAR',    'ตรวจพบแบริ่งสึกหรอ',        'WARNING',  'MECHANICAL',    'PUMP',   'แบริ่งเสื่อมสภาพ',        FALSE, FALSE, 'วางแผนเปลี่ยนแบริ่งในรอบหยุดซ่อมถัดไป'),
    ('SEAL_LEAK',       'ซีลกลไกรั่ว',               'WARNING',  'MECHANICAL',    'PUMP',   'หน้าสัมผัสซีลสึก',        FALSE, FALSE, 'ตรวจซีล และวางแผนเปลี่ยน'),
    ('CAVITATION',      'เกิดคาวิเทชัน',             'WARNING',  'HYDRAULIC',     'PUMP',   'NPSH เหลือน้อย',         FALSE, FALSE, 'ตรวจระดับน้ำในถังดูดและวาล์วด้านดูด ลดรอบปั๊ม'),
    ('LOW_SUCTION',     'แรงดันด้านดูดต่ำ',          'CRITICAL', 'HYDRAULIC',     'PUMP',   'น้ำด้านดูดไม่พอ',         TRUE,  TRUE,  'หยุดเครื่องก่อนซีลไหม้ ตรวจระดับน้ำในถังเก็บน้ำใส'),
    ('DRY_RUN',         'เดินเครื่องแบบไม่มีน้ำ',     'CRITICAL', 'HYDRAULIC',     'PUMP',   'ซีลไหม้',                TRUE,  TRUE,  'หยุดเครื่องทันที เติมน้ำด้านดูดให้กลับมาก่อนเดินใหม่'),
    -- โซนจ่ายน้ำ (DMA)
    ('LOW_ZONE_PRESSURE', 'แรงดันในโซนต่ำกว่าเกณฑ์',  'CRITICAL', 'HYDRAULIC',     'DMA',    'กำลังสูบไม่พอ / ท่อแตก',  FALSE, TRUE,  'ตรวจเครื่องสูบที่เดินอยู่ ตำแหน่งวาล์ว และหาท่อแตกในโซน'),
    ('BURST_MAIN',      'สงสัยท่อเมนแตก',            'CRITICAL', 'LOSS',          'DMA',     'ท่อเมนแตก',              FALSE, TRUE,  'ส่งทีมสำรวจทันที น้ำเข้าโซนพุ่งขึ้นพร้อมแรงดันตก'),
    ('HIGH_NIGHT_FLOW', 'น้ำไหลกลางคืนสูงผิดปกติ',    'WARNING',  'LOSS',          'DMA',     'น้ำรั่วในเครือข่าย',      FALSE, FALSE, 'ส่งทีมสำรวจหาจุดรั่วด้วย step test ในช่วงกลางคืน'),
    ('NRW_ABOVE_TARGET', 'น้ำสูญเสียเกินเป้า',        'WARNING',  'LOSS',          'DMA',     'น้ำรั่วสะสม',            FALSE, FALSE, 'ทบทวน water balance ของโซน และจัดลำดับงานซ่อมท่อ'),
    -- ถังเก็บน้ำใส
    ('RESERVOIR_LOW',   'ระดับน้ำในถังต่ำ',          'CRITICAL', 'HYDRAULIC',     'RESERVOIR', 'น้ำเข้าไม่พอกับการใช้', FALSE, TRUE,  'เพิ่มการสูบน้ำเข้า หรือลดการจ่ายชั่วคราวก่อนน้ำหมดถัง'),
    ('RESERVOIR_HIGH',  'ระดับน้ำในถังสูงเกิน',       'WARNING',  'HYDRAULIC',     'RESERVOIR', 'น้ำล้นทิ้ง',           FALSE, FALSE, 'ลดการสูบน้ำเข้า ตรวจวาล์วและลูกลอย'),
    -- คุณภาพน้ำ
    ('LOW_CHLORINE',    'คลอรีนคงเหลือต่ำกว่าเกณฑ์',  'CRITICAL', 'WATER_QUALITY', 'SAMPLE_POINT', 'ระบบจ่ายคลอรีนขัดข้อง', FALSE, TRUE, 'ตรวจเครื่องจ่ายคลอรีนทันที และเก็บตัวอย่างตรวจแบคทีเรีย'),
    ('HIGH_CHLORINE',   'คลอรีนคงเหลือสูงเกินเกณฑ์',  'WARNING',  'WATER_QUALITY', 'SAMPLE_POINT', 'จ่ายคลอรีนเกินขนาด',   FALSE, FALSE, 'ลดอัตราการจ่ายคลอรีน ตรวจการคาลิเบรตเครื่องวัด'),
    ('HIGH_TURBIDITY',  'ความขุ่นสูงเกินเกณฑ์',       'CRITICAL', 'WATER_QUALITY', 'SAMPLE_POINT', 'ตะกอนหลุดในเส้นท่อ',  FALSE, TRUE,  'ระบายน้ำล้างเส้นท่อ และแจ้งผู้ใช้น้ำในพื้นที่'),
    ('PH_OUT_OF_RANGE', 'pH อยู่นอกช่วงที่ยอมรับ',    'WARNING',  'WATER_QUALITY', 'SAMPLE_POINT', 'การปรับ pH ผิดพลาด',  FALSE, FALSE, 'ตรวจระบบปรับ pH และคาลิเบรตเครื่องวัด'),
    ('HIGH_CONDUCTIVITY', 'ค่าการนำไฟฟ้าสูง',        'WARNING',  'WATER_QUALITY', 'SAMPLE_POINT', 'น้ำปนเปื้อน / น้ำเค็มรุก', FALSE, FALSE, 'เก็บตัวอย่างตรวจเพิ่ม และตรวจแหล่งน้ำดิบ'),
    -- มาตรน้ำผู้ใช้
    ('METER_CONTINUOUS_FLOW', 'มาตรมีน้ำไหลต่อเนื่อง', 'INFO',    'LOSS',          'METER',  'ท่อรั่วในบ้านผู้ใช้',     FALSE, FALSE, 'แจ้งผู้ใช้น้ำตรวจท่อและชักโครกในบ้าน'),
    ('METER_NO_FLOW',   'มาตรไม่มีน้ำไหลนานผิดปกติ',  'INFO',     'SENSOR',        'METER',  'มาตรค้าง / บ้านว่าง',     FALSE, FALSE, 'ตรวจสภาพมาตรหน้างาน และยืนยันสถานะผู้ใช้'),
    ('METER_REVERSE_FLOW', 'มาตรวัดน้ำไหลย้อน',      'WARNING',  'SENSOR',        'METER',  'ติดตั้งผิดทาง / แรงดันย้อน', FALSE, FALSE, 'ตรวจทิศทางการติดตั้งมาตรและเช็กวาล์วกันย้อน'),
    ('METER_BATTERY_LOW', 'แบตเตอรี่มาตรใกล้หมด',     'INFO',     'SENSOR',        'METER',  'แบตเตอรี่หมดอายุ',       FALSE, FALSE, 'วางแผนเปลี่ยนแบตเตอรี่ก่อนขาดการส่งข้อมูล'),
    -- ทั่วไป
    ('SENSOR_FAULT',    'เซ็นเซอร์ผิดปกติ',          'WARNING',  'SENSOR',        'PUMP',   'transmitter เสีย',       FALSE, FALSE, 'คาลิเบรตหรือเปลี่ยน transmitter'),
    ('COMM_LOSS',       'ขาดการสื่อสาร',             'WARNING',  'SENSOR',        'PUMP',   'ปัญหาเครือข่าย / gateway', FALSE, FALSE, 'ตรวจ gateway และ MQTT broker'),
    ('MAINTENANCE',     'หยุดซ่อมตามแผน',            'INFO',     'NONE',          'PUMP',   NULL,                     TRUE,  FALSE, 'อยู่ระหว่างดำเนินงานตามใบสั่งงาน')
ON CONFLICT (alarm_code) DO UPDATE SET
    alarm_name         = EXCLUDED.alarm_name,
    severity           = EXCLUDED.severity,
    category           = EXCLUDED.category,
    asset_kind         = EXCLUDED.asset_kind,
    failure_mode       = EXCLUDED.failure_mode,
    is_downtime        = EXCLUDED.is_downtime,
    affects_service    = EXCLUDED.affects_service,
    recommended_action = EXCLUDED.recommended_action;

-- สร้าง dimension วันที่ครั้งเดียว ครอบคลุมช่วงอายุของ project
INSERT INTO dw.dim_date (date_sk, full_date, year, quarter, month, month_name,
                         week_of_year, day_of_month, day_of_week, day_name, is_weekend, year_month)
SELECT
    to_char(d, 'YYYYMMDD')::INTEGER,
    d::DATE,
    EXTRACT(YEAR    FROM d)::SMALLINT,
    EXTRACT(QUARTER FROM d)::SMALLINT,
    EXTRACT(MONTH   FROM d)::SMALLINT,
    to_char(d, 'Month'),
    EXTRACT(WEEK FROM d)::SMALLINT,
    EXTRACT(DAY  FROM d)::SMALLINT,
    EXTRACT(ISODOW FROM d)::SMALLINT,
    to_char(d, 'Day'),
    EXTRACT(ISODOW FROM d) >= 6,
    to_char(d, 'YYYY-MM')
FROM generate_series(DATE '2024-01-01', DATE '2028-12-31', INTERVAL '1 day') AS d
ON CONFLICT (date_sk) DO NOTHING;
