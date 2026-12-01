# 01 · ห้าชั้นข้อมูล

## ภาพรวม

| ชั้น | หน้าที่ | เขียนโดย | อ่านโดย | schema-on |
|---|---|---|---|---|
| `raw` | รับข้อมูลตามดิบ ไม่ตัดสินอะไร | Node-RED | job `stage_*` | read |
| `stg` | แปลงชนิด ตัดข้อมูลซ้ำ ติด flag คุณภาพ | job `stage_*` | job `load_*` | write |
| `dw` | ความจริงที่เป็นกลาง star schema | job `load_*` | job `build_*`, Grafana (ผ่าน view) | write |
| `mart` | ตอบคำถามเฉพาะเรื่อง | job `build_*` | Grafana, Node-RED | write |
| `ops` | ควบคุมและสังเกตการณ์ pipeline | ทุก job | job ทุกตัว, dashboard 05 | write |

---

## `raw` — ชั้นรับข้อมูลดิบ

**เขียนต่อท้ายเท่านั้น** ไม่มีการ `UPDATE` และไม่มีการ `DELETE` ยกเว้น retention policy

ทุกตารางมีโครงเหมือนกัน

```sql
raw_id     BIGSERIAL     -- ให้ stg ชี้กลับมาได้
ingest_ts  TIMESTAMPTZ   -- เวลาที่ "รับ" ไม่ใช่เวลาที่ "เกิด"
topic      TEXT          -- ร่องรอยว่ามาจากไหน
payload    JSONB         -- ทั้งก้อน ไม่แกะ
```

`ingest_ts` ต้องเป็นเวลาที่รับข้อความ ไม่ใช่เวลาในข้อความ
เพราะ `transform/quality.py` ใช้ส่วนต่างของสองค่านี้คำนวณ `lag_seconds`
และตัดสินว่าข้อมูลมาช้าหรือไม่ ถ้าใส่เวลาจาก payload ความหน่วงจะเป็นศูนย์เสมอ
และจะมองไม่เห็นเลยว่าข้อมูลมาช้า

### ตาราง

| ตาราง | สายข้อมูล | hypertable | retention |
|---|---|---|---|
| `raw.pump_telemetry` | เครื่องสูบ (มี `source`) | 1 วัน/chunk | 7 วัน |
| `raw.dma_flow` | มาตรวัดน้ำทางเข้า DMA | 1 วัน | 7 วัน |
| `raw.reservoir` | ถังเก็บน้ำใส | 1 วัน | 7 วัน |
| `raw.device_event` | เหตุการณ์และ alarm ทุกชนิดสินทรัพย์ | 7 วัน | 30 วัน |
| `raw.water_quality` | คลอรีน ความขุ่น pH conductivity | 7 วัน | 30 วัน |
| `raw.ami_reading` | มาตรวัดน้ำผู้ใช้ | 7 วัน | 90 วัน |
| `raw.dma_billing` | ปริมาณน้ำจำหน่าย | 30 วัน | — |
| `raw.work_order` | ใบสั่งงานซ่อม | 30 วัน | — |
| `raw.asset_master` | ข้อมูลหลักจากระบบทะเบียน (ไม่ใช่ hypertable) | — | — |
| `raw.manual_master` | คำขอแก้ข้อมูลหลักที่ผู้กรอก | — | — |

`raw.asset_master` ไม่เป็น hypertable เพราะเป็น feed ที่เปลี่ยนช้า
และ simulator ส่งเฉพาะเมื่อเนื้อหาเปลี่ยน ปกติจึงมีไม่กี่แถว

`raw.manual_master` เป็น append-only log ที่ผู้กรอกผ่านฟอร์ม ไม่ใช่ข้อมูลวัด
รายละเอียดอยู่ใน [ADR 0003](../planning/adr/0003-master-data-via-log.md)

### payload ที่ parse ไม่ได้ ก็เก็บ

ถ้า payload ไม่ใช่ JSON object Node-RED จะห่อเป็น

```json
{ "_unparsed": "<ข้อความเดิม>", "_topic": "<topic>" }
```

แล้วเขียนลงตามปกติ ETL จะปฏิเสธและส่งเข้า `ops.dead_letter` เอง
**ไม่ทิ้งที่ชั้นรับข้อมูล** เพราะการทิ้งตรงนั้นทำให้ไม่มีร่องรอยว่าเคยมีข้อความนี้

---

## `stg` — ชั้นเตรียมข้อมูล

จุดเดียวที่ JSON ไร้ชนิดกลายเป็นคอลัมน์ที่มีชนิดชัดเจน

ทุกตารางมีคอลัมน์ชุดเดียวกันต่อท้าย

