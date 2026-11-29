# Water Utility ETL/ELT — ระบบข้อมูลการประปา

Pipeline ข้อมูลครบวงจรของระบบ **ประปา** ตั้งแต่สถานีสูบจ่ายไปจนถึงมาตรวัดน้ำหน้าบ้านผู้ใช้น้ำ
จำลองสัญญาณจากหน้างานส่งผ่าน MQTT เข้า Node-RED ลง TimescaleDB แล้วให้ **Python ETL**
แปลงขึ้นเป็น **data warehouse (star schema)** และ **data mart** พร้อม dashboard เรียลไทม์บน Grafana

สิ่งที่ระบบนี้ตอบได้:

- **น้ำที่ผลิตไปหายไปไหน** — water balance (สมดุลน้ำ) ตามมาตรฐาน IWA, NRW %, ILI, Minimum Night Flow
- **ควรส่งทีมสำรวจหาท่อรั่ว DMA ไหนก่อน** และถ้าซ่อมแล้วจะคุ้มเท่าไรต่อปี
- **ผู้ใช้น้ำได้รับบริการตามเกณฑ์หรือไม่** — แรงดัน ความต่อเนื่อง ชั่วโมง-รายที่น้ำไม่ไหล (จำนวนรายที่ได้รับผลกระทบ × ชั่วโมงที่ขาดน้ำ)
- **น้ำที่จ่ายออกไปปลอดภัยหรือไม่** — คลอรีนคงเหลือ ความขุ่น pH เทียบเกณฑ์น้ำประปาดื่มได้
- **ควรเข้าซ่อมเครื่องสูบตัวไหนก่อน** และอีกกี่วันจะถึงเกณฑ์ที่ต้องซ่อม
- **ข้อมูลที่ใช้ตัดสินใจเชื่อถือได้แค่ไหน** — ชั้นตรวจคุณภาพข้อมูล 5 มิติ

```
  simulator (Node.js)        2 เขตจ่ายน้ำ / 4 DMA / 4 สถานีสูบจ่าย / 12 เครื่องสูบ
   │                         160 มาตร AMI / 8 จุดเก็บตัวอย่างน้ำ
   │                         น้ำรั่วตามแรงดัน · ท่อเมนแตก · คุณภาพน้ำ · ข้อมูลสกปรก
   │ MQTT
   ▼
  mqtt5 (Mosquitto)
   │
   ▼
  node-red                   รับ MQTT 9 สาย เขียนลง schema raw ตามดิบ ไม่ transform
   │                         + form กรอกข้อมูลหลัก (เขตจ่ายน้ำ / DMA) เขียนลง raw.manual_master
   │
   ▼
  timescaledb ──────────────────────────────────────────────────────────────┐
   │  raw   ชั้นรับข้อมูลดิบ (JSONB, hypertable)                             │
   │  stg   แปลงชนิด + ตรวจคุณภาพ + ตัดข้อมูลซ้ำ                                  │
   │  dw    star schema: dimension (SCD1/SCD2) + fact + continuous aggregate │
   │  mart  NRW · ระดับบริการ · คุณภาพน้ำ · ท่อรั่ว · เครื่องสูบ · พลังงาน · DQ  │
   │  ops   watermark · log การรัน · ผลตรวจ DQ · dead letter                 │
   └──────────────────────────────────────────────────────────────────────────┘
   ▲                                               │
   │ transform ทั้งหมดอยู่ที่นี่                      │ อ่านจาก mart เท่านั้น
  etl (Python + pandas, 22 job)                  grafana (5 dashboard)
                                                 pgweb (ดู schema + รัน query)
```

> **หมายเหตุเรื่องขอบเขต** — project นี้เคยถูกสร้างด้วยกรอบ "โรงงานผลิตชิ้นงาน" (OEE, good/scrap units)
> ซึ่งผิด domain สำหรับการประปา ของเดิมถูกแทนด้วยตัวชี้วัดที่การประปาใช้จริง
> คือ water balance, NRW, ILI, แรงดันบริการ และคุณภาพน้ำ
> migration `etl/sql/000_drop_legacy_manufacturing.sql` ลบ object ของ domain เดิมให้อัตโนมัติ

---

## เอกสาร

| เอกสาร | เขียนให้ใคร | ตอบอะไร |
|---|---|---|
| [`docs/README.md`](docs/README.md) | **ผู้บริหาร** | ระบบตอบคำถามอะไร ตัวเลขไหนรายงานได้ มีอะไรต้องตัดสินใจ |
| [`docs/references/`](docs/references/) | ผู้จัดการฝ่าย ผู้ตรวจสอบ | **ตัวเลขนี้เอามาจากไหน** แยกว่าตัวไหนมีมาตรฐานรองรับ |
| [`docs/architecture/`](docs/architecture/) | ทีมพัฒนา สถาปนิกระบบ ผู้จัดซื้อเครื่อง | ระบบประกอบด้วยอะไร ขยายได้แค่ไหน ต้องใช้เครื่องขนาดไหน |
| [`docs/planning/`](docs/planning/) | ทีมพัฒนา | จะทำอะไรต่อ และทำไมตอนนั้นเลือกแบบนี้ (ADR) |
| [`docs/datalake/`](docs/datalake/) | ทีมพัฒนา | ข้อมูลเข้ามาอย่างไร ชั้น `raw`/`stg` ทำอะไร |
| [`docs/datawarehouse/`](docs/datawarehouse/) | ทีมพัฒนา ทีมข้อมูล | star schema, data mart ทุกตัว, สูตรคำนวณ, วิธี query |
| README นี้ | ทีมพัฒนา | วิธีติดตั้ง ใช้งาน และแก้ปัญหา |

เริ่มที่ [`docs/README.md`](docs/README.md) ถ้ายังไม่เคยอ่านเอกสารชุดนี้

---

## เริ่มใช้งาน

```bash
cp .env.example .env     # แก้พอร์ต / รหัสผ่าน ถ้าชนกับของเดิมบนเครื่อง
make up                  # build + start ทุก service
make logs-etl            # ดู Python ETL ทำงาน
make status              # สรุปสุขภาพ pipeline และจำนวนแถวแต่ละชั้น
make nrw                 # สรุปน้ำสูญเสียราย DMA
```

| ระบบ | URL | บัญชี |
|---|---|---|
| Grafana | http://localhost:3002 (ค่าใน `.env`) | `admin` / `admin` |
| Node-RED | http://localhost:1880 | — |
| ฟอร์มกรอกข้อมูลหลัก | http://localhost:1880/dashboard/master | — |
| pgweb (ดู database) | http://localhost:8081 | ไม่ต้อง login |
| TimescaleDB | `localhost:5432` | `scada_user` / `scada_password` |

ข้อมูลเครื่องสูบและแรงดัน DMA เห็นได้ภายในไม่กี่วินาที ส่วน data mart ครบหลังผ่านไปประมาณ 5 นาที
(หรือสั่งทันทีด้วย `make rebuild-marts`)

**ตัวเลขที่ต้องรอ**: `ILI`, `CARL` และ `MNF` ต้องมีข้อมูลสะสมพอก่อน

- `ILI` / `CARL` ต้องมีข้อมูลในชั่วโมงนั้นอย่างน้อย 15 นาที ถ้าน้อยกว่านั้นจะเป็น `NULL`
  เพราะการปรับค่าช่วงสั้นให้เป็นอัตราต่อวันทำให้ตัวเลขเพี้ยนไปหลายสิบเท่า
