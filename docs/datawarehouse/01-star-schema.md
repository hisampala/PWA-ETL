# star schema: dimension, fact, grain และ SCD Type 2

> **สรุปแบบอ่านง่าย**
>
> ไฟล์นี้บอกว่าข้อมูลใน warehouse จัดเรียงอย่างไร
>
> หัวใจคือแยก "สิ่งของ" (DMA สถานี เครื่องสูบ มาตรวัดน้ำ) ออกจาก "เหตุการณ์"
> (ค่าที่วัดได้ alarm ใบสั่งงาน) แล้วเชื่อมกันด้วยรหัสตัวเลข
> ทำให้ถามคำถามใหม่ได้โดยไม่ต้องแก้โครงสร้าง
>
> ส่วนที่สำคัญที่สุดคือ `dim_device` เก็บ **ทุกเวอร์ชัน** ของเครื่องสูบ
> ตัวเลขย้อนหลังจึงอธิบายได้ว่าตอนนั้นใช้เกณฑ์อะไร
>
> ภาพรวมทั้งระบบสำหรับผู้บริหารอยู่ที่ [../README.md](../README.md)


## แผนผัง

```
                    dim_date   dim_shift   dim_alarm
                        │          │           │
  dim_service_area ── dim_dma ── dim_station ── dim_device
         │               │  │                      │
         │               │  └─ dim_sample_point     │
         │               └──── dim_customer_meter   │
         ▼               ▼                          ▼
  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐
  │ fact_dma_flow│  │fact_water_   │  │ fact_pump_telemetry  │
  │              │  │  quality     │  │                      │
  └──────┬───────┘  └──────────────┘  └──────────┬───────────┘
         │                                        │
         │          ┌──────────────┐              │
         └─────────▶│fact_dma_     │◀─────────────┤
                    │  hourly      │              │
                    │(water balance)│         fact_energy_hourly
                    └──────▲───────┘
                           │
          ┌────────────────┼───────────────┐
          │                │               │
  stg.dma_billing   fact_meter_      fact_reservoir
                    reading_hourly

  fact_alarm_episode · fact_work_order   (accumulating snapshot, ครอบทุกชนิดสินทรัพย์)
```

### แบบที่ fact ทุกตัวใช้ ดูจาก fact_pump_telemetry

แผนผังข้างบนให้ภาพรวม รูปนี้ลงรายละเอียดของ fact ตัวเดียว เพื่อให้เห็นชื่อคีย์จริง
และทิศของความสัมพันธ์ fact ตัวอื่นใช้แบบเดียวกัน ต่างกันแค่ชุด dimension

```mermaid
erDiagram
    dim_device        ||--o{ fact_pump_telemetry : device_sk
    dim_station       ||--o{ fact_pump_telemetry : station_sk
    dim_dma           ||--o{ fact_pump_telemetry : dma_sk
    dim_service_area  ||--o{ fact_pump_telemetry : area_sk
    dim_alarm         ||--o{ fact_pump_telemetry : alarm_sk
    dim_date          ||--o{ fact_pump_telemetry : date_sk
    dim_shift         ||--o{ fact_pump_telemetry : shift_sk

    fact_pump_telemetry {
        timestamptz event_ts PK
        uuid msg_id PK
        int device_sk FK
        float flow_m3h "ค่าวัด"
        float power_kw "ค่าวัด"
        float health_index "คำนวณตอนโหลด"
        bool is_anomaly "คำนวณตอนโหลด"
    }
    dim_device {
        int device_sk PK
        text device_code "รหัสจากหน้างาน"
        bool is_current "SCD2"
        timestamptz valid_from "SCD2"
    }
```

สิ่งที่อ่านได้จากรูป

- ด้าน `||` อยู่ที่ dimension ด้าน `o{` อยู่ที่ fact — หนึ่งเครื่องสูบมีค่าวัดหลายแถว
- คีย์ของ fact คือ `(device_sk, event_ts, msg_id)` ไม่ใช่ `device_code`
  การ join จึงใช้ตัวเลข ไม่ใช่ข้อความ
- `dim_device` มี `is_current` กับ `valid_from` เพราะเป็น SCD Type 2
  dimension ตัวอื่นไม่มี เพราะเขียนทับได้ (Type 1)

## ลำดับชั้นสินทรัพย์

