# 02 · สัญญาระหว่างระบบ

เอกสารนี้คือสัญญาที่ผู้ส่งและผู้รับต้องยึดร่วมกัน
ถ้าจะเปลี่ยนอะไรในนี้ ต้องแก้ทั้งสองฝั่งพร้อมกัน

## ตารางสรุป topic

| topic | ความถี่ | ตารางปลายทาง | batch | ชนิดใน `transform/quality.py` |
|---|---|---|---|---|
| `scada/{area}/{dma}/{station}/{device}/telemetry` | 2 วินาที | `raw.pump_telemetry` | 400 / 1 วิ | `pump` |
| `scada/{area}/{dma}/inlet/flow` | 2 วินาที | `raw.dma_flow` | 200 / 1 วิ | `dma_flow` |
| `scada/{area}/{dma}/{reservoir}/level` | 10 วินาที | `raw.reservoir` | 200 / 2 วิ | `reservoir` |
| `scada/{area}/{dma}/{asset}/event` | ตามเหตุ | `raw.device_event` | 100 / 1 วิ | — |
| `wq/{area}/{dma}/{point}/sample` | 60 วินาที | `raw.water_quality` | 300 / 3 วิ | `water_quality` |
| `ami/{area}/{dma}/{meter}/reading` | รายชั่วโมง | `raw.ami_reading` | 500 / 2 วิ | `ami` |
| `billing/{area}/{dma}/consumption` | รายชั่วโมง | `raw.dma_billing` | 200 / 2 วิ | — |
| `cmms/workorder` | ตามเหตุ | `raw.work_order` | 50 / 2 วิ | — |
| `asset/master` | เมื่อเปลี่ยน (retain) | `raw.asset_master` | 1 | — |

ระดับของ topic สำคัญ — MQTT wildcard `+` ตรงกับหนึ่งระดับพอดี
`scada/+/+/+/+/telemetry` (6 ระดับ) จึงไม่ชนกับ `scada/+/+/+/event` (5 ระดับ)
ถ้าเพิ่ม topic ใหม่ต้องนับระดับให้ไม่ชนกับของเดิม

## กฎที่ทุก payload ต้องทำตาม

### field ที่บังคับ

| field | ชนิด | ถ้าไม่มี |
|---|---|---|
| `msg_id` | UUID | **ปฏิเสธเข้า dead letter** — ตัดข้อมูลซ้ำไม่ได้ |
| `ts` | ISO 8601 พร้อม timezone | **ปฏิเสธเข้า dead letter** |
| field ระบุตัวตน | string | **ปฏิเสธเข้า dead letter** |

field ระบุตัวตนต่างกันตามชนิดข้อมูล

| ชนิด | field |
|---|---|
| `pump` | `device_id` |
| `dma_flow` | `dma_id` |
| `reservoir` | `reservoir_id` |
| `water_quality` | `point_id` |
| `ami` | `meter_id` |

### field บริบท

ควรมี ถ้าไม่มีก็ยังผ่านแต่จะ join dimension ได้ไม่ครบ

`area_id`, `dma_id`, `station_id` ตามลำดับชั้นของสินทรัพย์นั้น

### รูปแบบที่ระบบทนได้

ETL ออกแบบให้รับข้อมูลที่ไม่สมบูรณ์ได้ ไม่ใช่ปฏิเสธทั้งแถว

| สิ่งที่ส่งมา | ระบบทำอะไร | flag |
|---|---|---|
| ตัวเลขเป็น string `"3.2"` | แปลงให้ | `CAST_COERCED` |
| ค่าเป็น `null` | เก็บแถวไว้ ค่านั้นเป็น NULL | `NULL_MEASURE` |
| ค่าหลุดช่วง เช่น `9999` | ทิ้งเฉพาะค่านั้น | `OUT_OF_RANGE` |
| ค่าติดลบในค่าที่ติดลบไม่ได้ | ทิ้งเฉพาะค่านั้น | `NEGATIVE_VALUE` |
| ไม่มี field ค่าวัดหลัก | เก็บแถวไว้ หักคะแนน | `MISSING_MEASURE` |
| `ts` เป็นเวลาอนาคตเกิน 60 วินาที | ตรึงเป็นเวลาที่รับ | `FUTURE_TIMESTAMP` |
| มาช้าเกิน 120 วินาที | ยังประมวลผลตามเวลาเกิดเหตุจริง | `LATE_ARRIVAL` |
| `status` หรือ `alarm` ไม่รู้จัก | แทนด้วย `UNKNOWN` | `UNKNOWN_STATUS` / `UNKNOWN_ALARM` |

