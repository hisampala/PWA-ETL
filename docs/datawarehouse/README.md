# data warehouse และ data mart ของระบบประปา

> **อ่านง่ายกว่านี้**: เอกสารชุดนี้เป็นเอกสารทางเทคนิคสำหรับทีมพัฒนาและทีมข้อมูล
> ถ้าต้องการรู้ว่าระบบตอบคำถามอะไรได้และตัวเลขไหนเชื่อถือได้ อ่าน [../README.md](../README.md)


เอกสารชุดนี้ดูแล **ครึ่งหลังของเส้นทางข้อมูล** คือ schema `dw` และ `mart`
ตั้งแต่แถวที่สะอาดแล้วถูกส่งต่อไป star schema จนถึงตัวเลขที่ dashboard อ่าน

ครึ่งแรก (`raw` และ `stg`) อยู่ที่ [`../datalake/`](../datalake/README.md)

## สารบัญ

| ไฟล์ | เนื้อหา |
|---|---|
| [01-star-schema.md](01-star-schema.md) | dimension, fact, grain และ SCD Type 2 |
| [02-marts.md](02-marts.md) | data mart ทุกตัว: grain, job ที่สร้าง, ใครใช้, ข้อควรระวัง |
| [03-formulas.md](03-formulas.md) | สูตรทั้งหมด: water balance, UARL, ILI, MNF, พลังงาน, health index |
| [04-timescale-retention.md](04-timescale-retention.md) | hypertable, chunk, continuous aggregate, การบีบอัด, อายุข้อมูล |
| [05-querying.md](05-querying.md) | วิธี query ให้ได้คำตอบที่ถูก และกับดักที่เจอบ่อย |

**ที่มาของตัวเลขทุกค่า** (ค่าไหนมาจากมาตรฐานสากล ค่าไหนเราตั้งเอง)
อยู่ที่ [`../references/`](../references/README.md) เป็นเอกสารแยกชุด
เอกสารชุดนี้บอกว่า *คำนวณอย่างไร* ชุดนั้นบอกว่า *ทำไมใช้ค่านี้*

---

## เส้นแบ่งระหว่าง lake กับ warehouse

```
raw   ──► stg   ──►   dw   ──►  mart
└── data lake ──┘   └── data warehouse ──┘
    (เอกสารอีกชุด)      (เอกสารชุดนี้)
```

| | `stg` (lake) | `dw` (warehouse) |
|---|---|---|
| รูปร่างข้อมูล | ตามที่อุปกรณ์ส่งมา | รูปร่างที่เราเลือกเองเพื่อตอบคำถาม |
| คีย์ | รหัสอุปกรณ์เป็นข้อความ | surrogate key เป็นตัวเลข (`device_sk`) |
| ประวัติ | ไม่มี เขียนทับได้ | `dim_device` เก็บทุกเวอร์ชัน (SCD2) |
| อายุข้อมูล | 14–90 วัน | 365–1,825 วัน |
| ใครอ่าน | job ของ ETL เท่านั้น | mart, Grafana, Node-RED, คนเขียน SQL |

**กฎที่ตามมาจากเส้นแบ่งนี้**: dashboard และคนนอกทีมข้อมูล **ไม่ต้องอ่าน `stg`**
ถ้าตัวเลขที่ต้องการยังไม่มีใน `dw` หรือ `mart` คำตอบคือเพิ่ม fact หรือ mart
ไม่ใช่ให้ dashboard ไปอ่าน `stg` เอง

## ทำไมแยก `dw` กับ `mart`

`dw` คือ **ความจริงที่เป็นกลาง** ไม่ผูกกับคำถามใด
`fact_pump_telemetry` บอกว่าเครื่องสูบตัวนี้ตอนนี้กินไฟเท่าไร สั่นเท่าไร จบ

`mart` คือ **คำตอบของคำถามเฉพาะเรื่อง** เช่น "DMA ไหนควรส่งทีมสำรวจก่อน"
ซึ่งต้องเอา fact หลายตัวมารวมกันแล้วตัดสินใจด้วยเกณฑ์ที่เราตั้งเอง