```
เขตจ่ายน้ำ (dim_service_area)
  └─ DMA (dim_dma)                     ← หน่วยพื้นฐานของการคิดน้ำสูญเสีย
       ├─ สถานีสูบจ่าย (dim_station)    ← มีถังเก็บน้ำใสของตัวเอง
       │    └─ เครื่องสูบ (dim_device)
       ├─ จุดเก็บตัวอย่างน้ำ (dim_sample_point)
       └─ มาตรวัดน้ำผู้ใช้ (dim_customer_meter)
```

**DMA** (District Metered Area) คือพื้นที่จ่ายน้ำที่ปิดล้อมและมีมาตรวัดน้ำ
ที่ทางเข้า เป็นหน่วยที่การประปาทั่วโลกใช้คิด water balance
เพราะถ้าไม่ปิดล้อมก็ไม่รู้ว่าน้ำเข้าเท่าไรและออกเท่าไร

ทุก fact พา `area_sk` ไปด้วยแม้จะหาได้จาก `dma_sk` อยู่แล้ว
เป็นการ denormalise ที่ตั้งใจ เพื่อให้ query ระดับเขตไม่ต้อง join ผ่าน `dim_dma`
ซึ่งเป็น join ที่เกิดบ่อยที่สุดบน dashboard

### ข้อจำกัดของโมเดลที่ตั้งใจเลือก

**หนึ่งสถานีสูบจ่ายต่อหนึ่ง DMA** ของจริงหลาย DMA มักใช้สถานีร่วมกัน
แต่การแยกสถานีต่อ DMA ทำให้ไฮดรอลิกของแต่ละ DMA เป็นอิสระต่อกัน
ตัวเลข NRW และแรงดันของแต่ละ DMA จึงตีความได้ตรงไปตรงมา

ถ้าวันหนึ่งต้องรองรับหลาย DMA ต่อสถานี ต้องเพิ่มเรื่องการปันสัดส่วนน้ำ
ที่สถานีสูบจ่ายเข้าแต่ละ DMA ซึ่งเป็นการเปลี่ยนโมเดลไม่ใช่เพิ่มคอลัมน์

---

## dimension

### `dim_service_area` — เขตจ่ายน้ำ (SCD Type 1)

| คอลัมน์สำคัญ | ใช้ทำอะไร |
|---|---|
| `energy_tariff_thb_kwh` | คิดค่าไฟของการสูบจ่าย |
| `production_cost_thb_m3` | ต้นทุนที่จ่ายไปกับน้ำที่สูญเสีย |
| `tariff_thb_m3` | รายได้ที่หายไปจากน้ำที่ขายไม่ได้ |

สามค่านี้แยกกันเพราะตอบคำถามต่างกัน
"เสียรายได้เท่าไร" ใช้ `tariff` ส่วน "จ่ายต้นทุนไปเท่าไรกับน้ำที่หาย" ใช้ `production_cost`
การเอาสองอย่างมาบวกกันแล้วเรียกว่า "ความเสียหาย" เป็นการนับซ้ำ

### `dim_dma` — DMA (SCD Type 1)

ตารางนี้สำคัญที่สุดในบรรดา dimension เพราะหลายคอลัมน์เป็น**ตัวตั้งของสูตร**
ไม่ใช่แค่ข้อมูลประกอบ

| คอลัมน์ | เป็นตัวตั้งของ |
|---|---|
| `connection_count` | สูตร UARL, การใช้น้ำกลางคืนที่ปกติ, น้ำรั่วต่อราย |
| `mains_length_km` | สูตร UARL, น้ำรั่วต่อกิโลเมตร |
| `service_line_length_km` | สูตร UARL |
| `legit_night_use_l_conn_h` | น้ำรั่วกลางคืนสุทธิ |
| `service_min_pressure_bar` | pressure compliance, ความต่อเนื่อง, alarm แรงดันต่ำ |
| `nrw_target_pct` | คอลัมน์ห่างเป้า, การจัดอันดับ DMA ที่ควรสำรวจ |
| `customer_profile` | อธิบายรูปแบบการใช้น้ำ (`RESIDENTIAL` / `DENSE_URBAN` / `COMMERCIAL` / `SUBURBAN`) |

**แก้ `mains_length_km` ผิด แล้ว ILI ของ DMA นั้นจะผิดทันที** จึงเป็นเหตุผลที่
การแก้ข้อมูลหลักต้องมี audit trail (ดู [ADR 0003](../planning/adr/0003-master-data-via-log.md))

