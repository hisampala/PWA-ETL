# องค์ประกอบของระบบ

> **สรุปแบบอ่านง่าย**
>
> ระบบมี 7 ส่วน แต่ของจริงจะมีแค่ 6 เพราะ `simulator` คือตัวแทนของหน้างาน
> (PLC และ SCADA ของจริง) ที่ใส่มาเพื่อให้ทดสอบได้โดยไม่ต้องต่อของจริง
>
> ส่วนที่สำคัญที่สุดคือ `timescaledb` (ฐานข้อมูล) และ `etl` (ตัวคำนวณ)
> อีก 2 ส่วนเป็นเครื่องมือดูข้อมูล และ 2 ส่วนเป็นทางเข้าของข้อมูล
>
> ภาพรวมทั้งระบบสำหรับผู้บริหารอยู่ที่ [../README.md](../README.md)


นิยามอยู่ใน [`compose.yaml`](../../compose.yaml) ทั้งหมด

| service | image | พอร์ตที่เปิด | หน้าที่ |
|---|---|---|---|
| `mqtt5` | `eclipse-mosquitto:2` | 1883, 9001 | message broker |
| `timescaledb` | `timescale/timescaledb:latest-pg16` | 5432 | ฐานข้อมูลทั้งระบบ |
| `node-red` | `nodered/node-red:4.0` | 1880 | ชั้นรับข้อมูล + หน้าฟอร์ม |
| `etl` | build จาก `./etl` | — | transform ทั้งหมด |
| `grafana` | `grafana/grafana:11.3.0` | 3000 | dashboard |
| `pgweb` | `sosedoff/pgweb:0.16.2` | 127.0.0.1:8081 | ดู schema และรัน query (dev) |
| `simulator` | build จาก `./simulator` | — | จำลองหน้างาน (ของจริงไม่มี) |

ทุก service อยู่บน bridge network ชื่อ `etl-net` และคุยกันด้วยชื่อ service

---

## 1. `mqtt5` — message broker

**ทำอะไร** รับข้อความจากหน้างานและส่งต่อให้ผู้ที่ subscribe

**ทำไมต้องมี** แยกผู้ส่งออกจากผู้รับ หน้างานส่งได้โดยไม่ต้องรู้ว่าใครเก็บ
และ Node-RED restart ได้โดยหน้างานไม่ต้องรู้

**9 สายที่ subscribe**

| topic | เนื้อหา | ความถี่ |
|---|---|---|
| `scada/+/+/+/+/telemetry` | ค่าวัดเครื่องสูบ | 2 วินาที/เครื่อง |
| `scada/+/+/inlet/flow` | มาตรวัดน้ำทางเข้า DMA | 2 วินาที/DMA |
| `scada/+/+/+/level` | ระดับน้ำในถัง | 10 วินาที/ถัง |
| `scada/+/+/+/event` | เหตุการณ์และ alarm | ตามเหตุ |
| `wq/+/+/+/sample` | ผลวัดคุณภาพน้ำ | 60 วินาที/จุด |
| `ami/+/+/+/reading` | มาตรวัดน้ำผู้ใช้ | 120 วินาที |
| `billing/+/+/consumption` | ข้อมูลบิล | 120 วินาที |
| `cmms/workorder` | ใบสั่งงานซ่อม | ตามเหตุ |
| `asset/master` | ทะเบียนสินทรัพย์ | เมื่อเปลี่ยน |

**ค่าตั้งที่สำคัญ** (`config/mosquitto.conf`)

| ค่า | ตั้งไว้ | ผล |
|---|---|---|
| `allow_anonymous` | `false` | ต้องมี username/password ทุกการเชื่อมต่อ |
| `password_file` | `/mosquitto/config/pwfile` | รหัสผ่านอยู่ในไฟล์ ไม่ได้อยู่ใน image |
| `persistence` | `true` | เก็บสถานะลงดิสก์ที่ `data/mosquitto.db` |
| listener | 1883 (TCP), 9001 (WebSocket) | WebSocket ไว้ให้หน้าเว็บต่อตรงได้ |

**QoS ที่ใช้จริงคือ 1** ทั้งฝั่งส่ง (`MQTT_QOS` ค่าเริ่มต้น 1) และฝั่งรับ
ข้อความจึงส่งซ้ำได้ถ้าไม่ได้รับการตอบรับ ขณะที่การเชื่อมต่อยังอยู่

