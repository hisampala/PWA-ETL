# ETL (Python)

คู่มือโค้ดของ service `etl` อ่านไฟล์นี้ก่อนแก้อะไรใน `etl/etl/`
ภาพรวมของทั้งระบบอยู่ที่ [README หลัก](../README.md) และเหตุผลของการออกแบบอยู่ที่ [docs/planning/adr](../docs/planning/adr/)

## 1. ทำอะไร

ยกข้อมูลที่ Node-RED เขียนลง `raw` ขึ้นทีละชั้นจนถึง `mart` ที่ Grafana อ่าน

```
raw  ──stage──▶  stg  ──load_*──▶  dw  ──build_*──▶  mart  ──▶  Grafana
 ดิบ            แปลงชนิด +          star schema      สรุปให้คน
 (JSONB)        ตรวจคุณภาพ          dim + fact        ตัดสินใจ
                ตัดซ้ำ
```

| ชั้น | ทำอะไร | ภาษา | โฟลเดอร์ |
|---|---|---|---|
| raw → stg | แกะ JSON เป็นคอลัมน์ ตรวจ 8 flag คุณภาพ ตัดข้อมูลซ้ำ | pandas | `jobs/stage/` |
| stg → dw | ผูก dimension คำนวณค่าทางวิศวกรรม โหลด fact | SQL | `jobs/dw/` |
| dw → mart | water balance, NRW, ILI, MNF, จัดอันดับท่อรั่ว/เครื่องสูบ | SQL + Python | `jobs/mart/` |
| ตรวจคุณภาพ | ตรวจระดับตาราง บันทึกลง `ops.dq_result` | SQL | `jobs/quality/` |

## 2. โครงโฟลเดอร์

หลักการจัด: **โฟลเดอร์ = กลุ่มงาน, ไฟล์ = หนึ่งงาน** ถ้าไฟล์ไหนมีหลายงานที่ไม่เกี่ยวกัน ให้แยก

```
etl/
├── sql/                       migration 000–021 รันทุกครั้งที่ start (ต้องรันซ้ำได้)
└── etl/
    ├── main.py                จุดเริ่มของ service เลือกตัวจัดตารางงานตาม ORCHESTRATOR
    ├── cli.py                 สั่งรัน job เดี่ยวด้วยมือ (dev / backfill)
    │
    ├── core/                  โครงที่ทุกอย่างใช้ร่วมกัน ห้าม import จาก jobs/
    │   ├── config.py            ค่าตั้งทั้งหมด (env) + ช่วงค่าที่ยอมรับของแต่ละค่าวัด
    │   ├── db.py                connection pool + transaction
    │   ├── runlog.py            watermark, ops.etl_run, dead letter, ขอบบนของ batch
    │   ├── migrate.py           รัน SQL migration + backfill continuous aggregate
    │   ├── bulkload.py          ส่ง DataFrame ลงตารางด้วยคำสั่งเดียว (unnest)
    │   └── logging_setup.py
    │
    ├── transform/             กฎและการแปลงข้อมูล ไม่แตะ database (ยกเว้น parity)
    │   ├── quality.py           กฎคุณภาพ 8 flag ฉบับอ้างอิง ทำทีละแถว
    │   ├── transforms.py        กฎชุดเดียวกัน ฉบับที่รันจริง ทำทั้ง batch ด้วย pandas
    │   ├── pipeline.py          โครง step: รับ DataFrame คืน DataFrame ห้ามลบแถว
    │   └── parity.py            เทียบ quality.py กับ transforms.py (make parity)
    │
    ├── orchestration/         ใครสั่งให้ job รัน
    │   ├── scheduler.py         ตารางเวลา APScheduler (ค่าเริ่มต้น)
    │   └── flows.py             Prefect flow + deployment (ORCHESTRATOR=prefect)
    │
    └── jobs/                  งานจริง ลำดับของ JOBS ใน __init__.py คือลำดับที่ข้อมูลไหล
        ├── __init__.py          ทะเบียน JOBS (ที่เดียว)
        ├── stage/               raw → stg
        │   ├── feeds.py           นิยาม 5 สายข้อมูลวัด (ตารางต้นทาง/ปลายทาง/คอลัมน์)
        │   ├── measures.py        job ของ 5 สายนั้น (ใช้ตัวช่วยกลางตัวเดียว)
        │   ├── billing.py         น้ำจำหน่ายรายชั่วโมง
        │   ├── events.py          เหตุการณ์ / alarm
        │   └── work_orders.py     ใบสั่งงานซ่อม
        ├── dw/                  stg → dw
        │   ├── dimensions/
        │   │   ├── load.py          feed asset master → dim_* (SCD1 / SCD2)
        │   │   └── manual_master.py นำคำขอจากฟอร์ม (raw.manual_master) ไปใช้กับ dim_*
        │   └── facts/             หนึ่งไฟล์ต่อหนึ่ง fact: SQL + job อยู่ด้วยกัน
        │       ├── pump.py  dma_flow.py  water_quality.py  reservoir.py
        │       ├── meter_readings.py  alarm_episodes.py  work_orders.py
        │       ├── hourly.py        พลังงานรายชั่วโมง + water balance ของ DMA
        │       └── _common.py       batch_window(), finish() ที่ทุก fact ใช้
        ├── mart/                dw → mart
        │   ├── core_marts/        mart ที่ทำด้วย SQL: หนึ่งไฟล์ต่อหนึ่ง mart
        │   │   ├── build.py         ตัวสั่งรัน (ช่วงเวลา ลำดับ) build_core_marts
        │   │   └── nrw_daily.py  service_level.py  water_quality.py  device_health.py
        │   │       energy_performance.py  alarm_pareto.py  reliability.py  customer_meter.py
        │   └── insights/          mart ที่ต้องหาความชัน/ถ่วงน้ำหนัก ทำด้วย Python
        │       ├── leakage.py       DMA ไหนควรสำรวจท่อรั่วก่อน
        │       ├── maintenance.py   เครื่องสูบตัวไหนควรซ่อมก่อน
        │       └── _math.py         slope(), round_or_none(), days_since()
        └── quality/             ตรวจคุณภาพระดับตาราง
            ├── definitions.py     นิยาม check (CHECKS)
            ├── daily.py           สรุปรายวัน
            └── run.py             run_quality_checks
```