### `dim_device` — เครื่องสูบ (SCD **Type 2**)

เป็น dimension เดียวที่เป็น Type 2

```sql
valid_from  TIMESTAMPTZ   -- เริ่มใช้เวอร์ชันนี้เมื่อไร
valid_to    TIMESTAMPTZ   -- 'infinity' ถ้ายังใช้อยู่
is_current  BOOLEAN
row_hash    TEXT          -- sha256 ของคุณสมบัติที่ติดตาม ตัด 32 ตัวแรก
```

มี unique index `(device_code) WHERE is_current` — หนึ่งเครื่องมีเวอร์ชันปัจจุบันได้ตัวเดียว

**คุณสมบัติที่ติดตาม** (เปลี่ยนแล้วสร้างเวอร์ชันใหม่) อยู่ใน
`etl/etl/jobs/dw/dimensions/load.py` → `TRACKED_ATTRS`

```
device_name, station_code, manufacturer, model, criticality,
rated_power_kw, rated_flow_m3h, rated_head_bar,
install_date, overhaul_date,
temp_warn_c, temp_alarm_c, vib_warn_mms, vib_alarm_mms,
current_warn_a, suction_min_bar
```

**ทำไมเครื่องสูบต้องเป็น Type 2 แต่ตัวอื่นไม่ต้อง**

เกณฑ์ alarm เก็บอยู่บน `dim_device` (`temp_alarm_c`, `vib_alarm_mms` …)
ซึ่งเป็นตัวตั้งของ `health_index` และ `is_anomaly` ใน `fact_pump_telemetry`

ถ้าวันนี้เปลี่ยนเกณฑ์ความสั่นจาก 7.1 เป็น 9.0 แล้วใช้ Type 1 (เขียนทับ)
ค่าที่คำนวณไว้เมื่อเดือนก่อนจะอธิบายไม่ได้ เพราะ dimension บอกว่าเกณฑ์คือ 9.0
แต่ fact คำนวณด้วย 7.1 คนที่มาตรวจย้อนหลังจะเห็นว่าตัวเลขขัดกันเองโดยไม่มีคำอธิบาย

Type 2 ทำให้ fact ในอดีตยังชี้ไปที่ `device_sk` ของเวอร์ชันที่ใช้ตอนนั้น
ตัวเลขจึงอธิบายได้เสมอ

ส่วน `dim_dma` ใช้ Type 1 เพราะการแก้ความยาวท่อมักเป็นการ**แก้ข้อมูลที่ผิด**
ไม่ใช่การเปลี่ยนความจริง (ท่อไม่ได้ยาวขึ้นเอง) จึงต้องการให้ค่าที่ถูกมีผลย้อนหลัง
ส่วนการแก้ที่เป็นการเปลี่ยนความจริง เช่นขยายเขต ให้ใช้ audit trail
ใน `raw.manual_master` ตอบว่าเปลี่ยนเมื่อไร

### `dim_customer_meter` — มาตรวัดน้ำผู้ใช้ (SCD Type 1)

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `accuracy_error_pct` | **ประเมินน้ำสูญเสียทางธุรกิจ (apparent loss)** — ติดลบเสมอ มาตรเก่าและมาตรเล็กอ่านค่าได้ต่ำกว่าจริง |
| `meter_size_mm` | มาตรเล็กที่น้ำไหลช้าคลาดเคลื่อนมากกว่า |
| `install_date` | อายุมาตร |

`mart.nrw_daily` ใช้ค่าเฉลี่ยของ `abs(accuracy_error_pct)` ใน DMA นั้น
ประเมินส่วนที่มาตรอ่านต่ำกว่าจริง **ไม่ได้ใช้ตัวเลขสมมติ**

### `dim_sample_point` — จุดเก็บตัวอย่างน้ำ (SCD Type 1)

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `point_type` | `OUTLET` (ที่สถานี) หรือ `FAR_POINT` (ปลาย DMA) |
| `distance_from_station_km` | อธิบายว่าทำไมคลอรีนที่ปลาย DMA ต่ำกว่าที่สถานี |

การมีสองจุดต่อ DMA ทำให้ตอบได้ว่าคลอรีนต่ำเพราะจ่ายน้อยที่ต้นทาง
หรือเพราะสลายตัวระหว่างทาง ซึ่งแก้ต่างกันคนละวิธี