ผลของการแยก

- เพิ่มคำถามใหม่ได้โดยไม่แก้ `dw` → ไม่มีความเสี่ยงกับข้อมูลย้อนหลัง
- `mart` **ลบแล้วสร้างใหม่ได้ทั้งหมด** ด้วย `make rebuild-marts` เพราะเป็นผลคำนวณ
  ส่วน `dw` ลบไม่ได้ เพราะเป็นข้อมูลต้นทางเพียงชุดเดียวที่เหลือหลัง `raw` หมดอายุ
- เกณฑ์ที่เปลี่ยนความหมายของตัวเลข (เช่น ขอบ ILI) อยู่ใน `mart` ที่เดียว
  แก้แล้วสร้างใหม่ ไม่ต้องแก้ข้อมูลย้อนหลัง

## ตัวเลขของ warehouse

วัดจากฐานข้อมูลจริงเมื่อ 2026-11-28 (ขนาดฐานข้อมูลรวม 8,326 MB จากข้อมูล 1.1 วัน
หลังเปิดการบีบอัดชั้น `raw`/`stg` ซึ่งคืนพื้นที่ได้ 3.7 GB)

| | จำนวน |
|---|---|
| dimension | 9 ตาราง |
| fact | 9 ตาราง |
| ตารางอ้างอิง (`dw.ref_quality_limit`) | 1 ตาราง |
| data mart | 11 ตาราง |
| continuous aggregate ใน `dw` | 9 |
| view ใน `mart` | 16 |
| hypertable ใน `dw` | 7 |
| job ที่เขียนลง `dw` | 9 |
| job ที่เขียนลง `mart` | 4 |

ขนาดบนดิสก์ของ fact ที่โตเร็วที่สุด

| ตาราง | ขนาด | อัตราการโต |
|---|---|---|
| `dw.fact_pump_telemetry` | 2,367 MB | 2,095 MB/วัน |
| `dw.fact_dma_flow` | 571 MB | 505 MB/วัน |
| `dw.fact_reservoir` | 107 MB | 95 MB/วัน |
| `dw.fact_water_quality` | 34 MB | 30 MB/วัน |

ยังไม่มี chunk ของ `dw` ไหนถูกบีบอัด เพราะ policy ตั้งไว้ที่ 3 วัน
และระบบเพิ่งเดินมา 1.1 วัน ตัวเลขข้างบนจึงเป็นขนาดก่อนบีบอัดทั้งหมด

ดูค่าล่าสุดด้วย `make tables` และ `make chunks`

## job ที่เติมข้อมูลเข้า warehouse

ลำดับใน [`etl/etl/jobs/__init__.py`](../../etl/etl/jobs/__init__.py) คือลำดับที่ข้อมูลไหลจริง
ตารางเวลาอยู่ใน [`etl/etl/orchestration/scheduler.py`](../../etl/etl/orchestration/scheduler.py)

| job | เขียนลง | ทุกกี่วินาที |
|---|---|---|
| `load_dimensions` | dimension ทุกตัว | 30 |
| `register_unknown_devices` | `dim_device` | 300 |
| `load_fact_pump_telemetry` | `fact_pump_telemetry` | 10 |
| `load_fact_dma_flow` | `fact_dma_flow` | 10 |
| `load_fact_reservoir` | `fact_reservoir` | 30 |
| `load_fact_water_quality` | `fact_water_quality` | 60 |
| `load_fact_meter_readings` | `fact_meter_reading_hourly` | 60 |
| `load_alarm_episodes` | `fact_alarm_episode` | 60 |
| `load_work_orders` | `fact_work_order` | 120 |
| `load_hourly_facts` | `fact_dma_hourly`, `fact_energy_hourly` | 120 |
| `build_core_marts` | mart 8 ตัว | 300 |
| `build_leakage_candidates` | `mart.leakage_candidates` | 300 |
| `build_maintenance_priority` | `mart.maintenance_priority` | 300 |
| `run_quality_checks` | `mart.dq_daily` | 180 (สร้าง `dq_daily` ใหม่ทุก 900) |