- `MNF` ต้องมีข้อมูลในช่วง 01:00–04:00 จึงจะมีค่า ก่อนนั้นเป็น `NULL`
  ไม่ใช่ `0` เพราะ "ยังไม่ได้วัด" คนละเรื่องกับ "วัดแล้วไม่มีน้ำรั่ว"
- `NRW %` ของชั่วโมงแรกจะอ่านสูงกว่าจริง เพราะข้อมูล billing มาเป็นรอบและตามหลังข้อมูลมาตรวัดน้ำเข้า DMA
  ชั้น mart จึงคิด water balance จากชั่วโมงที่จบแล้วเท่านั้น (ยกเว้นตอนเพิ่งเริ่มรัน)

---

## ทำไมแบ่งหน้าที่แบบนี้

| ส่วน | รับผิดชอบ | ไม่ทำ |
|---|---|---|
| **simulator** | สร้างสัญญาณที่เหมือนหน้างานจริง รวมถึงข้อมูลที่ผิดพลาด | ไม่คำนวณ KPI ใด ๆ |
| **Node-RED** | รับ MQTT แล้ว `INSERT` ลง `raw` ตามดิบ + ฟอร์มกรอกข้อมูลหลักลง `raw.manual_master` | ไม่ transform ไม่ validate ไม่ join ไม่เขียน `dw.dim_*` ตรง ๆ |
| **Python ETL** | ตรวจคุณภาพ, SCD2, สร้าง fact, water balance, data mart, จัดอันดับความเสี่ยง | ไม่ยุ่งกับการรับข้อมูล |
| **Grafana** | แสดงผลจาก schema `mart` | ไม่คำนวณ business logic ใน panel |

เหตุผลที่ไม่ transform ใน Node-RED: ถ้าเกณฑ์อยู่ใน flow (เช่นเกณฑ์คลอรีน 0.2 mg/L หรือเป้า NRW)
เวลาเกณฑ์เปลี่ยนจะต้องแก้ใน editor, replay ข้อมูลเก่าไม่ได้, review ผ่าน Git ไม่ได้ และเขียน test ไม่ได้
การเก็บ payload ทั้งก้อนลง `raw` ก่อน ทำให้แก้ logic แล้ว `make reset-watermarks`
เพื่อประมวลผลใหม่จากของดิบได้ทุกเมื่อ

---

## ชั้นข้อมูล

### `raw` — ชั้นรับข้อมูลดิบ
เขียนต่อท้ายเท่านั้น เก็บ `payload` เป็น JSONB ตามที่ได้รับ เป็น hypertable

| ตาราง | ที่มา |
|---|---|
| `raw.pump_telemetry` | เครื่องสูบในสถานีสูบจ่าย (ทุก 2 วินาที) |
| `raw.dma_flow` | มาตรวัดน้ำและแรงดันที่ทางเข้า DMA (ทุก 2 วินาที) |
| `raw.reservoir` | ระดับน้ำในถังเก็บน้ำใส (ทุก 10 วินาที) |
| `raw.water_quality` | คลอรีน ความขุ่น pH conductivity ตามจุดเก็บตัวอย่าง |
| `raw.ami_reading` | มาตรวัดน้ำผู้ใช้แบบอ่านอัตโนมัติ (รายชั่วโมง) |
| `raw.dma_billing` | ปริมาณน้ำจำหน่าย ทั้ง DMA |
| `raw.device_event` | เหตุการณ์และ alarm ทุกชนิดสินทรัพย์ |
| `raw.work_order` | ใบสั่งงานซ่อมเครื่องและซ่อมท่อรั่ว |
| `raw.asset_master` | ข้อมูลหลักของเขตจ่ายน้ำ DMA สถานี เครื่องสูบ มาตร จุดเก็บตัวอย่าง |
| `raw.manual_master` | คำขอเพิ่ม/แก้/ลบข้อมูลหลักที่ผู้กรอกผ่านฟอร์ม (append-only log) |

### `stg` — ชั้นเตรียมข้อมูล
แปลงชนิดครบทุกคอลัมน์ พร้อม `dq_flags TEXT[]`, `dq_score`, `is_valid`, `lag_seconds`,
`is_late` และ `raw_id` เพื่อสืบย้อนต้นทางได้ ตัดข้อมูลซ้ำด้วย primary key `(msg_id, event_ts)`

### `dw` — Data Warehouse (star schema)

```
        dim_date   dim_shift        dim_alarm
            │          │                │
  dim_service_area ── dim_dma ── dim_station ── dim_device
            │          │  │                         │
            │          │  └── dim_sample_point      │
            │          └───── dim_customer_meter    │
            ▼          ▼                            ▼
     ┌──────────────────────┐   ┌──────────────────────┐
     │   fact_dma_flow      │   │ fact_pump_telemetry  │
     │  (น้ำเข้า DMA+แรงดัน)  │   │   (เครื่องสูบ)        │
     └──────────────────────┘   └──────────────────────┘
            │                            │
            ├── fact_dma_hourly ◄─────────┤  water balance รายชั่วโมง
            │        ▲                   │
            │        │                   └── fact_energy_hourly
            │        ├── fact_meter_reading_hourly (AMI)
            │        └── stg.dma_billing
            │
     fact_water_quality · fact_reservoir · fact_alarm_episode · fact_work_order
```

- **ลำดับชั้นสินทรัพย์**: เขตจ่ายน้ำ → DMA → สถานีสูบจ่าย (พร้อมถังเก็บน้ำใส) → เครื่องสูบ
  **DMA** (District Metered Area) คือพื้นที่จ่ายน้ำที่ปิดล้อมและมีมาตรวัดน้ำที่ทางเข้า
  เป็นหน่วยพื้นฐานที่การประปาทั่วโลกใช้คิด water balance
- `dim_device` เป็น **SCD Type 2** — เปลี่ยนพิกัดเครื่อง โอเวอร์ฮอล หรือแก้เกณฑ์ alarm
  จะปิดแถวเดิมและเปิดเวอร์ชันใหม่ fact ในอดีตยังชี้ไปที่ค่าที่เป็นจริงตอนวัด
- `fact_pump_telemetry` เก็บทั้งค่าวัดดิบและค่าที่ ETL คำนวณเพิ่ม: `head_bar`, `volume_m3`,
  `energy_kwh`, `specific_energy_kwh_m3`, `efficiency_pct`, `health_index`, `is_anomaly`
- `fact_dma_flow` คำนวณ `is_pressure_ok` เทียบเกณฑ์บริการของ DMA นั้น และตรวจ
  `FLOW_SURGE_3SIGMA` ซึ่งเป็นกลไกจับท่อเมนแตกอัตโนมัติ (น้ำเข้า DMA พุ่งพร้อมแรงดันตก)
- `fact_dma_hourly` คือ water balance รายชั่วโมง: น้ำเข้า DMA / น้ำจำหน่าย / น้ำสูญเสีย
  พร้อม `covered_seconds` ซึ่งบอกว่าชั่วโมงนั้นมีข้อมูลจริงกี่วินาที — เป็นตัวหารของ KPI รายวันทุกตัว
- `fact_alarm_episode` เป็น accumulating snapshot ครอบทุกชนิดสินทรัพย์
  และบันทึก `connections_affected` ทำให้นับ "ชั่วโมง-ราย" ที่ผู้ใช้น้ำเดือดร้อนได้