### `dim_alarm` — รหัส alarm (SCD Type 1, seed)

29 รหัส ครอบทุกชนิดสินทรัพย์

| คอลัมน์ | ใช้ทำอะไร |
|---|---|
| `severity` | `NONE` / `INFO` / `WARNING` / `CRITICAL` |
| `category` | `MECHANICAL` / `ELECTRICAL` / `HYDRAULIC` / `WATER_QUALITY` / `LOSS` / `SENSOR` |
| `asset_kind` | ชนิดสินทรัพย์ที่ alarm นี้เกิดได้ |
| `is_downtime` | นับเป็นเวลาที่เครื่องหยุดหรือไม่ |
| `affects_service` | **กระทบผู้ใช้น้ำโดยตรงหรือไม่** |
| `recommended_action` | ข้อความที่แสดงบน dashboard |

`affects_service` เป็นคอลัมน์ที่มีค่าที่สุด เพราะเป็นตัวตัดสินว่า alarm นั้น
นับเข้า "ชั่วโมง-รายที่ผู้ใช้น้ำเดือดร้อน" หรือไม่ ซึ่งเป็นตัวชี้วัดที่ผู้บริหารดู

`is_downtime` กับ `affects_service` ต่างกัน — เครื่องสูบสำรองเสียเป็น downtime
แต่ไม่กระทบผู้ใช้น้ำเพราะยังมีเครื่องอื่นจ่ายน้ำ

### `dim_date` และ `dim_shift`

`dim_date` สร้างล่วงหน้า 2024-01-01 ถึง 2028-12-31 (1,827 แถว)
`date_sk` เป็น integer รูปแบบ `yyyymmdd` อ่านด้วยตาได้

`dim_shift` สามกะ A (06–14) B (14–22) C (22–06)
กะ C คาบเกี่ยวเที่ยงคืน ฟังก์ชัน `dw.shift_sk_at()` จัดการให้

---

## fact

### grain ของแต่ละ fact

grain คือ "หนึ่งแถวหมายถึงอะไร" ต้องชัดเจนก่อนออกแบบอย่างอื่น

| fact | หนึ่งแถว = | primary key |
|---|---|---|
| `fact_pump_telemetry` | ค่าวัดหนึ่งครั้งของเครื่องสูบหนึ่งเครื่อง | `(device_sk, event_ts, msg_id)` |
| `fact_dma_flow` | ค่าวัดหนึ่งครั้งที่มาตรวัดน้ำเข้า DMA หนึ่งแห่ง | `(dma_sk, event_ts, msg_id)` |
| `fact_water_quality` | ตัวอย่างน้ำหนึ่งตัวอย่างที่จุดหนึ่ง | `(point_sk, event_ts, msg_id)` |
| `fact_reservoir` | ค่าวัดหนึ่งครั้งของถังหนึ่งถัง | `(station_sk, event_ts, msg_id)` |
| `fact_meter_reading_hourly` | หนึ่งมาตรในหนึ่งชั่วโมง | `(meter_sk, hour_ts)` |
| `fact_dma_hourly` | หนึ่ง DMA ในหนึ่งชั่วโมง | `(dma_sk, hour_ts)` |
| `fact_energy_hourly` | หนึ่งเครื่องสูบในหนึ่งชั่วโมง | `(device_sk, hour_ts)` |
| `fact_alarm_episode` | หนึ่งช่วงที่ alarm เปิดจนเคลียร์ | `episode_id` |
| `fact_work_order` | หนึ่งใบสั่งงาน | `wo_number` |

`msg_id` อยู่ใน primary key ของ fact ระดับรายการ เพราะอุปกรณ์สองข้อความ
อาจมี timestamp เดียวกันได้ (นาฬิกาความละเอียดวินาที) ถ้าไม่มี `msg_id`
ข้อความที่สองจะทับข้อความแรกและข้อมูลหาย

### `dt_seconds` — คอลัมน์ที่สำคัญกว่าที่เห็น

`fact_pump_telemetry` และ `fact_dma_flow` มีคอลัมน์ `dt_seconds`
บอกว่าแถวนี้ "แทน" ระยะเวลาเท่าไรนับจากค่าวัดก่อนหน้า

จำเป็นสามเรื่อง