ช่วงค่าที่ยอมรับอยู่ใน `etl/etl/core/config.py` → `PUMP_RANGES`, `DMA_RANGES`,
`RESERVOIR_RANGES`, `QUALITY_RANGES`, `AMI_RANGES`

---

## payload แต่ละสาย

### เครื่องสูบ — `scada/.../telemetry`

```json
{
  "schema_version": 3,
  "msg_id": "uuid",
  "seq": 12345,
  "device_id": "PMP-0101-01",
  "station_id": "PS-0101",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "ts": "2026-11-27T10:15:30.000Z",
  "status": "RUNNING",
  "alarm": "NONE",
  "suction_bar": 0.47,
  "discharge_bar": 3.12,
  "flow_m3h": 78.4,
  "motor_temp_c": 52.3,
  "current_amp": 31.2,
  "voltage_v": 401.5,
  "power_kw": 18.64,
  "vibration_mms": 1.84,
  "rpm": 2641,
  "runtime_hours": 12157.7,
  "edge_health_index": 88.3
}
```

`status` ที่ยอมรับ: `RUNNING` · `STANDBY` · `STARTING` · `STOPPING` · `FAULT` · `MAINTENANCE`

ค่าวัดหลัก (ถ้าหายหมดทั้งสี่ตัว แถวจะได้ `is_valid = false`):
`discharge_bar`, `flow_m3h`, `motor_temp_c`, `current_amp`

`edge_health_index` คือค่าที่อุปกรณ์คำนวณเอง **ระบบไม่ใช้ค่านี้**
warehouse คำนวณ `health_index` ใหม่จากค่าวัดจริงเทียบกับเกณฑ์ใน `dim_device`
เพราะต้องคำนวณด้วยสูตรเดียวกันทุกเครื่องไม่ว่าอุปกรณ์จะเป็นรุ่นไหน

### มาตรวัดน้ำทางเข้า DMA — `scada/.../inlet/flow`

```json
{
  "schema_version": 3,
  "msg_id": "uuid",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "ts": "2026-11-27T10:15:30.000Z",
  "inlet_flow_m3h": 53.4,
  "inlet_total_m3": 25623.9,
  "zone_pressure_bar": 2.47,
  "min_pressure_bar": 2.31,
  "valve_position_pct": 100
}
```

`inlet_total_m3` เป็นค่าสะสมของมาตร ระบบ**ไม่ใช้**ค่านี้คำนวณปริมาณ
แต่คำนวณจาก `inlet_flow_m3h × dt_seconds` เพราะค่าสะสมจะผิดถ้ามาตรถูกเปลี่ยนหรือรีเซ็ต

ค่าวัดหลัก: `inlet_flow_m3h`, `zone_pressure_bar`

### ถังเก็บน้ำใส — `scada/.../level`

```json
{
  "schema_version": 3,
  "msg_id": "uuid",
  "reservoir_id": "RES-0101",
  "station_id": "PS-0101",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "ts": "2026-11-27T10:15:30.000Z",
  "level_m": 3.62,
  "volume_m3": 1086.0,
  "pct_full": 72.4,
  "inflow_m3h": 132.0,
  "outflow_m3h": 53.4
}
```

ค่าวัดหลัก: `level_m`, `volume_m3`

### คุณภาพน้ำ — `wq/.../sample`

```json
{
  "schema_version": 3,
  "msg_id": "uuid",
  "point_id": "WQ-0101-FAR",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "ts": "2026-11-27T10:15:30.000Z",
  "chlorine_mg_l": 0.63,
  "turbidity_ntu": 0.49,
  "ph": 7.38,
  "conductivity_us_cm": 332.1,
  "water_temp_c": 27.4
}
```

ค่าวัดหลัก: `chlorine_mg_l`, `turbidity_ntu`, `ph`