- **Continuous aggregate 12 ตัว** ตัวที่ bucket เป็นนาทีหรือ 5 นาที
  (`cagg_pump_1m`, `cagg_dma_flow_1m`, `cagg_ingest_lag_1m`, `cagg_pump_5m`,
  `cagg_dma_inlet_5m` และกลุ่ม DQ) เปิด real-time aggregation ไว้
  dashboard จึงเห็นทั้ง bucket ที่ materialise แล้วและช่วงท้ายที่ยังไม่ materialise
  ส่วนตัวที่ bucket เป็นรายชั่วโมง (`cagg_pump_1h`, `cagg_dma_flow_1h`,
  `cagg_quality_1h`, `cagg_pump_1h_roll`) **ปิดไว้โดยตั้งใจ** เพราะ real-time
  ของ bucket รายชั่วโมงต้องสแกนข้อมูลดิบหลายแสนแถวทุกครั้ง
  ตัวเลขและเหตุผลอยู่ที่ [`docs/datawarehouse/04-timescale-retention.md`](docs/datawarehouse/04-timescale-retention.md)
- บีบอัดข้อมูลเก่าอัตโนมัติ และเก็บผลคุณภาพน้ำไว้ 5 ปีเพราะเป็นหลักฐานตามกฎหมาย

### `mart` — Data Mart

| ตาราง | ตอบคำถามว่า |
|---|---|
| `mart.nrw_daily` | น้ำที่ผลิตไปหายไปไหน แยกน้ำสูญเสียทางธุรกิจ (apparent) / ทางกายภาพ (real) พร้อม NRW %, ILI, MNF และมูลค่าที่เสียไป |
| `mart.leakage_candidates` | ควรส่งทีมสำรวจท่อรั่ว DMA ไหนก่อน กู้คืนน้ำได้เท่าไร คุ้มปีละเท่าไร |
| `mart.service_level_daily` | แรงดันผ่านเกณฑ์กี่ % น้ำไหลต่อเนื่องกี่ชั่วโมง ผู้ใช้น้ำเดือดร้อนกี่ชั่วโมง-ราย |
| `mart.water_quality_daily` | คลอรีน ความขุ่น pH ผ่านเกณฑ์กี่ % จุดไหนมีปัญหา |
| `mart.customer_meter_insight` | บ้านไหนน่าจะมีท่อรั่วในบ้าน มาตรไหนค้าง มาตรไหนไหลย้อน |
| `mart.device_health_daily` | เครื่องสูบแต่ละตัวสุขภาพเป็นอย่างไร แนวโน้ม 7 วันเป็นบวกหรือลบ |
| `mart.maintenance_priority` | **ควรเข้าเครื่องสูบตัวไหนก่อน** และอีกกี่วันจะถึงเกณฑ์ต้องซ่อม |
| `mart.energy_performance_daily` | kWh/m³ ต่อเครื่อง, kWh ต่อน้ำจำหน่าย 1 m³, ค่าไฟที่เสียเปล่า |
| `mart.alarm_pareto` | alarm ตัวไหนกินเวลาและกระทบผู้ใช้น้ำมากที่สุด (7 และ 30 วัน) |
| `mart.reliability_monthly` | MTBF / MTTR / ความพร้อมใช้ / ค่าซ่อมรายเดือน |
| `mart.dq_daily` | ข้อมูลเข้ามาเท่าไร ตกไปเท่าไร มาช้าเท่าไร |

View สำหรับเสิร์ฟเรียลไทม์: `v_dma_live`, `v_pump_live`, `v_area_live_kpi`, `v_alarm_active`,
`v_anomaly_recent`, `v_pipeline_health`, `v_etl_job_status`,
`v_dma_trend_1m/_1h`, `v_pump_trend_1m/_1h`, `v_quality_trend_1h`

### `ops` — ชั้นควบคุม
`ops.watermark` (ตำแหน่งที่แต่ละ job อ่านถึง), `ops.etl_run` (log ทุกการรัน),
`ops.dq_result` (ผลตรวจคุณภาพ), `ops.dead_letter` (แถวที่ส่งต่อไปชั้นถัดไปไม่ได้)

---

## สูตรที่ใช้ และทำไมใช้สูตรนี้

### Water balance ตามมาตรฐาน IWA

```
น้ำเข้า DMA (System Input)  =  น้ำที่ใช้อย่างถูกต้อง  +  น้ำสูญเสีย
น้ำที่ใช้อย่างถูกต้อง        =  น้ำจำหน่าย  +  ใช้ถูกต้องแต่ไม่เก็บเงิน
น้ำสูญเสีย                 =  น้ำสูญเสียทางธุรกิจ     +  น้ำสูญเสียทางกายภาพ

NRW %  =  (น้ำเข้า DMA − น้ำจำหน่าย) ÷ น้ำเข้า DMA × 100
```

**สองตัวเลขนี้ต้องแยกให้ชัด เพราะวิธีแก้ต่างกันคนละเรื่อง**

- **น้ำสูญเสียทางธุรกิจ (apparent loss)** — น้ำที่ผู้ใช้น้ำใช้จริงแต่เก็บเงินไม่ได้
  (มาตรอ่านต่ำกว่าจริง, ใช้น้ำไม่ผ่านมาตร) แก้ด้วยการเปลี่ยนมาตรและตรวจการลักใช้น้ำ
  ประเมินจากความคลาดเคลื่อนของมาตรที่บันทึกไว้ใน `dim_customer_meter` ไม่ใช่ตัวเลขสมมติ
- **น้ำสูญเสียทางกายภาพ (real loss)** — น้ำที่รั่วออกจากเส้นท่อ แก้ด้วยการซ่อมท่อและคุมแรงดัน

### ILI (Infrastructure Leakage Index)

```
UARL (ลิตร/วัน) = (18 × ท่อเมน กม. + 0.8 × จำนวนราย + 25 × ท่อบริการ กม.) × แรงดันเฉลี่ย (เมตร)
ILI             = CARL ÷ UARL
```

เหตุที่ต้องมี ILI: NRW % เปรียบเทียบข้าม DMA ไม่ได้อย่างเป็นธรรม
DMA ชานเมืองท่อยาวต่อหนึ่งราย 11 เมตร กับ DMA เมืองที่ 6 เมตร ย่อมมีน้ำรั่วพื้นฐานไม่เท่ากัน
ILI หารด้วยระดับที่ "หลีกเลี่ยงไม่ได้" ของ DMA นั้นเอง จึงเทียบกันได้
เกณฑ์ตามแนวทาง World Bank: ต่ำกว่า 2 ดีมาก, 2–4 พอใช้, 4–8 ต้องปรับปรุง, เกิน 8 แย่

ฟังก์ชัน `dw.uarl_l_day()` และ `dw.bar_to_m()` อยู่ใน `etl/sql/012_helpers.sql`

### Minimum Night Flow (MNF)

```
น้ำรั่วกลางคืนสุทธิ = flow ต่ำสุดช่วง 01:00–04:00 − (จำนวนราย × การใช้น้ำกลางคืนที่ปกติ)
น้ำรั่วทั้งวัน      = น้ำรั่วกลางคืนสุทธิ × Night-Day Factor (ค่าเริ่มต้น 21)
```

ช่วงตีหนึ่งถึงตีสี่คนแทบไม่ใช้น้ำ น้ำที่ยังไหลอยู่ในช่วงนั้นจึงเกือบทั้งหมดคือน้ำรั่ว
เป็นวิธีที่ทีมสำรวจใช้หา DMA ที่ควรเข้า step test ก่อน