1. **แปลงอัตราเป็นปริมาณ** `flow_m3h × dt_seconds / 3600 = volume_m3`
   และ `power_kw × dt_seconds / 3600 = energy_kwh`
2. **รู้ว่าชั่วโมงหนึ่งมีข้อมูลครอบคลุมจริงกี่วินาที** → `fact_dma_hourly.covered_seconds`
3. **เป็นตัวหารของ KPI รายวัน** การปรับค่าของช่วงที่ไม่ครบวันให้เป็นอัตราต่อวัน

ข้อ 3 เคยเป็นบั๊ก: ตอนแรกหารด้วย "จำนวน bucket ชั่วโมง" ซึ่งนับ bucket ของชั่วโมง
ปัจจุบันที่มีข้อมูลแค่ 5 นาทีเป็น 1 เต็ม ทำให้ CARL และ ILI เพี้ยนไป 50 เท่า
แก้โดยหารด้วย `covered_seconds` จริง และมีเงื่อนไขว่าต้องมีข้อมูลอย่างน้อย
900 วินาทีถึงจะคิดอัตราต่อวัน น้อยกว่านั้นให้เป็น `NULL`

ค่า `dt_seconds` ถูก clamp ไว้ที่ `[0.5, 120]` วินาที
เพื่อไม่ให้ช่องว่างยาว ๆ (gateway หลุด) กลายเป็นปริมาณน้ำมหาศาลในแถวเดียว

### ค่าที่ ETL คำนวณเพิ่มใน `fact_pump_telemetry`

| คอลัมน์ | สูตร |
|---|---|
| `head_bar` | `discharge_bar − suction_bar` |
| `hydraulic_kw` | `head_bar × 10⁵ × (flow_m3h / 3600) / 1000` |
| `efficiency_pct` | `hydraulic_kw / power_kw × 100` (เพดาน 95%) |
| `specific_energy_kwh_m3` | `power_kw / flow_m3h` |
| `volume_m3` | `flow_m3h × dt_seconds / 3600` |
| `energy_kwh` | `power_kw × dt_seconds / 3600` |
| `temp_margin_c` | `temp_alarm_c − motor_temp_c` |
| `vib_margin_mms` | `vib_alarm_mms − vibration_mms` |
| `health_index` | ดู [03-formulas.md](03-formulas.md) |
| `is_anomaly` / `anomaly_reasons` | ดู [03-formulas.md](03-formulas.md) |

`specific_energy_kwh_m3` มีหน่วยลงตัวพอดี: kW หารด้วย m³/h ได้ kWh/m³
เป็น KPI หลักด้านพลังงานของการประปา

### `fact_alarm_episode` — accumulating snapshot

ต่างจาก fact อื่นเพราะ**แถวเดิมถูกแก้** เมื่อ alarm เคลียร์

```
ALARM_RAISED  → INSERT แถวใหม่ is_open = true, ended_at = null
ALARM_CLEARED → UPDATE แถวเดิม ใส่ ended_at, duration_seconds, is_open = false
```

มี unique index `(asset_code, alarm_sk) WHERE is_open`
สินทรัพย์หนึ่งชิ้นมี alarm รหัสเดียวกันเปิดอยู่ได้ครั้งเดียว

**กลไกปิดอัตโนมัติ มี 3 ชั้น** (ชั้นที่ 2 และ 3 เพิ่มเมื่อ 2026-11-28)

| ชั้น | เงื่อนไข | ปิดด้วยเวลาใด |
|---|---|---|
| `EXPIRE_EPISODES_SQL` | เครื่องสูบกลับมารายงาน และไม่มี alarm ใน 5 นาที และเปิดเกิน 15 นาที | ค่าวัดล่าสุดของเครื่อง |
| `EXPIRE_OTHER_EPISODES_SQL` | เงื่อนไขเดียวกัน แต่สำหรับ DMA และจุดเก็บตัวอย่างน้ำ | ค่าวัดล่าสุดของสินทรัพย์ |
| `EXPIRE_STALE_EPISODES_SQL` | เปิดเกิน `ALARM_EPISODE_MAX_OPEN_HOURS` (12 ชั่วโมง) | ค่าวัดล่าสุดที่มี ไม่ใช่ `now()` |