ขึ้นต้นด้วย `_` = ตัวช่วยภายในโฟลเดอร์นั้น ไม่ใช่ job

## 3. อยากแก้เรื่องนี้ ไปที่ไหน

| ต้องการ | ไปที่ |
|---|---|
| ปรับช่วงค่าที่ยอมรับ / เกณฑ์คุณภาพน้ำ / ค่า tuning | `core/config.py` (ค่าที่ปรับได้ใช้ env, ดู `.env.example`) |
| เพิ่มหรือแก้กฎคุณภาพระดับแถว | `transform/quality.py` **และ** `transform/transforms.py` แล้วรัน `make parity` |
| เปลี่ยนวิธีแปลง raw → stg ของสายวัด | `jobs/stage/feeds.py` (คอลัมน์) / `transform/transforms.py` (กฎ) |
| แก้สูตรคำนวณของ fact (health index, anomaly, พลังงาน) | `jobs/dw/facts/<fact>.py` → ค่า `*_SQL` |
| แก้สูตร NRW / ILI / MNF / ระดับบริการ | `jobs/mart/core_marts/<mart>.py` |
| แก้การจัดอันดับท่อรั่ว / เครื่องสูบ | `jobs/mart/insights/leakage.py` / `maintenance.py` |
| แก้ตรรกะ dimension (SCD2, คุณสมบัติที่ติดตาม) | `jobs/dw/dimensions/load.py` |
| แก้กฎการรับค่าจากฟอร์มข้อมูลหลัก | `jobs/dw/dimensions/manual_master.py` |
| เพิ่ม check คุณภาพระดับตาราง | `jobs/quality/definitions.py` |
| เปลี่ยนความถี่ที่ job รัน | `orchestration/scheduler.py` **และ** `orchestration/flows.py` (`JOB_INTERVALS`) |
| เพิ่มตาราง / คอลัมน์ / index | ไฟล์ migration ใหม่ใน `etl/sql/` (หมายเลขถัดไป) |

## 4. job ทำงานอย่างไร

ทุก job หน้าตาเหมือนกัน:

```python
def load_fact_xxx() -> None:
    job = "load_fact_xxx"
    with runlog.job_run(job) as ctx:                      # เปิด/ปิดแถวใน ops.etl_run
        watermark = runlog.read_window(job, grace_seconds=5)   # จุดที่อ่านถึงรอบก่อน (ถอยหลังเผื่อข้อมูลมาช้า)
        hi, read = batch_window(job, "stg.xxx", watermark)     # ขอบบนของรอบนี้ (ด้วย timestamp ไม่ใช่ LIMIT)
        if hi is None:
            return                                              # ไม่มีข้อมูลใหม่
        with db.transaction() as conn:
            written = conn.execute(SQL, {...}).rowcount or 0    # SQL เดียว ทำฝั่ง database
        finish(ctx, job, hi, read, written)                     # ขยับ watermark ไปข้างหน้าเท่านั้น
```

กฎที่ต้องเข้าใจก่อนแก้:

- **idempotent**: รันซ้ำกี่รอบก็ได้ผลเดิม (`ON CONFLICT`) เพราะ retry และ restart เกิดได้ทุกเมื่อ
- **watermark ขยับไปข้างหน้าอย่างเดียว** (`GREATEST`) ล้างด้วย `make reset-watermarks` เพื่อประมวลผลใหม่ทั้งหมด
- **ขอบ batch ใช้ timestamp ไม่ใช่ `LIMIT`** เพราะ `LIMIT` ตัดกลางกลุ่มแถวที่ timestamp เท่ากันได้ ทำให้ cursor ค้างโดย job ยังรายงาน SUCCESS (เกิดจริง 12.6 ชม. ใน `load_fact_pump_telemetry`) ดู `runlog.batch_bound`
- **ค่าที่ไม่มี = unknown ไม่ใช่ fail** NULL ไม่เข้าตัวหารของ compliance, `MNF`/`ILI` เป็น NULL ไม่ใช่ 0 เมื่อข้อมูลไม่พอ
- **แถวที่ไม่มี asset code / ts / msg_id ไปที่ `ops.dead_letter`** ไม่หายเงียบ