### เกณฑ์คุณภาพน้ำ

เก็บเป็นตาราง `dw.ref_quality_limit` ไม่ hardcode ในโค้ด แก้ที่เดียวแล้วทั้ง fact และ dashboard เปลี่ยนตาม

| พารามิเตอร์ | เกณฑ์ | ที่มา |
|---|---|---|
| คลอรีนอิสระคงเหลือ | 0.20–1.00 mg/L | ปลายท่อต้องไม่ต่ำกว่า 0.2 mg/L |
| ความขุ่น | ไม่เกิน 4 NTU | เกณฑ์น้ำประปาดื่มได้ (WHO แนะนำ < 1) |
| pH | 6.5–8.5 | เกณฑ์น้ำประปาดื่มได้ |
| ค่าการนำไฟฟ้า | ไม่เกิน 1200 µS/cm | ใช้แทนค่า TDS โดยประมาณ |

### พลังงาน

`specific_energy_kwh_m3` = kWh ต่อน้ำที่สูบ 1 m³ — เป็น KPI หลักด้านพลังงานของการประปา
`kwh_per_billed_m3` = kWh ต่อน้ำที่**ขายได้** 1 m³ — สูงกว่าตัวแรกเพราะพลังงานส่วนหนึ่ง
ถูกใช้สูบน้ำที่รั่วทิ้งไป ตัวเลขนี้คือสิ่งที่ผู้บริหารการประปาสนใจจริง

---

## Python ETL

โค้ดอยู่ที่ `etl/etl/` และ SQL migration อยู่ที่ `etl/sql/`

```
etl/
├── sql/                     migration 000–020 รันทุกครั้งที่ start (idempotent)
└── etl/
    ├── config.py            ค่าตั้งทั้งหมด + ช่วงค่าที่ยอมรับของทุกค่าวัด + เกณฑ์คุณภาพน้ำ
    ├── db.py                connection pool
    ├── migrate.py           รัน SQL ทีละคำสั่งบน autocommit + backfill continuous aggregate
    ├── runlog.py            watermark + log การรัน + dead letter + ขอบบนของ batch
    ├── quality.py           กฎตรวจคุณภาพระดับแถว 5 ชนิด (ฉบับอ้างอิง)
    ├── pipeline.py          โครง pipeline แบบ DataFrame สำหรับชั้น raw -> stg
    ├── transforms.py        step ที่ทำงานจริง ทำทั้ง batch ด้วย pandas
    ├── bulkload.py          ส่ง DataFrame ลงตารางด้วยคำสั่งเดียว (unnest)
    ├── parity.py            เทียบ pipeline กับ quality.clean ว่าให้ผลตรงกัน
    ├── main.py              จุดเริ่ม เลือกตัวจัดตารางงานตาม ORCHESTRATOR
    ├── flows.py             Prefect flow + deployment (ORCHESTRATOR=prefect)
    ├── cli.py               สั่งรัน job เดี่ยวสำหรับ dev และ backfill
    └── jobs/
        ├── stage.py           raw  -> stg (8 สาย)
        ├── dimensions.py      asset master -> dimension (SCD2 สำหรับเครื่องสูบ)
        ├── facts.py           stg  -> fact + water balance รายชั่วโมง
        ├── marts.py           dw   -> mart ส่วนที่เป็นการ group ข้อมูล
        ├── insights.py        dw   -> mart ส่วนที่ต้องใช้แบบจำลอง (regression, จัดอันดับ)
        └── quality_checks.py  ตรวจคุณภาพระดับตาราง 12 check
```

### ตัวจัดตารางงาน เลือกได้สองทาง

```bash
make up              # ค่าเริ่มต้น: APScheduler ไม่มี service เพิ่ม
make prefect         # สลับไป Prefect + เปิด UI ที่ http://localhost:4200
make prefect-down    # กลับไป APScheduler
```

ทั้งสองทางเรียก job ชุดเดียวกันด้วยคาบเดียวกัน และบันทึกลง `ops.etl_run`
กับ `ops.watermark` เหมือนกัน Prefect เพิ่มประวัติการรัน retry ที่ตั้งค่าได้
และหน้าจอที่เห็นลำดับของ pipeline — ไม่ใช่ที่เก็บสถานะของ ETL

### ตรวจว่า pipeline ให้ผลตรงกับฉบับอ้างอิง

```bash
make parity                 # ข้อมูลจริง 20,000 แถวต่อชนิด + เคสที่สร้างขึ้น
make parity args=synthetic  # เฉพาะเคสที่สร้างขึ้น ไม่แตะฐานข้อมูล
```

ชั้น `stg` แปลงข้อมูลทั้ง batch ด้วย pandas ส่วน `quality.clean()` ซึ่งทำทีละแถว
ยังอยู่เป็นฉบับอ้างอิง คำสั่งนี้เทียบสองทางทุกคอลัมน์ รวมลำดับของ `dq_flags`

### job และรอบการรัน

| job | รอบ | หน้าที่ |
|---|---|---|
| `stage_pump_telemetry` | 10 วิ | parse, cast, ตรวจ range, ตัดข้อมูลซ้ำ, ให้คะแนน DQ |
| `stage_dma_flow` | 10 วิ | น้ำเข้า DMA และแรงดันบริการ |
| `stage_events` | 10 วิ | เหตุการณ์และ alarm ทุกชนิดสินทรัพย์ |
| `stage_reservoir` | 30 วิ | ระดับน้ำในถังเก็บน้ำใส |
| `stage_water_quality` | 60 วิ | ผลวัดคุณภาพน้ำ |
| `stage_ami_readings` | 60 วิ | ค่าอ่านมาตรวัดน้ำผู้ใช้ |
| `stage_dma_billing` | 60 วิ | ปริมาณน้ำจำหน่าย |
| `stage_work_orders` | 60 วิ | ใบสั่งงานซ่อม (upsert) |
| `load_dimensions` | 30 วิ | SCD2 บน `dim_device` + นำคำขอจากฟอร์มไปใช้ + auto-register เครื่องใหม่ |
| `load_fact_pump_telemetry` | 10 วิ | dimension lookup + ค่าทางวิศวกรรม + ตรวจ anomaly |
| `load_fact_dma_flow` | 10 วิ | แรงดันเทียบเกณฑ์บริการ + ตรวจท่อแตกด้วย 3-sigma |
| `load_fact_reservoir` | 30 วิ | ชั่วโมงสำรองน้ำที่เหลือ |
| `load_fact_water_quality` | 60 วิ | เทียบเกณฑ์จาก `dw.ref_quality_limit` |
| `load_fact_meter_readings` | 60 วิ | ตรวจน้ำไหลต่อเนื่อง ไหลย้อน ใช้น้ำพุ่ง |
| `load_alarm_episodes` | 60 วิ | เปิด / ปิด / เติมค่าสูงสุดให้ช่วง alarm |
| `load_work_orders` | 120 วิ | fact ใบสั่งงาน + มูลค่าน้ำที่กู้คืนได้ |
| `load_hourly_facts` | 120 วิ | พลังงานและ water balance รายชั่วโมง (สร้างทับย้อนหลัง 4 ชม.) |
| `build_core_marts` | 300 วิ | NRW, ระดับบริการ, คุณภาพน้ำ, สุขภาพเครื่อง, พลังงาน, Pareto, MTBF |
| `build_leakage_candidates` | 300 วิ | regression ของ MNF + จัดอันดับ DMA ที่ควรสำรวจ |
| `build_maintenance_priority` | 300 วิ | regression ของสุขภาพเครื่อง + จัดอันดับความเสี่ยง |
| `run_quality_checks` | 180 วิ | 12 check ครอบ 5 มิติคุณภาพ |