ชั้นที่ 2 มีเพราะเดิมเขียนครอบแค่ `asset_kind = 'PUMP'` ผลคือ episode ของ DMA
และจุดเก็บตัวอย่างน้ำไม่เคยถูกปิดเลย วัดเมื่อ 2026-11-28 พบ DMA ค้าง 13 ตัว
อายุสูงสุด 1,286 นาที และ SAMPLE_POINT 19 ตัว อายุสูงสุด 1,170 นาที

ชั้นที่ 3 มีเพราะสองชั้นแรกต้องเห็นข้อมูลใหม่ของสินทรัพย์ก่อนจึงปิดให้
อุปกรณ์ที่**เงียบหายไปตอนที่ยังเตือนอยู่**จึงไม่เข้าเงื่อนไขทั้งคู่ และค้างถาวร

**ทำไมปิดด้วยค่าวัดล่าสุด ไม่ใช่ `now()`** เพราะช่วงที่อุปกรณ์เงียบ ไม่มีหลักฐาน
ว่า alarm ยังอยู่หรือหายไปแล้ว การใช้ `now()` จะนับเวลาเงียบเป็นเวลาที่ผู้ใช้น้ำเดือดร้อน
และ `downtime_minutes` ของ episode ที่เปิดอยู่จะโตขึ้นเองทุกวินาที

เป็นตัวช่วย ไม่ใช่สิ่งที่ควรพึ่ง ผู้ส่งต้องส่ง `ALARM_CLEARED` ให้ครบ

**`peak_*` และ `sample_count` คิดแบบเพิ่มทีละช่วง** คอลัมน์ `enriched_through`
บอกว่าคิดถึง `event_ts` ใดแล้ว รอบถัดไปสแกนแค่ช่วงหลังจากนั้น
(`max` กับ `count` รวมย้อนหลังได้) เดิมคิดใหม่ทั้ง episode ทุก 60 วินาที
ต้นทุนจึงโตตามอายุของ episode — วัดได้ 26 ms ตอนมี 4 episode เทียบกับ job
24,626 ms ตอนมี 148 episode

**ข้อจำกัดที่ตามมา** ข้อมูลที่มาช้าและมี `event_ts` ก่อน `enriched_through`
จะไม่ถูกนับเข้า `peak_*` และ `sample_count` ของ episode นั้น
ถ้าต้องการคิดใหม่ทั้งหมด ตั้ง `enriched_through = NULL` ของแถวนั้น
เหตุผลเต็มอยู่ใน [migration 018](../../etl/sql/018_alarm_episode_enrich.sql)

### `fact_dma_hourly` — water balance

fact ที่ซับซ้อนที่สุด เพราะรวมข้อมูลจากสี่แหล่ง

| ด้าน | คอลัมน์ | มาจาก |
|---|---|---|
| น้ำเข้า DMA | `system_input_m3` | `fact_dma_flow` (ผลรวม `volume_m3`) |
| น้ำจำหน่าย | `billed_m3` | `stg.dma_billing` |
| น้ำที่ใช้ถูกต้องแต่ไม่เก็บเงิน | `unbilled_authorized_m3` | `stg.dma_billing` |
| น้ำที่มาตร AMI วัดได้ | `ami_metered_m3` | `fact_meter_reading_hourly` |
| พลังงาน | `energy_kwh` | `fact_energy_hourly` |
| แรงดัน | `avg/min_pressure_bar`, `pressure_ok_samples` | `fact_dma_flow` |
| เวลาที่มีข้อมูลจริง | `covered_seconds` | ผลรวม `dt_seconds` |

สร้างทับย้อนหลัง 4 ชั่วโมงทุกรอบ เพราะข้อมูล billing และข้อมูลมาตรวัดน้ำผู้ใช้
มาช้ากว่าข้อมูลมาตรวัดน้ำเข้า DMA เสมอ ถ้าเขียนต่อท้ายครั้งเดียวจะได้ water balance
ที่ด้านน้ำเข้าครบแต่ด้านน้ำจำหน่ายยังไม่มา ซึ่งทำให้ NRW อ่านสูงเกินจริง

`ami_metered_m3` เก็บไว้เทียบ ไม่ได้ใช้เป็นตัวตั้งของ water balance
เพราะมาตร AMI เป็นกลุ่มตัวอย่าง ไม่ใช่ประชากรทั้ง DMA การนำมาคูณขยาย
จะเป็นการเดา ตัวตั้งจริงคือ `billed_m3` จากระบบ billing