```sql
raw_id       BIGINT        -- สืบย้อนกลับไป raw
lag_seconds  DOUBLE        -- ingest_ts - event_ts
is_late      BOOLEAN       -- lag เกินเกณฑ์
dq_flags     TEXT[]        -- รายการข้อบกพร่องที่พบ
dq_score     DOUBLE        -- 1.0 ลบด้วยโทษของแต่ละ flag
is_valid     BOOLEAN       -- ค่าวัดหลักเหลือรอดอย่างน้อยหนึ่งตัวหรือไม่
loaded_at    TIMESTAMPTZ   -- ใช้เป็น watermark ของ job ชั้นถัดไป
```

ตัดข้อมูลซ้ำด้วย primary key `(msg_id, event_ts)` และ `ON CONFLICT DO NOTHING`
gateway ที่ส่งข้อความเดิมซ้ำจึงไม่ทำให้มีแถวซ้ำ

**ทำไม watermark ของชั้นถัดไปใช้ `loaded_at` ไม่ใช่ `event_ts`**
ข้อความที่มาช้าจะมี `event_ts` เก่าแต่ `loaded_at` ใหม่
ถ้า job ชั้นถัดไปเลือกแถวด้วย `event_ts` ข้อความที่มาช้าจะถูกข้ามไปตลอดกาล

### ตาราง

| ตาราง | primary key | retention |
|---|---|---|
| `stg.pump_telemetry` | `(msg_id, event_ts)` | 14 วัน |
| `stg.dma_flow` | `(msg_id, event_ts)` | 14 วัน |
| `stg.reservoir` | `(msg_id, event_ts)` | 14 วัน |
| `stg.water_quality` | `(msg_id, event_ts)` | 60 วัน |
| `stg.ami_reading` | `(msg_id, event_ts)` | 90 วัน |
| `stg.dma_billing` | `billing_id` | — |
| `stg.device_event` | `event_id` | — |
| `stg.work_order` | `wo_number` (upsert) | — |

`stg.work_order` เป็นตารางเดียวที่ `ON CONFLICT DO UPDATE` ไม่ใช่ `DO NOTHING`
เพราะใบสั่งงานถูกส่งหลายครั้งตามสถานะที่เปลี่ยน
`OPEN` → `IN_PROGRESS` → `CLOSED` แต่ละครั้งเติมข้อมูลเพิ่ม

มี continuous aggregate หนึ่งตัวที่ชั้นนี้: `stg.cagg_ingest_lag_1m`
สำหรับมอนิเตอร์ความหน่วงของ pipeline

---

## `dw` — data warehouse

star schema รายละเอียดอยู่ใน [../datawarehouse/01-star-schema.md](../datawarehouse/01-star-schema.md)

### dimension (9 ตาราง)

| ตาราง | ชนิด SCD | จำนวนแถวที่ 100 DMA |
|---|---|---|
| `dim_service_area` | Type 1 | 6 |
| `dim_dma` | Type 1 | 100 |
| `dim_station` | Type 1 | 100 |
| `dim_device` | **Type 2** | 300 (ที่ `is_current`) |
| `dim_customer_meter` | Type 1 | 4,000 |
| `dim_sample_point` | Type 1 | 200 |
| `dim_alarm` | Type 1 (seed) | 29 |
| `dim_date` | Type 1 (seed) | 1,827 |
| `dim_shift` | Type 1 (seed) | 3 |

### fact (8 ตาราง)

| ตาราง | grain | ชนิด fact |
|---|---|---|
| `fact_pump_telemetry` | หนึ่งค่าวัดต่อเครื่องสูบ | transaction |
| `fact_dma_flow` | หนึ่งค่าวัดต่อ DMA | transaction |
| `fact_water_quality` | หนึ่งตัวอย่างต่อจุดเก็บ | transaction |
| `fact_reservoir` | หนึ่งค่าวัดต่อถัง | transaction |
| `fact_meter_reading_hourly` | หนึ่งมาตรต่อชั่วโมง | periodic snapshot |
| `fact_dma_hourly` | หนึ่ง DMA ต่อชั่วโมง (water balance) | periodic snapshot |
| `fact_energy_hourly` | หนึ่งเครื่องสูบต่อชั่วโมง | periodic snapshot |
| `fact_alarm_episode` | หนึ่งช่วง alarm | **accumulating snapshot** |
| `fact_work_order` | หนึ่งใบสั่งงาน | accumulating snapshot |

### ตารางอ้างอิงและ view

| ชื่อ | หน้าที่ |
|---|---|
| `dw.ref_quality_limit` | เกณฑ์คุณภาพน้ำ แก้ที่เดียวแล้วทั้ง fact และ dashboard เปลี่ยนตาม |
| `dw.v_asset_lookup` | map รหัสสินทรัพย์ทุกชนิดกลับไปหา DMA และเขตจ่ายน้ำ |