**พังแล้วเกิดอะไร** ข้อมูลใหม่ไม่เข้าระบบ ตัวเลขบน dashboard ค้างที่ค่าสุดท้าย
ข้อมูลที่อยู่ใน DB แล้วไม่หาย

**ข้อมูลช่วงที่ broker หรือ Node-RED ตายหายถาวร** เพราะ Node-RED ตั้ง
`cleansession: true` broker จึงไม่เก็บคิวข้อความไว้ให้ตอน subscriber หลุด
QoS 1 รับประกันการส่งซ้ำเฉพาะช่วงที่เชื่อมต่ออยู่ ไม่ใช่ช่วงที่หลุดไปแล้ว

แก้ได้ถ้าจำเป็น: ตั้ง `cleansession: false` พร้อม `sessionExpiry`
แลกกับที่ broker ต้องเก็บคิวบนดิสก์ และต้องกำหนดว่าคิวโตได้แค่ไหนก่อนทิ้ง

**Node-RED ต่อด้วย MQTT 3.1.1** (`protocolVersion: 4` ใน `flows.json`) ไม่ใช่ MQTT 5

แต่ **shared subscription ใช้ได้แล้ววันนี้** ทดสอบกับ broker ตัวจริงเมื่อ 2026-11-27
(image `eclipse-mosquitto:2` → mosquitto 2.1.4): subscribe `$share/g/<topic>`
ด้วย `-V 311` สองตัว แล้ว publish 10 ข้อความ ได้ผลแบ่งกัน **5 / 5**
ไม่ใช่ได้ครบทั้งคู่

```bash
docker exec scada-mqtt sh -c "
mosquitto_sub -h localhost -u myuser -P mypassword -V 311 -t '\$share/g3/test/split' -C 10 -W 8 &
mosquitto_sub -h localhost -u myuser -P mypassword -V 311 -t '\$share/g3/test/split' -C 10 -W 8 &
sleep 1; for i in \$(seq 10); do mosquitto_pub -h localhost -u myuser -P mypassword -t test/split -m \$i; done"
```

หมายความว่า **ขยาย Node-RED แนวราบได้โดยไม่ต้องเปลี่ยน protocol และไม่ต้องเปลี่ยน broker**
(การยอมรับ `$share` บน MQTT 3.1.1 เป็นส่วนขยายของ Mosquitto ไม่ใช่ข้อกำหนดของมาตรฐาน
ถ้าเปลี่ยน broker ต้องทดสอบซ้ำ)

**ไม่มี TLS** ยืนยันตัวตนด้วย username/password จาก `.env` ใช้ได้เฉพาะในเครือข่ายปิด

## 2. `timescaledb` — ฐานข้อมูลทั้งระบบ

**ทำอะไร** เก็บข้อมูลทั้ง 5 ชั้นและรันการแปลงข้อมูลเกือบทั้งหมด (SQL)

**ทำไม TimescaleDB ไม่ใช่ PostgreSQL ธรรมดา** 3 อย่างที่ได้มาฟรี

1. **hypertable** แบ่งตารางเป็น chunk ตามเวลาเอง query ช่วงสั้นไม่ต้องสแกนทั้งตาราง
2. **continuous aggregate** คำนวณค่าเฉลี่ยรายนาที/รายชั่วโมงไว้ล่วงหน้าและอัปเดตเอง
3. **compression + retention policy** บีบอัดและทิ้งข้อมูลเก่าตามนโยบาย ไม่ต้องเขียน cron

ทั้งสามข้อนี้ถ้าทำเองบน PostgreSQL ล้วนต้องเขียนและดูแลเอง

**ค่าตั้งที่สำคัญ** (ใน `compose.yaml`)

| ค่า | ตั้งไว้ | เหตุผล |
|---|---|---|
| `max_connections` | 200 | ETL ใช้ pool 32 + Grafana + Node-RED + pgweb |
| `shared_buffers` | 512MB | ขนาดที่พอดีกับ RAM 3.9 GB ที่มี |
| `work_mem` | 32MB | window function ของ job ต้องเรียงข้อมูลในหน่วยความจำ |
| `maintenance_work_mem` | 256MB | การบีบอัด chunk และสร้าง index |
| `timescaledb.max_background_workers` | 12 | 6 continuous aggregate + retention + compression |