## 5. ทะเบียน job (22 ตัว เรียงตามลำดับที่ข้อมูลไหล)

| ชั้น | job | ไฟล์ | คาบ (วินาที) |
|---|---|---|---|
| raw→stg | `stage_pump_telemetry` `stage_dma_flow` `stage_events` | `stage/measures.py` · `stage/events.py` | `SCHED_STAGE_SECONDS` (10) |
| raw→stg | `stage_reservoir` | `stage/measures.py` | 30 |
| raw→stg | `stage_water_quality` `stage_ami_readings` `stage_dma_billing` `stage_work_orders` | `stage/measures.py` · `billing.py` · `work_orders.py` | 60 |
| stg→dw | `load_dimensions` | `dw/dimensions/load.py` | `SCHED_DIM_SECONDS` (30) |
| stg→dw | `register_unknown_devices` | `dw/dimensions/load.py` | 300 |
| stg→dw | `load_fact_pump_telemetry` `load_fact_dma_flow` | `dw/facts/pump.py` · `dma_flow.py` | `SCHED_FACT_SECONDS` (10) |
| stg→dw | `load_fact_reservoir` | `dw/facts/reservoir.py` | 30 |
| stg→dw | `load_fact_water_quality` `load_fact_meter_readings` | `dw/facts/water_quality.py` · `meter_readings.py` | 60 |
| stg→dw | `load_alarm_episodes` | `dw/facts/alarm_episodes.py` | `SCHED_EPISODE_SECONDS` (60) |
| stg→dw | `load_work_orders` | `dw/facts/work_orders.py` | 120 |
| stg→dw | `load_hourly_facts` | `dw/facts/hourly.py` | `SCHED_HOURLY_SECONDS` (120) |
| dw→mart | `build_core_marts` `build_leakage_candidates` `build_maintenance_priority` | `mart/core_marts/build.py` · `mart/insights/` | `SCHED_MART_SECONDS` (300) |
| ตรวจ | `run_quality_checks` | `quality/run.py` | `SCHED_DQ_SECONDS` (180) |

ค่าในวงเล็บคือค่าเริ่มต้น `.env` ของเครื่องนี้อาจตั้งต่างออกไป (เช่น `SCHED_FACT_SECONDS=3`)

## 6. วิธีเพิ่มของใหม่

**เพิ่ม fact ใหม่**

1. migration ใหม่ใน `etl/sql/` สร้างตาราง (ต้องรันซ้ำได้: `IF NOT EXISTS`)
2. สร้าง `jobs/dw/facts/<ชื่อ>.py`: ใส่ `*_SQL` กับฟังก์ชัน job ตามแบบข้อ 4 ใช้ `batch_window` / `finish` จาก `_common.py`
3. export ใน `jobs/dw/facts/__init__.py`
4. ใส่ใน `JOBS` ที่ `jobs/__init__.py` (**ตำแหน่งสำคัญ** = ลำดับที่ข้อมูลไหล)
5. ใส่คาบใน `orchestration/scheduler.py` และ `orchestration/flows.py` (`JOB_INTERVALS`, `LAYERS`, `JOB_DESCRIPTIONS`)
6. `make restart s=etl` แล้ว `make etl-job j=<ชื่อ>` ตรวจผล

**เพิ่ม mart ใหม่ (SQL)**: สร้าง `jobs/mart/core_marts/<mart>.py` ใส่ `*_SQL` แล้วเรียกใน `build.py`
**เพิ่มสายข้อมูลวัดใหม่ (raw→stg)**: เพิ่มรายการใน `FEEDS` ที่ `jobs/stage/feeds.py` และฟังก์ชัน `stage_*` ใน `measures.py`

## 7. คำสั่งที่ใช้บ่อย

```bash
make etl-job j=build_core_marts   # รัน job เดียว
make etl-once                     # รันทุก job หนึ่งรอบตามลำดับ
make parity                       # ตรวจว่า transform ตรงกับฉบับอ้างอิง (ต้องผ่านก่อน commit การแก้กฎ)
make status                       # สุขภาพ pipeline + แถวต่อชั้น + cursor ที่ค้าง
make restart s=etl                # แก้ Python แล้วโหลดใหม่ ไม่ต้อง build (source mount อยู่)
make prefect                      # เปิด Prefect UI (http://localhost:4200)
```

## 8. ทดสอบ

ไม่มี unit test `make parity` คือ gate ของกฎระดับแถว ส่วน job อื่นตรวจด้วย
`make etl-job j=...` แล้วดู `ops.etl_run` (`make status`) ถ้า job รายงาน SUCCESS แต่ watermark ไม่ขยับ จะขึ้น `ค้าง` ใน `make status`