ค่าทุกตัวเปลี่ยนได้ด้วย environment variable (`SCHED_*`) ไม่ต้องแก้โค้ด

## สามกฎที่ warehouse ยึด

### 1. ทุก job เขียนซ้ำได้ (idempotent)

ทุกตารางมี natural key และทุก `INSERT` ลงท้ายด้วย `ON CONFLICT ... DO UPDATE`
รัน job เดิมซ้ำบนช่วงเวลาเดิมจึงได้ผลเดิม ไม่เพิ่มแถวซ้ำ

ผลที่ใช้ได้จริง: container restart กลางทางได้ และ `make rebuild-marts` ปลอดภัยทุกเมื่อ

### 2. ประวัติของสิ่งที่เปลี่ยนได้ ต้องเก็บไว้

`dim_device` เป็น SCD Type 2 เพราะเกณฑ์ alarm และพิกัดเครื่องเปลี่ยนได้
ถ้าเขียนทับ ตัวเลขย้อนหลังจะอธิบายไม่ได้ว่าตอนนั้นใช้เกณฑ์อะไร

dimension อื่นเป็น Type 1 (เขียนทับ) เพราะเปลี่ยนไม่บ่อย
และเมื่อเปลี่ยนก็ถือว่าค่าใหม่ถูกต้องย้อนหลังด้วย เช่น แก้ชื่อ DMA ที่พิมพ์ผิด

รายละเอียดอยู่ใน [01-star-schema.md](01-star-schema.md)

### 3. "ไม่รู้" ต่างจาก "ไม่ผ่าน"

ค่าที่เซ็นเซอร์ไม่ส่งมา ได้ `NULL` ไม่ใช่ `0` และไม่ใช่ `false`
ตัวนับทุกตัวใน mart จึงมาคู่กับจำนวนตัวอย่าง เช่น `compliance_pct` ต้องอ่านพร้อม `sample_count`

**กับดักที่เจอบ่อยที่สุดในระบบนี้** คือการอ่านเปอร์เซ็นต์ที่คำนวณจากตัวอย่าง 2 ตัว
ว่าเท่ากับเปอร์เซ็นต์ที่คำนวณจากตัวอย่าง 2,000 ตัว ดู [05-querying.md](05-querying.md)

## ใครอ่านอะไร

| คน | เริ่มที่ |
|---|---|
| ผู้บริหาร | [../README.md](../README.md) ไม่ต้องอ่านชุดนี้ |
| คนทำ dashboard | [02-marts.md](02-marts.md) แล้ว [05-querying.md](05-querying.md) |
| คนแก้สูตร | [03-formulas.md](03-formulas.md) คู่กับ [../references/](../references/README.md) |
| คนเพิ่ม fact หรือ dimension | [01-star-schema.md](01-star-schema.md) |
| คนดูแลขนาดฐานข้อมูล | [04-timescale-retention.md](04-timescale-retention.md) |
| คนตรวจว่าตัวเลขเชื่อได้ไหม | [../datalake/03-data-quality.md](../datalake/03-data-quality.md) |

## เมื่อแก้โค้ด ต้องแก้เอกสารนี้ด้วย

เอกสารชุดนี้อ้างชื่อตาราง ชื่อคอลัมน์ และเลขบรรทัดของโค้ดจริง
ถ้าแก้ structure ของ `dw` หรือ `mart` แล้วไม่แก้เอกสาร เอกสารจะกลายเป็นข้อมูลผิด
ซึ่งแย่กว่าไม่มีเอกสาร

สิ่งที่ต้องเปลี่ยนพร้อมกันเสมอ

1. SQL หรือ Python ที่แก้
2. ไฟล์ในโฟลเดอร์นี้ที่อ้างถึงค่านั้น
3. ตารางค่าใน [`../references/README.md`](../references/README.md) ถ้าเป็นการเปลี่ยนเกณฑ์
4. `make rebuild-marts` ถ้าการแก้มีผลกับตัวเลขย้อนหลัง