**พังแล้วเกิดอะไร** ทั้งระบบหยุด Grafana ว่าง Node-RED เขียนไม่ได้
ETL job ล้มแล้วรอรอบถัดไป ข้อมูลที่เข้ามาช่วงนั้น**หาย** เพราะ Node-RED
ไม่มีคิวสำรองบนดิสก์ (ดู [05-failure-security.md](05-failure-security.md))

**ข้อมูลอยู่ที่** bind mount `./timescaledb_data` บนเครื่อง host
ไม่ใช่ named volume เพื่อให้สำรองและย้ายได้ง่าย แต่ **ไม่มีการสำรองอัตโนมัติ**

## 3. `node-red` — ชั้นรับข้อมูลและหน้าฟอร์ม

**ทำอะไร** 2 งานที่แยกกันชัดเจน

1. **ชั้นรับข้อมูล** subscribe 9 สาย → รวมเป็น batch → `INSERT` ลง `raw`
2. **หน้าฟอร์มข้อมูลหลัก** ให้ผู้กรอกแก้ข้อมูลเขตและ DMA เขียนลง log ของ `ops`

**flow ประกอบด้วย** 99 node: `mqtt in` 9, `join` 9 (ตัวรวม batch),
`function` 32, `postgresql` 15, ที่เหลือเป็น dashboard UI

**ขนาด batch ต่อสาย** ตั้งแยกตามอัตราข้อมูลของสายนั้น

| เพดาน | หมดเวลาที่ | ใช้กับสาย |
|---|---|---|
| 2,000 แถว | 1 วินาที | เครื่องสูบ |
| 2,000 แถว | 2 วินาที | AMI |
| 1,000 แถว | 1 วินาที | มาตรวัดน้ำทางเข้า DMA |
| 1,000 แถว | 2 วินาที | ถังเก็บน้ำ |
| 1,000 แถว | 3 วินาที | คุณภาพน้ำ |
| 500 แถว | 1–2 วินาที | เหตุการณ์, billing |
| 200 แถว | 2 วินาที | ใบสั่งงานซ่อม |
| 1 แถว | 1 วินาที | `asset/master` (ก้อนใหญ่ มาไม่บ่อย) |

**เงื่อนไขของ `join`**: ส่งต่อเมื่อครบจำนวน **หรือ** หมดเวลา อย่างใดถึงก่อน
ที่อัตราปัจจุบัน (เครื่องสูบ ~146 แถว/วินาที) **ตัวจับเวลาเป็นตัวที่ทำงานเสมอ**
เพดานจำนวนจึงเป็น headroom ไว้รองรับอัตราที่สูงขึ้น ไม่ใช่ค่าที่ใช้จริงทุกวัน

**ตัวเลขที่พิสูจน์ว่าการรวม batch จำเป็น**: ตอนเขียนทีละแถวที่ 100 DMA
Node-RED ยิง 250 คำสั่ง/วินาที หลังรวม batch เหลือ **<10 คำสั่ง/วินาที**
เหตุผลเต็ม: [ADR 0004](../planning/adr/0004-batch-ingest.md)

**งานที่ Node-RED ไม่ทำ (แก้เมื่อ 2026-11-27)** `mqtt in` ตั้ง `datatype: utf8`
จึงส่งข้อความเป็นข้อความดิบ ไม่ parse และไม่ stringify กลับ
ก่อนหน้านี้ตั้ง `datatype: json` แล้ว function ก็ `JSON.stringify` กลับทันที
ซึ่งเป็นงานซ้ำซ้อนทุกข้อความ

JSON ที่เสียถูกกันที่ฝั่ง SQL ด้วย `pg_input_is_valid(body, 'jsonb')`
(PostgreSQL 16 ขึ้นไป) แถวที่ parse ไม่ได้ถูกห่อเป็น
`{"_unparsed": ..., "_topic": ...}` ให้ ETL ส่งเข้า dead letter ต่อ
**ทั้ง batch จึงไม่ล้มเพราะข้อความเสียหนึ่งข้อความ**

ตัวนับต่อสายย้ายไปนับครั้งเดียวต่อ batch ที่ node `INSERT →`
ไม่ใช่อ่าน-เขียน flow context ทุกข้อความ