ทุก job เป็น **idempotent** และขับด้วย **watermark** จึงปลอดภัยถ้า container restart
กลางทาง และรันช่วงเดิมซ้ำได้โดยไม่ทำข้อมูลซ้ำซ้อน

```bash
make jobs                                 # รายชื่อ job
make etl-job j=build_core_marts           # รัน job เดียว
make etl-once                             # รันทุก job หนึ่งรอบตามลำดับ pipeline
make reset-watermarks                     # ประมวลผล raw ที่ยังอยู่ใหม่ทั้งหมด
```

---

## คุณภาพข้อมูล

### ระดับแถว (`etl/etl/quality.py`)

| flag | เกิดเมื่อ | ทำอะไรกับแถว |
|---|---|---|
| `CAST_COERCED` | ตัวเลขถูกส่งมาเป็น string | แปลงให้ แล้วหักคะแนน |
| `NULL_MEASURE` | ค่าวัดเป็น null | เก็บแถวไว้ ค่านั้นเป็น NULL |
| `OUT_OF_RANGE` | หลุดช่วงที่เป็นไปได้ เช่น ความขุ่น 9999 NTU | ทิ้งเฉพาะค่านั้น |
| `NEGATIVE_VALUE` | ติดลบในค่าที่ติดลบไม่ได้ | ทิ้งเฉพาะค่านั้น |
| `MISSING_MEASURE` | ไม่มี field ค่าวัดหลัก | หักคะแนน |
| `FUTURE_TIMESTAMP` | นาฬิกาอุปกรณ์คลาดไปข้างหน้า | ตรึงเวลาเป็นเวลาที่รับจริง |
| `LATE_ARRIVAL` | มาช้ากว่า 120 วินาที | ยังประมวลผลตามเวลาเกิดเหตุจริง |
| `UNKNOWN_STATUS` / `UNKNOWN_ALARM` | ค่าไม่อยู่ในชุดที่รู้จัก | แทนด้วย `UNKNOWN` |

แถวที่ไม่มีรหัสสินทรัพย์, `ts` หรือ `msg_id` จะถูกปฏิเสธเข้า `ops.dead_letter` เพื่อ replay ได้

ค่าวัดที่เซ็นเซอร์ไม่ส่งมาให้ถือว่า **"ไม่รู้" ไม่ใช่ "ไม่ผ่าน"** การนับ compliance
จึงไม่เอาค่า NULL มาถ่วง เพราะสองอย่างนี้คนละเรื่องกัน

### ระดับตาราง (`etl/etl/jobs/quality_checks.py`)

12 check ครอบ 5 มิติ — completeness, validity, uniqueness, timeliness, consistency
check ที่สำคัญที่สุดของ domain นี้คือ:

- **`water_balance_closure`** — ถ้าน้ำจำหน่ายมากกว่าน้ำที่เข้า DMA แปลว่าข้อมูลผิด
  ไม่ใช่ว่าการประปาทำกำไรจากอากาศ จับได้ทั้งมาตรวัดน้ำเข้า DMA เสีย ข้อมูล billing ซ้ำ และการ map DMA ผิด
- **`pump_vs_bulk_meter_agreement`** — ผลรวม flow ของเครื่องสูบควรใกล้เคียงมาตรวัดน้ำเข้า DMA
  ต่างกันเกิน 15% แปลว่ามาตรวัดน้ำเข้า DMA คลาด หรือมีน้ำเข้า DMA จากทางที่ไม่ได้วัด
- **`staging_to_warehouse_parity`** — ถ้า dimension join หลุด ข้อมูลจะหายจาก warehouse เงียบ ๆ
- **`billing_feed_freshness`** — ข้อมูล billing ต้องมาทันคิด water balance

```bash
make dq        # สรุปผลตรวจล่าสุด
```

---

## ความสมจริงของข้อมูลจำลอง

### ลำดับชั้นสินทรัพย์
2 เขตจ่ายน้ำ (อัตราค่าไฟและค่าน้ำต่างกัน) → 4 DMA → 4 สถานีสูบจ่าย → 12 เครื่องสูบ
DMA ทั้งสี่ตั้งใจให้ต่างกันในแกนที่สำคัญต่อการวิเคราะห์น้ำสูญเสีย:

| DMA | ลักษณะ | ราย | ท่อเมน | อายุท่อ | เกณฑ์แรงดัน |
|---|---|---|---|---|---|
| `DMA-0101` | หมู่บ้านจัดสรร | 1,850 | 12.4 กม. | 14 ปี | 1.2 bar |
| `DMA-0102` | ชุมชนหนาแน่น ท่อเก่า | 3,200 | 18.7 กม. | 27 ปี | 1.0 bar |
| `DMA-0201` | อาคารสูงและพาณิชย์ | 920 | 7.9 กม. | 9 ปี | 1.8 bar |
| `DMA-0202` | ชานเมือง ท่อยาวต่อราย | 2,400 | 26.5 กม. | 21 ปี | 1.0 bar |

### ไฮดรอลิกและการควบคุม
- รูปแบบการใช้น้ำรายวันแยกตามประเภทผู้ใช้น้ำ — บ้านพักอาศัยมีสองยอด เช้าและค่ำ
  อาคารพาณิชย์ใช้ตามเวลาทำการ วันหยุดบ้านใช้มากขึ้นแต่พาณิชย์ใช้น้อยลง
- **น้ำรั่วขึ้นกับแรงดันตามหลัก FAVAD** (`leak ∝ P^1.1`) แรงดันขึ้น น้ำรั่วขึ้นตาม
- **ท่อเมนแตก** เกิดแบบขั้นบันได น้ำเข้า DMA พุ่งพร้อมแรงดันตก และความขุ่นพุ่งตามมา
- **สมดุลมวลน้ำ** ในเส้นท่อทำให้แรงดันเป็นผลลัพธ์ ไม่ใช่ค่าที่สุ่มขึ้นมา
- **ตัวควบคุมแรงดัน** สั่งเดินเครื่องสูบด้วย feed-forward จากความต้องการ + feedback จากแรงดัน
- **การจัดลำดับเดินเครื่อง** (pump staging) เปิดเครื่องตามลำดับ LEAD → ASSIST → STANDBY
  จนกำลังสูบพอกับน้ำที่ต้องจ่าย มี hysteresis กันเครื่องเปิดปิดถี่
- **มาตรวัดน้ำเข้า DMA** มีความคลาดเคลื่อนของตัวเอง ±1.5% water balance จึงไม่ปิดสนิทเหมือนในตำรา
- **ถังเก็บน้ำใส** น้ำเข้าจากท่อส่งน้ำต้นทาง น้ำออกไปที่เครื่องสูบ ถังลดลงทำให้แรงดันด้านดูดตก
  จนเครื่องสูบเสี่ยงคาวิเทชันและซีลไหม้ — เป็นห่วงโซ่สาเหตุที่เกิดจริงในหน้างาน

### เครื่องสูบ
- กฎ affinity law (`Q ∝ N`, `H ∝ N²`), กำลังไฮดรอลิก → เพลา → ไฟฟ้า → กระแส (3 เฟส 400 V)
- โมเดลความร้อนอันดับหนึ่ง (`τ = 180 s`) อุณหภูมิขึ้นตามกำลังสองของโหลด
- สึกหรอ 3 ส่วนแยกกัน (แบริ่ง / ใบพัด / ซีล) เร่งขึ้นตามความร้อนและความสั่น
- alarm วิกฤตทำให้เครื่องทริป → เปิดใบสั่งงาน → MAINTENANCE → เปลี่ยนอะไหล่ → กลับมาเดิน