การเทียบเกณฑ์**ไม่ทำที่นี่** ทำตอนโหลดเข้า `fact_water_quality`
โดยอ่านเกณฑ์จาก `dw.ref_quality_limit` อุปกรณ์จึงไม่ต้องรู้เกณฑ์
และแก้เกณฑ์ได้โดยไม่ต้องแตะอุปกรณ์

### มาตรวัดน้ำผู้ใช้ — `ami/.../reading`

```json
{
  "schema_version": 3,
  "msg_id": "uuid",
  "meter_id": "MTR-0101-0001",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "customer_type": "RESIDENTIAL",
  "ts": "2026-11-27T10:00:00.000Z",
  "interval_seconds": 3600,
  "index_m3": 2225.812,
  "consumption_m3": 0.0761,
  "flow_lph": 76.1,
  "battery_pct": 93.8,
  "meter_flags": ["CONTINUOUS_FLOW"]
}
```

**`consumption_m3` คือปริมาณของช่วง `interval_seconds` ไม่ใช่ของหนึ่งชั่วโมงเสมอ**
`flow_lph` เป็นอัตราต่อชั่วโมงเสมอ จึงเทียบกันได้ทุกรอบการอ่าน

เรื่องนี้เคยเป็นบั๊ก: ตอนย่อรอบอ่านลงเพื่อ demo แต่ละข้อความยังแทนหนึ่งชั่วโมงเต็ม
การรวมรายชั่วโมงจึงนับเกิน 30 เท่า แก้โดยให้ค่าแทนช่วงเวลาที่ผ่านไปจริง

`meter_flags` ที่ยอมรับ: `CONTINUOUS_FLOW` · `NO_FLOW` · `REVERSE_FLOW` ·
`SPIKE` · `BATTERY_LOW`

ETL เก็บ flag เหล่านี้ไว้ แต่**ตรวจซ้ำด้วยเกณฑ์ของตัวเองด้วย** เพราะมาตรต่างรุ่น
ตีความ "ไหลต่อเนื่อง" ไม่เหมือนกัน warehouse ต้องมีนิยามเดียว

ค่าวัดหลัก: `consumption_m3` (ยอมให้ติดลบ เพราะน้ำไหลย้อนเกิดได้จริง)

### ปริมาณน้ำจำหน่าย — `billing/.../consumption`

```json
{
  "schema_version": 3,
  "billing_id": "uuid",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "ts": "2026-11-27T10:00:00.000Z",
  "billed_m3": 42.31,
  "unbilled_authorized_m3": 0.21,
  "active_connections": 1850
}
```

ใช้ `billing_id` แทน `msg_id`

**นี่คือตัวตั้งด้าน "น้ำจำหน่าย" ของ water balance** คิดจากผู้ใช้น้ำทั้ง DMA
ไม่ใช่จากมาตร AMI ที่สุ่มมา สองอย่างนี้ต่างกันและอย่าสับสน

`unbilled_authorized_m3` คือน้ำที่ใช้อย่างถูกต้องแต่ไม่เก็บเงิน
เช่น ล้างท่อ ดับเพลิง หรือการใช้ของหน่วยงานรัฐที่ได้รับการยกเว้น

### เหตุการณ์และ alarm — `scada/.../event`

```json
{
  "event_id": "uuid",
  "ts": "2026-11-27T10:15:30.000Z",
  "device_id": "PMP-0101-01",
  "asset_kind": "PUMP",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "event_type": "ALARM_RAISED",
  "alarm_code": "HIGH_VIBRATION",
  "from_status": null,
  "to_status": null,
  "detail": { "vibration_mms": 7.34, "bearing_wear": 0.84 }
}
```

`asset_kind`: `PUMP` · `DMA` · `RESERVOIR` · `SAMPLE_POINT` · `METER`
`event_type`: `ALARM_RAISED` · `ALARM_CLEARED` · `STATE_CHANGE` · `MAINT_START` · `MAINT_END`

`device_id` ต้องตรงกับรหัสที่อยู่ใน `dw.v_asset_lookup` ไม่อย่างนั้น
`fact_alarm_episode` จะ join ไม่ติดและ alarm นั้นจะหายไปเงียบ ๆ