**พังแล้วเกิดอะไร** ข้อมูลที่ broker ส่งมาช่วงนั้นไม่มีใครรับ และ**หายถาวร**
หน้าฟอร์มใช้ไม่ได้ แต่ข้อมูลใน DB ไม่เสียหาย

## 4. `etl` — Python + pandas + ตัวจัดตารางงานที่เลือกได้

**ทำอะไร** เจ้าของการแปลงข้อมูลทั้งหมด 22 job ตั้งแต่ `stg` ถึง `mart`
และรัน SQL migration ตอน start (`RUN_MIGRATIONS=true`)

**ทำไม Python ไม่ใช่ SQL ล้วนหรือ dbt**

| งาน | ทำที่ไหน | เพราะ |
|---|---|---|
| แปลงชนิดและตรวจช่วงค่า | Python (pandas) | ต้องจัดการ JSON ที่รูปแบบไม่แน่นอน |
| คำนวณรวมและ window function | SQL | ข้อมูลอยู่ใน DB อยู่แล้ว ย้ายออกมาแพง |
| ตัดสินใจเชิงธุรกิจหลายเงื่อนไข | Python | อ่านง่ายกว่า `CASE` ซ้อน และ test ได้ |
| ลำดับและ watermark | Python | ต้องรู้ว่า job ไหนต้องมาก่อน |

**pandas ใช้ที่ชั้น stg เท่านั้น ไม่ใช้ที่ dw หรือ mart**

| ชั้น | ใช้อะไร | เพราะ |
|---|---|---|
| `raw` → `stg` | pandas | งานคือตีความ JSON ทีละก้อน ขนาดถูกกั้นด้วย `batch_size` |
| `stg` → `dw` | SQL | window 90 ค่าวัด + join dimension บนข้อมูลหลายล้านแถว |
| `dw` → `mart` | SQL | เป็นการรวมยอดบนข้อมูลที่อยู่ใน DB แล้ว |

เส้นแบ่งอยู่ที่ขนาดข้อมูลที่ต้องขนข้ามสาย วัดเมื่อ 2026-11-29: คำสั่งเดียวของ
`load_fact_pump_telemetry` กิน 2,251,866 แถวต่อ 373 รอบ ขนาดนั้นเข้า DataFrame
ไม่ได้บนโควตา 4 GB ส่วนชั้น stg ทำทีละ 5,000 แถว คือไม่กี่ MB

**pipeline ของชั้น stg**

| ไฟล์ | หน้าที่ |
|---|---|
| [`transform/pipeline.py`](../../etl/etl/transform/pipeline.py) | โครง step: รับ DataFrame คืน DataFrame ห้ามลบแถว |
| [`transform/transforms.py`](../../etl/etl/transform/transforms.py) | 7 step ที่ทำงานจริง สร้างจาก `KIND_SPECS` |
| [`core/bulkload.py`](../../etl/etl/core/bulkload.py) | ส่งทั้ง batch ด้วยคำสั่งเดียวผ่าน `unnest` |
| [`transform/quality.py`](../../etl/etl/transform/quality.py) | ฉบับอ้างอิงของกฎทุกข้อ ยังอยู่ ไม่ได้ถูกแทน |
| [`transform/parity.py`](../../etl/etl/transform/parity.py) | เทียบสองทางว่าให้ผลตรงกัน (`make parity`) |

การปฏิเสธแถวทำด้วยการเขียนเหตุผลลงคอลัมน์ `_reject` ไม่ใช่ลบแถวออกจาก DataFrame
`Pipeline.run` ตรวจว่าจำนวนแถวเข้าและออกของทุก step เท่ากัน ถ้าไม่เท่าจะ raise
เหตุผลคือ dead letter ต้องได้แถวที่ถูกปฏิเสธครบ ไม่หายไปกลางทาง

**ตัวจัดตารางงาน เลือกได้ด้วย `ORCHESTRATOR`**

| ค่า | ตัวจัดตารางงาน | ได้อะไร | เสียอะไร |
|---|---|---|---|
| `apscheduler` (ค่าเริ่มต้น) | [`orchestration/scheduler.py`](../../etl/etl/orchestration/scheduler.py) | เบา ไม่มี service เพิ่ม | ไม่มีประวัติการรัน ไม่มีหน้าจอ |
| `prefect` | [`orchestration/flows.py`](../../etl/etl/orchestration/flows.py) | ประวัติ retry หน้าจอ DAG | ต้องมี service เพิ่ม + แรม |