### คุณภาพน้ำ
- **คลอรีนคงเหลือที่ปลาย DMA ต่ำกว่าที่สถานีเสมอ** เพราะสลายตัวตามเวลาที่น้ำเดินทาง
  เวลานั้นคิดจากระยะทางของจุดเก็บตัวอย่าง บวกเวลาที่น้ำค้างในถังเก็บน้ำใส
  ถังที่น้ำหมุนเวียนช้าทำให้คลอรีนปลาย DMA ต่ำลงจริง ๆ
- **ความขุ่นพุ่งเมื่อท่อใน DMA แตกหรือเพิ่งซ่อม** เพราะการเปลี่ยนทิศการไหลทำให้ตะกอนหลุด
  ความสัมพันธ์นี้คือสิ่งที่พนักงานประปาใช้ตัดสินว่าต้องระบายน้ำล้างเส้นท่อหรือไม่
- ระบบจ่ายคลอรีนขัดข้องเป็นครั้งคราว เป็นเหตุของ alarm คลอรีนต่ำที่ร้ายแรงที่สุด

### มาตรวัดน้ำผู้ใช้ (AMI)
40 ตัวต่อ DMA รวม 160 ตัว อ่านค่ารายชั่วโมง เป็น **กลุ่มตัวอย่าง** ของผู้ใช้น้ำใน DMA นั้นจริง
ไม่ได้เอามาคูณขยาย ส่วนปริมาณน้ำจำหน่ายทั้ง DMA มาจากระบบ billing แยก topic

- ประมาณ 6% ของผู้ใช้น้ำมีน้ำรั่วในบ้าน ซึ่งตรงกับสถิติของการประปาจริง
  ตรวจเจอได้จาก `min_night_flow_lph` ของมาตรนั้น
- ประมาณ 3% เป็นบ้านว่างหรือมาตรค้าง และมีส่วนน้อยที่มาตรไหลย้อน
- มาตรยิ่งเก่าและยิ่งเล็ก ยิ่งอ่านค่าได้ต่ำกว่าจริง — ความคลาดเคลื่อนนี้คือน้ำสูญเสียทางธุรกิจ
  และ `mart.nrw_daily` ใช้ค่านี้ประเมิน ไม่ได้ใช้ตัวเลขสมมติ

### ข้อมูลสกปรก (`simulator/lib/chaos.js`)
ข้อความหาย, ส่งซ้ำ, มาช้า 5 วินาที–3 นาที, ค่า null, ตัวเลขเป็น string,
ค่าหลุดช่วง (9999 / 32767), ค่าติดลบ, ไม่มีรหัสสินทรัพย์, payload ขาด,
เซ็นเซอร์ค้าง (stuck-at), gateway หลุด 15–90 วินาที, นาฬิกาคลาด 7 วินาที

```bash
SIM_CHAOS=0 docker compose up -d simulator   # ข้อมูลสะอาด 100%
SIM_CHAOS=3 docker compose up -d simulator   # กดหนักเพื่อทดสอบ DQ
```

---

## Dashboard

| # | ชื่อ | เนื้อหา | refresh |
|---|---|---|---|
| 01 | ศูนย์ควบคุมเครือข่ายน้ำ | สถานะทุก DMA, แรงดัน, ถังน้ำ, คุณภาพน้ำ, alarm ค้าง, anomaly | 5 วิ |
| 02 | น้ำสูญเสียและ water balance | NRW, ILI, MNF, องค์ประกอบ water balance, DMA ที่ควรสำรวจ, มาตรที่น่าจะรั่ว | 1 นาที |
| 03 | คุณภาพน้ำและระดับบริการ | คลอรีนตามระยะทาง, ความขุ่น, pH, แรงดันผ่านเกณฑ์, ความต่อเนื่อง | 1 นาที |
| 04 | เครื่องสูบและพลังงาน | ลำดับงานซ่อม, วันถึงเกณฑ์, kWh/m³, Pareto alarm, MTBF/MTTR | 1 นาที |
| 05 | สุขภาพ pipeline + คุณภาพข้อมูล | จำนวนแถวแต่ละชั้น, backlog, ความหน่วง, สถานะ job, ผลตรวจ DQ, dead letter | 10 วิ |

Dashboard ถูก provision จากไฟล์ แก้ไขได้ที่ `grafana/build_dashboards.py` แล้วรัน

```bash
make dashboards     # regenerate ไฟล์ JSON (Grafana โหลดใหม่เองใน 15 วินาที)
```

---

## กรอกข้อมูลหลักเอง (เขตจ่ายน้ำ / DMA)

ของจริงมีกรณีที่ต้องกรอกมือ เช่นเปิด DMA ใหม่ที่ยังไม่เข้าระบบทะเบียนสินทรัพย์
หรือแก้ค่าที่ feed `asset/master` ส่งมาผิด

```
http://localhost:1880/dashboard/master
```

### ฟอร์มเขียนลง landing table ไม่เขียน dimension ตรง ๆ

```
form (Node-RED)  ──▶  raw.manual_master  ──▶  load_dimensions (Python)  ──▶  dw.dim_*
                      (append-only log)       ตรวจกฎ + นำไปใช้
                                                      │
                            ops.manual_master_result ◀┘  ผลกลับไปแสดงบน form
```

เหตุผลที่ไม่ให้ฟอร์มเขียน `dw.dim_*` ตรง ๆ:

1. ได้ **audit trail** ว่าใครแก้อะไรเมื่อไร ซึ่ง master data ต้องมี
2. **กฎอยู่ที่เดียว** ไม่กระจายไปอยู่ในหน้าจอ — ถ้าวันหนึ่งมีช่องทางกรอกอื่น (CSV, API)
   ก็ใช้กฎชุดเดิมโดยไม่ต้องเขียนซ้ำ
3. **replay ได้** ถ้ากฎเปลี่ยน ก็ประมวลผล log เดิมใหม่

### คำสั่งที่ฟอร์มส่งได้

| action | ความหมาย |
|---|---|
| `UPSERT` | เพิ่มหรือแก้ไข และ **ยึดค่านี้ไว้ถาวร** ทับค่าที่ feed ส่งมา |
| `DELETE` | ลบออกจาก dimension |
| `RELEASE` | เลิกยึดค่าที่กรอกมือ คืนสิทธิ์ให้ feed เป็นเจ้าของเรกคอร์ดนั้นอีกครั้ง |

`UPSERT` ต้องนำไปใช้ **ซ้ำทุกรอบ** ไม่ใช่ครั้งเดียว เพราะ feed `asset/master` ส่งมาใหม่ทุกนาที
ถ้านำไปใช้แค่ครั้งแรก ค่าที่คนแก้จะถูก feed เขียนทับคืนภายในไม่ถึงนาที
และผู้กรอกจะเห็นว่า "แก้แล้วค่าเด้งกลับ" โดยไม่มีคำอธิบาย
view `mart.v_manual_master_override` คือรายการที่ถูกยึดไว้อยู่ตอนนี้

### กฎที่ ETL ตรวจ และข้อความที่ผู้กรอกจะเห็น