`v_asset_lookup` มีอยู่เพราะ alarm เกิดได้กับห้าชนิดสินทรัพย์
(เครื่องสูบ, DMA, ถังเก็บน้ำ, จุดเก็บตัวอย่าง, มาตรวัดน้ำผู้ใช้) ที่มีรหัสคนละรูปแบบ
แต่ต้อง map กลับไปหา DMA เดียวกัน ถ้าไม่มี view นี้ job ที่สร้าง fact
ต้องเขียน `CASE` ซ้ำกันสามที่

### continuous aggregate (6 ตัว)

| ชื่อ | bucket | รอบ refresh | ใช้ที่ |
|---|---|---|---|
| `dw.cagg_pump_1m` | 1 นาที | 1 นาที | dashboard 04 |
| `dw.cagg_pump_1h` | 1 ชั่วโมง | 10 นาที | dashboard 04 |
| `dw.cagg_dma_flow_1m` | 1 นาที | 1 นาที | dashboard 01 |
| `dw.cagg_dma_flow_1h` | 1 ชั่วโมง | 10 นาที | dashboard 02 (MNF) |
| `dw.cagg_quality_1h` | 1 ชั่วโมง | 10 นาที | dashboard 03 |
| `stg.cagg_ingest_lag_1m` | 1 นาที | 1 นาที | dashboard 05 |
| `stg.cagg_pump_dq_5m` | 5 นาที | 5 นาที | `mart.dq_daily` |
| `raw.cagg_pump_landed_5m` | 5 นาที | 5 นาที | `mart.dq_daily` |
| `dw.cagg_pump_rows_5m` | 5 นาที | 5 นาที | `mart.dq_daily` |

ตัวที่ bucket เป็นรายนาทีและราย 5 นาทีเปิด **real-time aggregation** ไว้
การ query จึงอ่าน bucket ที่ materialise แล้วบวกกับช่วงท้ายที่ยังไม่ materialise
ดังนั้น dashboard เห็นข้อมูลนาทีล่าสุดเสมอ

**ตัวที่ bucket เป็นรายชั่วโมง (`cagg_pump_1h`, `cagg_dma_flow_1h`, `cagg_quality_1h`)
ไม่ได้เปิด** โดยตั้งใจ เพราะการเปิดจะทำให้ทุก query ต้องสแกนข้อมูลดิบของชั่วโมงที่ยังไม่ปิด
ซึ่งที่ 100 DMA คือหลายแสนแถว วัดได้ 4.6–5.1 วินาทีต่อครั้ง
ข้อแลกเปลี่ยนคือกราฟรายชั่วโมงตามหลังของจริงได้ถึงราวหนึ่งชั่วโมง

**ขนาดของ cagg มีผลต่อความเร็วมาก** `dw.cagg_pump_1m` เก็บ partial ของ aggregate
ราว 20 ตัวต่อแถว การสแกนเพื่อเอาคอลัมน์เดียวจึงอ่านข้อมูลทั้งแถว
วัดได้ 10.6 วินาทีสำหรับ 79,559 แถว ขณะที่ `dw.cagg_pump_rows_5m` ที่มีคอลัมน์เดียว
ใช้เวลาระดับสิบมิลลิวินาที — ถ้าต้องการตัวเลขเดียว ให้ทำ cagg แคบของตัวเอง

**ห้ามเรียก `refresh_continuous_aggregate` เองในขณะที่ policy ทำงานอยู่**
จะได้ `LockNotAvailable: could not refresh continuous aggregate due to a concurrent refresh`
เคยมี job `refresh_caggs` ทำแบบนี้แล้วล้มเป็นระยะโดยไม่ได้ประโยชน์
เพราะ policy กับ real-time aggregation ครอบให้อยู่แล้ว job นั้นถูกถอดออก

---

## `mart` — data mart

ทุกตารางสร้างทับใหม่ทั้งช่วง (`MART_LOOKBACK_DAYS` ค่าเริ่มต้น 7 วัน)
ไม่ใช่เขียนต่อท้าย เพื่อให้ข้อมูลที่มาช้าและ dimension ที่ถูกแก้ไขไปถึง dashboard เสมอ