ต้องส่ง `ALARM_CLEARED` ทุกครั้งที่ alarm หาย ถ้าไม่ส่ง ช่วง alarm จะค้างเปิด
และทำให้ตัวเลขความพร้อมใช้และชั่วโมง-รายที่เดือดร้อนเพี้ยนทั้งหมด
ระบบมีกลไกปิดอัตโนมัติรองรับ (`EXPIRE_EPISODES_SQL`) แต่เป็นตัวช่วย ไม่ใช่สิ่งที่ควรพึ่ง

### ใบสั่งงานซ่อม — `cmms/workorder`

```json
{
  "schema_version": 3,
  "wo_number": "WO-C1042",
  "asset_id": "PMP-0101-01",
  "asset_kind": "PUMP",
  "dma_id": "DMA-0101",
  "area_id": "AREA-01",
  "wo_type": "CORRECTIVE",
  "priority": "P1",
  "alarm_code": "OVER_TEMP",
  "opened_at": "2026-11-27T10:15:30.000Z",
  "started_at": null,
  "closed_at": null,
  "labor_hours": null,
  "part_cost_thb": null,
  "labor_cost_thb": null,
  "water_saved_m3_day": null,
  "status": "OPEN"
}
```

`wo_type`: `PREVENTIVE` · `CORRECTIVE` · `PREDICTIVE` · `LEAK_REPAIR`
`status`: `OPEN` · `IN_PROGRESS` · `CLOSED`

ส่งหลายครั้งต่อหนึ่งใบตามสถานะที่เปลี่ยน ETL upsert บน `wo_number`
และใช้ `COALESCE` เพื่อไม่ให้ค่าที่เคยส่งมาแล้วถูกลบด้วย null

`water_saved_m3_day` มีเฉพาะงาน `LEAK_REPAIR` ใช้คิดมูลค่าน้ำที่กู้คืนได้ต่อปี
ซึ่งเป็นตัวเลขที่ใช้พิสูจน์ความคุ้มค่าของงานลดน้ำสูญเสีย

### ข้อมูลหลัก — `asset/master`

ส่งแบบ **retain** และ **เฉพาะเมื่อเนื้อหาเปลี่ยน**

```json
{
  "schema_version": 3,
  "ts": "2026-11-27T10:00:00.000Z",
  "service_areas": [ ... ],
  "dmas": [ ... ],
  "stations": [ ... ],
  "sample_points": [ ... ],
  "customer_meters": [ ... ],
  "devices": [ ... ]
}
```

ที่ 100 DMA payload นี้ใหญ่ราว **1,084 KB** ถ้าส่งทุก 60 วินาทีจะเขียนลงชั้น raw
ประมาณ 78 MB ต่อชั่วโมงโดยไม่ได้อะไรเพิ่ม

retain flag ทำให้ผู้รับที่ subscribe ทีหลัง (เช่น Node-RED ที่เพิ่ง restart)
ได้ข้อมูลล่าสุดทันที จึงไม่ต้องส่งซ้ำเพื่อกันพลาด

payload นี้**ไม่มี** `duty_role` และ `runtime_hours` เพราะเป็นสถานะการเดินเครื่อง
ไม่ใช่ข้อมูลหลัก และมาทาง telemetry อยู่แล้ว ถ้าใส่ไว้ hash จะเปลี่ยนทุกรอบ
ทำให้กลไก "ส่งเฉพาะเมื่อเปลี่ยน" ใช้ไม่ได้

---

## สิ่งที่ผู้ส่งต้องรับประกัน

1. `msg_id` ไม่ซ้ำกันข้ามข้อความที่ต่างกัน (ใช้ UUID v4)
2. ถ้าส่งซ้ำข้อความเดิม ต้องใช้ `msg_id` **เดิม** ไม่ใช่สร้างใหม่
   ไม่อย่างนั้นการตัดข้อมูลซ้ำจะไม่ทำงาน
3. `ts` ต้องมี timezone ชัดเจน ห้ามส่งเวลาลอยที่ไม่มี offset
4. QoS 1 อย่างน้อย เพื่อให้ข้อความไม่หายตอน broker หรือ subscriber restart
5. รหัสสินทรัพย์ต้องตรงกับที่ส่งใน `asset/master`
   ถ้าส่งรหัสที่ไม่มีใน asset master ระบบจะลงทะเบียนให้อัตโนมัติด้วย
   `criticality = 'C'` แล้ว log เตือน ซึ่งทำให้ระบบไม่พัง แต่ dimension จะไม่ครบ