| กรณี | ผลลัพธ์ |
|---|---|
| DMA อ้างเขตที่ไม่มีจริง | `ไม่พบเขตจ่ายน้ำ AREA-99 ให้สร้างเขตก่อน` |
| ลบเขตที่ยังมีของอ้างอิง | `ลบเขต AREA-01 ไม่ได้ เพราะยังมี 2 DMA และ 2 สถานี และ 6 เครื่องสูบ อ้างอิงอยู่` |
| ลบ DMA ที่มีข้อมูลย้อนหลัง | `ลบ DMA ... ไม่ได้ เพราะมีข้อมูลย้อนหลังแล้ว N ชั่วโมง` |
| เกณฑ์แรงดันขั้นต่ำ ≥ ขั้นสูง | `เกณฑ์แรงดันขั้นต่ำต้องน้อยกว่าขั้นสูง` |
| เป้า NRW นอกช่วง 0–100 | `เป้า NRW ต้องอยู่ระหว่าง 0 ถึง 100` |
| ประเภทผู้ใช้น้ำไม่อยู่ในชุดที่รู้จัก | บอกรายชื่อที่ใช้ได้ทั้งหมด |

เหตุที่ลบ DMA ที่มีประวัติไม่ได้: fact ที่ชี้มาจะกลายเป็นแถวที่ไม่มี dimension
ทำให้ตัวเลขย้อนหลังอธิบายไม่ได้ ซึ่งขัดหลักพื้นฐานของ warehouse

### สิ่งที่ปรากฏบนหน้าฟอร์ม

- **ฟอร์มเขตจ่ายน้ำ** — รหัส, ชื่อ, จังหวัด, ภูมิภาค, อัตราค่าไฟ, ต้นทุนผลิตน้ำ, ค่าน้ำ
- **ฟอร์ม DMA** — รหัส, ชื่อ, เขตที่สังกัด, ประเภทผู้ใช้น้ำ, จำนวนราย, ความยาวท่อเมนและท่อบริการ,
  อายุท่อ, เกณฑ์แรงดัน, การใช้น้ำกลางคืนที่ปกติ, เป้า NRW
  (ท่อเมน ท่อบริการ จำนวนราย และแรงดัน เป็นตัวตั้งของสูตร UARL จึงมีผลต่อ ILI โดยตรง)
- **ฟอร์มลบ / คืนสิทธิ์** — มีสวิตช์ยืนยันกันกดพลาด
- **ตารางรายการที่มีอยู่** — แสดง `dma_count` / `station_count` / `device_count`
  ให้รู้ล่วงหน้าว่าลบได้หรือไม่ ก่อนจะกดลบ
- **ตารางประวัติการบันทึก** — `PENDING` รอ ETL, `APPLIED` สำเร็จ, `REJECTED` พร้อมเหตุผล

ช่องที่เว้นว่างหมายถึง "ไม่ระบุ" ไม่ใช่ศูนย์ ค่าเดิมในฐานข้อมูลจะไม่ถูกทับด้วยค่าว่าง

ผลปรากฏภายในประมาณ 30 วินาที (`SCHED_DIM_SECONDS`) สั่งให้เร็วกว่านั้นได้ด้วย
`make etl-job j=load_dimensions`

> `node-red-data/flows.json` แก้ได้ตรง ๆ ใน Node-RED editor และถือเป็นต้นฉบับ
> ไม่มี generator มาเขียนทับ ต่างจาก `grafana/dashboards/` ที่สร้างจากสคริปต์

---

## ดู database

### pgweb — GUI บน browser

```bash
make db          # เปิด http://localhost:8081
```

เห็น schema ทั้ง 5 ชั้น (`raw` / `stg` / `dw` / `mart` / `ops`) คลิกดูข้อมูลในตาราง
ดูโครงคอลัมน์และ index รัน query เอง ดู `EXPLAIN` และ export CSV ได้

**เป็น read-only โดยค่าเริ่มต้น** เพราะเป็นเครื่องมือ "ดู" ข้อมูล
การแก้ตารางด้วยมือจะทำให้ mart ที่คำนวณไว้ไม่ตรงกับ fact แบบเงียบ ๆ
ถ้าต้องการสิทธิ์เขียน ให้ตั้ง `PGWEB_FLAGS=` (ค่าว่าง) ใน `.env` แล้ว `make restart s=pgweb`

pgweb ผูกกับ `127.0.0.1` ของเครื่องตัวเองเท่านั้น ไม่ได้เปิดออกเครือข่าย

### คำสั่งสำรวจ schema

```bash
make schema      # จำนวนตารางและ view แยกตามชั้น
make tables      # ทุกตารางพร้อมจำนวนแถวและขนาดบนดิสก์ เรียงจากใหญ่สุด
make chunks      # hypertable, chunk, การบีบอัด และรอบ refresh ของ continuous aggregate
make psql        # เข้า psql ตรง สำหรับงานที่ต้องเขียนหรือ \d ดูโครงตาราง
```

### query ตั้งต้นที่ใช้บ่อย

```sql
-- ภาพรวมทั้งเขตจ่ายน้ำตอนนี้
SELECT * FROM mart.v_area_live_kpi;

-- สถานะทุก DMA แบบสด
SELECT dma_code, comm_state, inlet_flow_m3h, zone_pressure_bar,
       reservoir_pct_full, chlorine_mg_l, last_nrw_pct
  FROM mart.v_dma_live ORDER BY dma_code;

-- water balance ล่าสุดของแต่ละ DMA
SELECT full_date, dma_code, system_input_m3, billed_m3,
       real_loss_m3, nrw_pct, ili, performance_band
  FROM mart.nrw_daily ORDER BY full_date DESC, nrw_pct DESC;

-- ตามรอยข้อมูลหนึ่งแถวย้อนกลับไปถึง payload ดิบ
SELECT s.msg_id, s.event_ts, s.dq_flags, s.dq_score, r.topic, r.payload
  FROM stg.pump_telemetry s
  JOIN raw.pump_telemetry r ON r.raw_id = s.raw_id
 WHERE cardinality(s.dq_flags) > 0
 ORDER BY s.event_ts DESC LIMIT 20;

-- ประวัติ SCD2 ของเครื่องสูบ (เวอร์ชันเก่าจะมี is_current = false)
SELECT device_code, valid_from, valid_to, is_current,
       rated_power_kw, rated_flow_m3h, overhaul_date
  FROM dw.dim_device ORDER BY device_code, valid_from;

-- job ไหนช้าหรือล้มเหลว
SELECT * FROM mart.v_etl_job_status ORDER BY duration_ms DESC;

-- คำขอแก้ข้อมูลหลักที่ผู้กรอก และผลการนำไปใช้
SELECT entry_id, ingest_ts, entity, action, entity_code,
       submitted_by, status, message
  FROM mart.v_manual_master_log LIMIT 20;

-- เรกคอร์ดที่ผู้กรอกมือยึดค่าไว้อยู่ตอนนี้ (feed เขียนทับไม่ได้)
SELECT * FROM mart.v_manual_master_override;

-- ข้อมูลที่ส่งต่อไปชั้นถัดไปไม่ได้ และเพราะอะไร
SELECT reason, count(*), max(created_at) AS latest
  FROM ops.dead_letter GROUP BY 1 ORDER BY 2 DESC;
```

---

## ค่าที่ปรับได้บ่อย

ตั้งใน `.env` (ดูต้นแบบที่ `.env.example`)