ทั้งสองทางเรียก job ชุดเดียวกันจาก `JOBS` ด้วยคาบเดียวกัน และบันทึกลง
`ops.etl_run` กับ `ops.watermark` เหมือนกัน **Prefect ไม่ใช่ที่เก็บสถานะของ ETL**
ถ้า Prefect หายไป ข้อมูลและ watermark ยังอยู่ครบ สลับกลับด้วย `make prefect-down`

เหตุผลเต็ม: [ADR 0002](../planning/adr/0002-python-owns-transform.md)

**ตั้งค่าที่สำคัญ**

| ค่า | ค่าเริ่มต้น | ผล |
|---|---|---|
| `PG_POOL_MAX` | 32 | น้อยกว่านี้จะได้ `PoolTimeout` เพราะ 22 job แย่งคิว |
| `SCHED_STAGE_SECONDS` | 10 | ความถี่ของ `raw → stg` |
| `SCHED_FACT_SECONDS` | 10 | ความถี่ของ `stg → dw` |
| `SCHED_MART_SECONDS` | 300 | ความถี่ของ `dw → mart` |
| `SCHED_DQ_SECONDS` | 180 | ความถี่ของการตรวจคุณภาพข้อมูล |

ทุก job ตั้ง `max_instances=1` (ไม่ซ้อนตัวเอง), `coalesce=True`
(ถ้าค้างแล้วคิวทับกันให้ยุบเป็นครั้งเดียว) และมี `jitter` กระจายเวลา
ไม่ให้ job ยิง DB พร้อมกันหมด

ฝั่ง Prefect ใช้ `PREFECT_RUN_LIMIT` (ค่าเริ่มต้น 4) กั้นจำนวน flow run ที่รัน
พร้อมกัน แทนบทบาทของ `max_instances` รวมทั้ง pipeline เพราะเครื่องนี้มี 2 vCPU
และวัดแล้วว่าใช้เต็มกำลัง (2.07 core จาก 2 core เมื่อ 2026-11-29)

**source map เข้า container แบบ read-only** (`./etl/etl:/app/etl:ro`)
แก้โค้ดแล้ว `make restart s=etl` เห็นผลทันทีตอน dev ไม่ต้อง build ใหม่

**พังแล้วเกิดอะไร** ข้อมูลยังเข้า `raw` ต่อเนื่อง (ไม่หาย) แต่ไม่มีใครส่งต่อไปชั้นถัดไป
`mart` ค้างที่ค่าเดิม dashboard แสดงข้อมูลเก่า
**ฟื้นเองได้ทั้งหมด** เมื่อ container กลับมา เพราะ watermark จำไว้ว่าค้างที่ไหน
นี่คือผลตรงของการออกแบบให้ทุกขั้น idempotent

## 5. `grafana` — dashboard

**ทำอะไร** 5 dashboard อ่านจาก `mart` เท่านั้น

| dashboard | ตอบเรื่อง |
|---|---|
| 01 network ops | สถานะ DMA และ alarm ตอนนี้ |
| 02 NRW water balance | น้ำสูญเสียและ DMA ที่ควรสำรวจ |
| 03 quality & service | คุณภาพน้ำและระดับบริการ |
| 04 asset & energy | เครื่องสูบ พลังงาน การซ่อม |
| 05 pipeline & DQ | สุขภาพของ pipeline เอง |

dashboard ทั้งหมดเป็นไฟล์ JSON ใน `grafana/dashboards/` ที่ provision อัตโนมัติ
และ**สร้างจาก `grafana/build_dashboards.py`** ไม่ได้แก้ด้วยมือบนหน้าเว็บ
(การแก้บนหน้าเว็บจะหายเมื่อ container สร้างใหม่)

`GF_DASHBOARDS_MIN_REFRESH_INTERVAL: 2s` อนุญาตให้รีเฟรชเร็วถึง 2 วินาที
ซึ่งเป็นไปได้เพราะ view อ่านจาก continuous aggregate ไม่ใช่ fact ดิบ