| ตาราง | ตอบคำถามว่า | grain |
|---|---|---|
| `nrw_daily` | น้ำที่ผลิตไปหายไปไหน | วัน × DMA |
| `service_level_daily` | ผู้ใช้น้ำได้รับบริการตามเกณฑ์หรือไม่ | วัน × DMA |
| `water_quality_daily` | น้ำที่จ่ายปลอดภัยหรือไม่ | วัน × จุดเก็บตัวอย่าง |
| `device_health_daily` | เครื่องสูบสุขภาพเป็นอย่างไร | วัน × เครื่องสูบ |
| `energy_performance_daily` | ใช้ไฟคุ้มค่าหรือไม่ | วัน × เครื่องสูบ |
| `alarm_pareto` | alarm ตัวไหนกินเวลามากที่สุด | หน้าต่าง × เขต × alarm |
| `reliability_monthly` | MTBF / MTTR | เดือน × เครื่องสูบ |
| `leakage_candidates` | ควรส่งทีมสำรวจท่อรั่ว DMA ไหนก่อน | DMA (ค่าล่าสุด) |
| `maintenance_priority` | ควรเข้าเครื่องสูบตัวไหนก่อน | เครื่องสูบ (ค่าล่าสุด) |
| `customer_meter_insight` | บ้านไหนน่าจะมีท่อรั่วในบ้าน | มาตร (7 วันล่าสุด) |
| `dq_daily` | ข้อมูลเชื่อถือได้แค่ไหน | วัน |

สองตารางท้าย (`leakage_candidates`, `maintenance_priority`) เก็บเฉพาะค่าล่าสุด
ไม่เก็บประวัติ เพราะเป็นรายการงานที่ต้องทำ ไม่ใช่ข้อเท็จจริงทางประวัติศาสตร์
ถ้าต้องการประวัติให้ดูที่ `device_health_daily` และ `nrw_daily`

### view สำหรับเสิร์ฟข้อมูลเรียลไทม์ (14 ตัว)

mart เป็นตารางที่สร้างทุก 5 นาที จึงไม่เหมาะกับหน้าควบคุมที่ต้องเห็นสด ๆ
view กลุ่มนี้คำนวณใหม่ทุกครั้งที่ query

| view | ให้อะไร |
|---|---|
| `v_dma_live` | สถานะปัจจุบันของแต่ละ DMA รวมถังน้ำและคุณภาพน้ำ |
| `v_pump_live` | สถานะปัจจุบันของแต่ละเครื่องสูบ |
| `v_area_live_kpi` | สรุประดับเขตจ่ายน้ำ |
| `v_alarm_active` | alarm ที่ยังไม่เคลียร์ ทุกชนิดสินทรัพย์ |
| `v_anomaly_recent` | ความผิดปกติ 24 ชั่วโมงล่าสุด |
| `v_dma_trend_1m` / `_1h` | แนวโน้มของ DMA (จาก cagg + ชื่อที่อ่านง่าย) |
| `v_pump_trend_1m` / `_1h` | แนวโน้มของเครื่องสูบ |
| `v_quality_trend_1h` | แนวโน้มคุณภาพน้ำ |
| `v_pipeline_health` | จำนวนแถวแต่ละชั้น backlog ความหน่วง |
| `v_etl_job_status` | สถานะล่าสุดของทุก job |
| `v_service_area_admin` / `v_dma_admin` | สำหรับฟอร์มข้อมูลหลัก พร้อมจำนวนของที่อ้างอิงถึง |
| `v_manual_master_log` / `v_manual_master_override` | ประวัติและรายการที่ผู้กรอกยึดค่าไว้ |

`v_dma_live` และ `v_pump_live` ใช้ `LEFT JOIN LATERAL ... ORDER BY event_ts DESC LIMIT 1`
เริ่มจาก dimension ไม่ใช่จาก fact เพื่อให้สินทรัพย์ที่ **ไม่ส่งข้อมูล** ยังปรากฏ
พร้อมสถานะ `OFFLINE` ถ้าเริ่มจาก fact อุปกรณ์ที่เงียบจะหายไปจากหน้าจอ
ซึ่งเป็นกรณีที่ต้องเห็นมากที่สุด

---

## `ops` — ชั้นควบคุม

| ตาราง | เก็บอะไร |
|---|---|
| `ops.watermark` | ตำแหน่งที่แต่ละ job อ่านถึง (`job_name` → `last_value`) |
| `ops.etl_run` | ทุกการรัน: สถานะ เวลา จำนวนแถว error metrics |
| `ops.dq_result` | ผลตรวจคุณภาพข้อมูลระดับตาราง |
| `ops.dead_letter` | แถวที่ส่งต่อไปชั้นถัดไปไม่ได้ พร้อมเหตุผลและ payload |
| `ops.manual_master_result` | ผลการนำคำขอจากฟอร์มไปใช้ |

`ops.etl_run` เป็นตารางที่มีแถวมากที่สุดในชั้นนี้ 22 job ที่รันทุก 10–300 วินาที
สร้างราว 10,000 แถวต่อวัน ยังไม่มี retention ควรเพิ่มเมื่อเริ่มโต
(อยู่ใน [งานค้าง](../planning/06-backlog.md))

`ops.watermark` ใช้ `GREATEST(last_value, EXCLUDED.last_value)` ตอน upsert
watermark จึงไม่ถอยหลัง แม้ job รันเหลื่อมกันแล้วจบไม่เรียงลำดับ