| ตัวแปร | ค่าเริ่มต้น | ความหมาย |
|---|---|---|
| `SIM_INTERVAL_MS` | 2000 | ความถี่ข้อมูลเครื่องสูบและมาตรวัดน้ำเข้า DMA |
| `SIM_AMI_INTERVAL_MS` | 120000 | รอบอ่านมาตรวัดน้ำผู้ใช้ (ของจริงรายชั่วโมง) |
| `SIM_WEAR_ACCEL` | 1500 | ตัวคูณความเร็วการเสื่อมสภาพเครื่องสูบ |
| `SIM_LEAK_ACCEL` | 1500 | ตัวคูณความเร็วการโตของน้ำรั่ว |
| `SIM_CHAOS` | 1 | ความแรงของข้อมูลสกปรก |
| `SCHED_STAGE_SECONDS` | 10 | รอบ raw → stg |
| `SCHED_FACT_SECONDS` | 10 | รอบ stg → fact |
| `SCHED_DIM_SECONDS` | 30 | รอบนำคำขอจากฟอร์มไปใช้กับ dimension |
| `SCHED_MART_SECONDS` | 300 | รอบสร้าง data mart |
| `ENERGY_BENCHMARK_KWH_M3` | 0.32 | เกณฑ์พลังงานจำเพาะที่ถือว่าดี |
| `MNF_START_HOUR` / `MNF_END_HOUR` | 1 / 4 | ช่วงเวลาที่ใช้หา Minimum Night Flow |
| `NIGHT_DAY_FACTOR` | 21 | ตัวคูณแปลงน้ำรั่วกลางคืนเป็นน้ำรั่วทั้งวัน |
| `NRW_GOOD_PCT` / `ACCEPTABLE` / `POOR` | 15 / 25 / 35 | เกณฑ์การจัดระดับ NRW |
| `HEALTH_ACTION_THRESHOLD` | 55 | health ที่ต่ำกว่านี้ถือว่าเครื่องสูบต้องเข้าซ่อม |
| `PGWEB_PORT` | 8081 | พอร์ตของเครื่องมือดู database |
| `PGWEB_FLAGS` | `--readonly` | ตั้งเป็นค่าว่างเพื่อให้ pgweb เขียนข้อมูลได้ |

---

## ตรวจสอบปัญหา

| อาการ | สาเหตุที่พบบ่อย | วิธีตรวจ |
|---|---|---|
| `fact_pump_telemetry` ว่าง แต่ `stg` มีข้อมูล | ยังไม่มี dimension (asset master ไม่เข้า) | `SELECT count(*) FROM dw.dim_dma;` แล้วดู `raw.asset_master` |
| ทุก DMA ขึ้น `OFFLINE` | simulator ไม่ได้ต่อ broker | `make logs-sim` |
| ทุกอย่างขึ้น `STALE` | ETL ตามไม่ทัน | `make status` ดู `raw_backlog_rows` แล้วลด `SCHED_STAGE_SECONDS` |
| `ILI` / `CARL` เป็น NULL | ชั่วโมงนั้นมีข้อมูลน้อยกว่า 15 นาที | รอให้ข้อมูลสะสม หรือดู `covered_seconds` ใน `dw.fact_dma_hourly` |
| `MNF` เป็น NULL | ยังไม่มีข้อมูลช่วง 01:00–04:00 | รอข้ามคืน หรือปรับ `MNF_START_HOUR` / `MNF_END_HOUR` ชั่วคราว |
| `NRW %` สูงผิดปกติตอนเพิ่งเริ่มรัน | ข้อมูล billing ตามหลังข้อมูลมาตรวัดน้ำเข้า DMA | รอให้ข้ามชั่วโมงแรก แล้วดู `make nrw` อีกครั้ง |
| mart ว่าง | ยังไม่ถึงรอบ 5 นาที | `make rebuild-marts` |
| Grafana start ไม่ขึ้น | พอร์ตชนกับ process อื่น | เปลี่ยน `GRAFANA_PORT` ใน `.env` |
| pgweb บอก `not allowed in read-only mode` | ตั้งใจให้เป็นแบบนั้น | ตั้ง `PGWEB_FLAGS=` ใน `.env` แล้ว `make restart s=pgweb` |
| กรอกฟอร์มแล้วขึ้น `REJECTED` | ขัดกฎของ warehouse | อ่านข้อความในตารางประวัติ ซึ่งบอกเหตุผลตรง ๆ |
| กรอกฟอร์มแล้วค้าง `PENDING` | `load_dimensions` ยังไม่รัน | `make etl-job j=load_dimensions` แล้วดู `make logs-etl` |
| แก้ค่าแล้วเด้งกลับเป็นค่าเดิม | เคยส่ง `RELEASE` ไว้ จึงไม่ยึดค่าแล้ว | ส่ง `UPSERT` ใหม่ หรือดู `mart.v_manual_master_override` |
| `dead_letter` โตเร็ว | `SIM_CHAOS` สูง หรือ schema payload เปลี่ยน | `SELECT reason, count(*) FROM ops.dead_letter GROUP BY 1;` |

```bash
make status      # สุขภาพ pipeline + สถานะ job + จำนวนแถวแต่ละชั้น
make nrw         # น้ำสูญเสียราย DMA
make leaks       # DMA ที่ควรส่งทีมสำรวจท่อรั่วก่อน
make quality     # คุณภาพน้ำรายจุดเก็บตัวอย่าง
make marts       # เครื่องสูบที่ควรเข้าซ่อมก่อน
make psql        # เข้า psql ตรง
```

---

## โครงสร้าง repository

```
.
├── compose.yaml              7 service พร้อม healthcheck
├── Makefile                  คำสั่งที่ใช้บ่อยทั้งหมด
├── .env.example              ค่าตั้งทั้งหมดพร้อมคำอธิบาย
├── simulator/                ตัวจำลองระบบประปา (Node.js)
│   ├── index.js              ตัวประสานงาน, ตัวควบคุมสถานี และ publisher
│   └── lib/
│       ├── assets.js         asset master: เขตจ่ายน้ำ, DMA, สถานี, เครื่องสูบ, มาตร, จุดเก็บตัวอย่าง
│       ├── dma.js            ไฮดรอลิกของ DMA, น้ำรั่ว, ท่อแตก, ถังเก็บน้ำ, water balance
│       ├── pump.js           เครื่องสูบ: affinity law, ความร้อน, สึกหรอ, วงจรเสีย-ซ่อม
│       ├── quality.js        คุณภาพน้ำ: การสลายตัวของคลอรีน, ความขุ่นหลังท่อแตก
│       ├── meters.js         มาตรวัดน้ำผู้ใช้ AMI รายชั่วโมง
│       ├── workorder.js      ใบสั่งงานซ่อมเครื่องและซ่อมท่อรั่ว
│       └── chaos.js          ตัวใส่ข้อมูลสกปรก
├── etl/                      Python ETL
│   ├── sql/                  migration 000–020
│   └── etl/                  โค้ด ETL ทั้งหมด
├── node-red-data/flows.json  3 แท็บ: MQTT Ingest (9 สาย), Ingest Monitor,
│                             Master Data Form (เขตจ่ายน้ำ / DMA)
├── grafana/
│   ├── build_dashboards.py   generator ของ dashboard
│   ├── dashboards/           JSON 5 ไฟล์ (สร้างจาก generator)
│   └── provisioning/         datasource + dashboard provider
├── timescaledb/init.sql      เปิด extension เท่านั้น
└── legacy/                   generator รุ่นแรก เก็บไว้อ้างอิง
```