**พังแล้วเกิดอะไร** ไม่มีใครเห็นตัวเลข แต่ข้อมูลยังไหลและยังคำนวณปกติ
เป็น service ที่กระทบน้อยที่สุดเมื่อตาย

## 6. `pgweb` — เครื่องมือ dev

**ทำอะไร** ดู schema และรัน query บน browser

**ตั้งเป็น read-only และผูกกับ 127.0.0.1 เท่านั้น** เพราะ 2 เหตุผล

1. pgweb **ไม่มีระบบ login** และต่อ DB ด้วยสิทธิ์เต็ม
2. การแก้ตารางด้วยมือจะทำให้ `mart` ที่คำนวณไว้ไม่ตรงกับ `fact` แบบเงียบ ๆ

เปิดสิทธิ์เขียนได้ด้วย `PGWEB_FLAGS=` (ค่าว่าง) ใน `.env` แต่ไม่ควรทำ
นอกจากตอนแก้ปัญหาและรู้ว่ากำลังทำอะไร

## 7. `simulator` — ตัวแทนหน้างาน

**ของจริงไม่มี service นี้** ถูกแทนด้วย PLC, RTU และ SCADA ที่ส่ง MQTT เข้ามาเอง

**ทำอะไร** จำลองฟิสิกส์ของระบบประปา 100 DMA: แรงดัน การไหล การสึกหรอของเครื่องสูบ
น้ำรั่วที่โตขึ้น ท่อแตก คลอรีนที่สลายตัว มาตรวัดน้ำผู้ใช้ และ**ข้อมูลสกปรก**

**ตัวแปรที่ทำให้ทดสอบได้เร็ว**

| env | ค่าเริ่มต้น | ทำอะไร |
|---|---|---|
| `SIM_WEAR_ACCEL` | 1500 | เร่งการเสื่อมของเครื่องสูบ (1 = เวลาจริง) |
| `SIM_LEAK_ACCEL` | 1500 | เร่งการโตของน้ำรั่ว |
| `SIM_CHAOS` | 1 | ความแรงของข้อมูลสกปรก (0 = สะอาดสมบูรณ์) |
| `SIM_DROPOUT_RATE` | 0.0006 | สัดส่วนข้อความที่หายไป |
| `SIM_SENSOR_FAULT_RATE` | 0.0004 | สัดส่วนเซ็นเซอร์ที่ส่งค่าเพี้ยน |
| `DMA_COUNT` | 100 | ขนาดระบบที่จำลอง |

**ตัวสุดท้ายสำคัญที่สุดต่อสถาปัตยกรรม** `DMA_COUNT` คือปุ่มเดียวที่เปลี่ยน
ภาระของทั้งระบบ ใช้ทดสอบว่าสถาปัตยกรรมรับได้ถึงไหน

**ข้อมูลสกปรกไม่ใช่ของตกแต่ง** เป็นสิ่งที่ทำให้ชั้นตรวจคุณภาพข้อมูลมีอะไรให้ตรวจ
ถ้าตั้ง `SIM_CHAOS=0` ตัวเลข DQ จะสวยทั้งหมดและไม่ได้พิสูจน์อะไร

---

## ลำดับการเริ่มระบบ

```
timescaledb (healthy)  ──┬──►  node-red
                         ├──►  etl  (รัน migration ก่อน แล้วเริ่ม scheduler)
                         ├──►  grafana
                         └──►  pgweb

mqtt5 (started)  ──┬──►  node-red
                   └──►  simulator
```

`node-red` และ `etl` รอ `timescaledb` ผ่าน healthcheck (`pg_isready`)
ไม่ใช่แค่รอให้ container start เพราะ PostgreSQL ใช้เวลาอีกหลายวินาที
หลัง container ขึ้นจึงจะรับ connection ได้

`simulator` รอแค่ให้ broker start ไม่รอ healthcheck
เพราะถ้าส่งไม่ได้จะ retry เองและไม่มีใครเสียหาย

## คำสั่งที่ใช้บ่อย

```bash
make up            # เริ่มทุก service
make ps            # สถานะ container
make logs-etl      # log ของ ETL
make status        # สรุปสุขภาพ pipeline + สถานะ job ทุกตัว
make restart s=etl # restart service เดียว
make down          # หยุดทุก service (ข้อมูลยังอยู่)
```
