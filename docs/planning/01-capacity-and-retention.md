# 01 · เพิ่มทรัพยากรและลดอายุข้อมูล

**ขนาด** S · **ขึ้นกับ** ไม่มี · **สถานะ** ⬜ ยังไม่เริ่ม

งานนี้ไม่มีการเขียนโค้ดใหม่ แต่ต้องทำก่อนงานอื่นทั้งหมด

## ปัญหา

### 1. job ช้า — แก้แล้ว ไม่ใช่ CPU และไม่ใช่ดิสก์ (ปิดข้อนี้ 2026-11-27)

> **แก้ข้อนี้เมื่อ 2026-11-27** เดิมเขียนว่า "CPU เต็ม" โดยอ้างตัวเลข 215%
> จาก `docker stats` วัดซ้ำด้วยเวลา CPU สะสมจริงแล้วได้ **~82% จาก 200%**
> (สูงสุดที่วัดได้ 148% ตอนไล่ backlog) ดู
> [`00-current-state.md`](00-current-state.md) หัวข้อการใช้ CPU

**สาเหตุคือคำสั่ง SQL เดียว ไม่ใช่ขนาดเครื่อง** `DQ_DAILY_SQL` สแกน
`raw` + `stg` + `dw` ย้อนหลัง 2 วัน (4.8 ล้านแถว) ทุก 180 วินาที
ซ้อนด้วย `dw.date_sk_at()` ที่แพงกว่านิพจน์ตรง 5–7 เท่า และฟังก์ชันที่เป็น
`PARALLEL UNSAFE` ทั้งไฟล์ ทำให้ใช้ parallel plan ไม่ได้

วัดแล้วตัดดิสก์ออก: wait event ของ Postgres 90% เป็น CPU ไม่ใช่ I/O และ
`pg_test_fsync` ให้ 1,960 ops/s ซึ่งพอใช้

**ผลหลังแก้** `run_quality_checks` 28,271 ms → **1,048 ms**
รายละเอียดทั้งหมดอยู่ที่ [`00-current-state.md`](00-current-state.md)

**การเพิ่ม CPU จึงเป็นเรื่อง headroom ไม่ใช่การแก้คอขวด** ยังทำได้และมีประโยชน์
กับ job ที่มาเป็นก้อน (บีบอัด chunk, `make rebuild-marts`) แต่ไม่ใช่งานที่ต้องทำก่อน

### 2. อายุข้อมูลกว้างเกินไปสำหรับระดับจังหวัด

ที่ 255 msg/s ชั้น `raw` เก็บ 7 วันกิน 100 GB และชั้น `stg` เก็บ 14 วันกิน 123 GB
รวมสองชั้นนี้ 223 GB จาก 531 GB ทั้งหมด ทั้งที่หน้าที่ของสองชั้นนี้คือรองรับการ replay
ตอนเกิดเหตุ ไม่ใช่เก็บเป็นประวัติ ประวัติอยู่ที่ `dw` ซึ่งบีบอัดแล้ว

## สิ่งที่ต้องทำ

### 1.0 วัด I/O ✅ ทำแล้ว 2026-11-27 — ดิสก์ไม่ใช่คอขวด

ผลที่ได้: wait event 90% เป็น CPU · `pg_test_fsync` 1,960 ops/s (510 µs/op) ·
เขียนต่อเนื่อง bind mount 75.1 MB/s, named volume 156.9 MB/s

**ข้อที่ยังจริง** named volume เร็วกว่า bind mount 2.1 เท่า และการอ่านไฟล์เล็ก
จำนวนมากบน bind mount ช้าจริง (Node-RED บูต 11 นาที) จึงยังควรย้าย
`timescaledb_data` และ `node-red-data/node_modules` ไปเป็น named volume
แต่เป็นงานปรับปรุง ไม่ใช่การแก้คอขวด

คำสั่งที่ใช้วัด เก็บไว้ให้วัดซ้ำได้

```bash
# I/O ที่ container อ่าน-เขียนจริง เทียบกับเวลาที่ job ใช้
docker stats --no-stream --format '{{.Name}} {{.BlockIO}}' scada-timescaledb scada-etl

# เวลาที่ Postgres รอ I/O แยกจากเวลาที่ใช้ CPU
docker exec scada-timescaledb psql -U scada_user -d scada_db -c \
  "SELECT wait_event_type, wait_event, count(*) FROM pg_stat_activity
    WHERE state = 'active' GROUP BY 1,2 ORDER BY 3 DESC;"

# ทดสอบเขียนบน volume ที่ Postgres ใช้จริง
docker exec scada-timescaledb sh -c \
  "dd if=/dev/zero of=/var/lib/postgresql/data/iotest bs=1M count=512 oflag=direct; \
   rm /var/lib/postgresql/data/iotest"
```

ถ้าผลชี้ว่าดิสก์ช้า ทางแก้คือย้าย `timescaledb_data` จาก bind mount ไปเป็น
named volume (เร็วกว่าบน Docker Desktop เพราะไม่ผ่านชั้น sharing ของ host)
หรือย้ายไปรันบนเครื่อง Linux ที่ไม่มีชั้นนี้ ซึ่งทั้งสองทางไม่ต้องซื้อ CPU เพิ่ม

### 1.1 เพิ่มทรัพยากรที่จัดสรรให้ Docker (headroom ไม่ใช่การแก้คอขวด)

Docker Desktop → Settings → Resources

| ค่า | ตอนนี้ | ที่เสนอ |
|---|---|---|
| CPU | 2 | 6–8 |
| Memory | 3.9 GB | 8–12 GB |
| Swap | — | 2 GB |
| Disk image | — | ≥ 100 GB สำหรับ dev |

ถ้าเครื่องไม่มี CPU ให้ ให้ลด `DMA_COUNT` ลงแทน เช่น `DMA_COUNT=25`
ซึ่งเหลือราว 60 msg/s และยังเห็นพฤติกรรมของระบบครบทุกอย่าง

### 1.2 เพิ่ม shared_buffers ของ TimescaleDB ตามแรมที่ได้

`compose.yaml` → service `timescaledb` → `command`

```yaml
- -c
- shared_buffers=512MB      # ตอนนี้ — เปลี่ยนเป็น 25% ของแรมที่จัดสรร
- -c
- work_mem=32MB             # window function ของ fact job ใช้ค่านี้
- -c
- maintenance_work_mem=256MB
```

ถ้าให้แรม 12 GB → `shared_buffers=3GB`, `work_mem=64MB`, `maintenance_work_mem=512MB`

### 1.3 ลดอายุข้อมูลชั้น raw และ stg

แก้ `etl/sql/008_retention.sql`

| ชั้น | ตาราง | จาก | เป็น | เหตุผล |
|---|---|---|---|---|
| raw | `pump_telemetry`, `dma_flow`, `reservoir` | 7 วัน | **2 วัน** | replay เหตุที่เกิดเมื่อวานพอแล้ว เกินกว่านั้นไปดูที่ `stg` |
| raw | `device_event` | 30 วัน | **7 วัน** | event ถูกส่งต่อไป `fact_alarm_episode` แล้ว |
| raw | `water_quality` | 30 วัน | **7 วัน** | ผลคุณภาพน้ำตัวจริงอยู่ที่ `dw` เก็บ 5 ปี |
| raw | `ami_reading` | 90 วัน | **14 วัน** | ค่าอ่านมาตรตัวจริงอยู่ที่ `fact_meter_reading_hourly` |
| stg | `pump_telemetry`, `dma_flow`, `reservoir` | 14 วัน | **3 วัน** | ทุกแถวถูกส่งต่อไป `dw` ภายในไม่กี่วินาที |
| stg | `water_quality` | 60 วัน | **7 วัน** | เหมือนกัน |
| stg | `ami_reading` | 90 วัน | **14 วัน** | เหมือนกัน |
| dw | `fact_pump_telemetry`, `fact_dma_flow`, `fact_reservoir` | บีบอัดที่ 3 วัน | **บีบอัดที่ 1 วัน** | ข้อมูลที่มาช้าสุดช้าแค่ 3 นาที ไม่ต้องรอ 3 วัน |

**ห้ามลด** `dw.fact_water_quality` ที่เก็บ 5 ปี — เป็นหลักฐานทางกฎหมาย
**ห้ามลด** `dw.fact_pump_telemetry` และ `fact_dma_flow` ที่เก็บ 365 วัน — ต้องเทียบปีต่อปี

ผลที่คาดที่ 255 msg/s:

| ชั้น | ตอนนี้ | หลังแก้ |
|---|---|---|
| raw | 100 GB | 29 GB |
| stg | 123 GB | 26 GB |
| dw ยังไม่บีบอัด | 28 GB | 9 GB |
| dw บีบอัด | 280 GB | 298 GB |
| **รวม** | **531 GB** | **362 GB** (−32%) |

### 1.4 ยืนยันอัตราการบีบอัดของจริง

ตัวเลข 362 GB คำนวณด้วยอัตราบีบ 12 เท่า ซึ่งเป็นค่าที่สมเหตุสมผลสำหรับข้อมูลวัด
ที่เรียงตามเวลา แต่ยังไม่ได้วัดของจริงเพราะ chunk แรกยังไม่ถูกบีบอัด

รันระบบต่อให้ครบ 3 วัน แล้ววัด

```sql
SELECT hypertable_name,
       pg_size_pretty(before_compression_total_bytes) AS ก่อนบีบ,
       pg_size_pretty(after_compression_total_bytes)  AS หลังบีบ,
       round(before_compression_total_bytes::numeric
             / NULLIF(after_compression_total_bytes, 0), 1) AS อัตราบีบ
  FROM timescaledb_information.hypertable_compression_stats
 WHERE after_compression_total_bytes > 0;
```

ถ้าอัตราบีบต่ำกว่า 8 เท่า ให้ทบทวน `compress_segmentby` ใน `008_retention.sql`
ตอนนี้ตั้ง segment ตาม `device_sk` / `dma_sk` / `point_sk` ซึ่งถูกต้องตามหลัก
(segment ตามคอลัมน์ที่ query กรองบ่อย)

## เกณฑ์ว่างานเสร็จ

- [ ] วัด I/O แล้วรู้ว่าดิสก์เป็นคอขวดหรือไม่ (ข้อ 1.0)
- [ ] `docker info` แสดง ≥ 6 vCPU
- [ ] เวลา CPU สะสมจาก `/sys/fs/cgroup/cpu.stat` ขณะรับ 250 msg/s
      แสดงผลรวมต่ำกว่า 70% ของที่มี (ห้ามใช้ `docker stats` วัดข้อนี้ ค่าแกว่งเกินไป)
- [ ] ไม่มี job ใดใช้เวลาเกิน 10 วินาที ตรวจด้วย

```sql
SELECT job_name, max(duration_ms), round(avg(duration_ms))
  FROM ops.etl_run
 WHERE started_at > now() - interval '10 min'
 GROUP BY 1 ORDER BY 2 DESC;
```

- [ ] `make status` แสดง `raw_backlog_rows` ต่ำกว่า 2,000 อย่างต่อเนื่อง
- [ ] ไม่มี job สถานะ `FAILED` ใน 30 นาที
- [ ] `make chunks` แสดง `compression_enabled = t` ครบทั้ง 4 hypertable ที่ตั้งไว้
- [ ] วัดอัตราบีบอัดจริงแล้วบันทึกกลับเข้า [`00-current-state.md`](00-current-state.md)

## ความเสี่ยง

| ความเสี่ยง | ผล | วิธีลด |
|---|---|---|
| ลด retention แล้วมีเหตุที่ต้อง replay ย้อนไกลกว่าที่เหลือไว้ | replay ไม่ได้ | ก่อนลด ให้ดูว่ามีเหตุที่ต้อง replay ย้อนเกิน 2 วันในอดีตจริงหรือไม่ ถ้ามี ให้เลือก 3 วันแทน |
| `add_retention_policy` ลบข้อมูลทันทีเมื่อ policy ใหม่แคบกว่าเดิม | ข้อมูลเก่าหายทันทีที่ migrate | เป็นผลที่ต้องการ แต่ถ้ายังอยากเก็บ ให้ `pg_dump` ตาราง raw ออกก่อน |
| บีบอัดที่ 1 วันแล้วข้อมูลมาช้าเกิน 1 วัน | เขียนลง chunk ที่บีบแล้วไม่ได้ | TimescaleDB รุ่นใหม่รองรับการเขียนลง chunk ที่บีบอัดแล้ว แต่ให้ทดสอบด้วยการส่งข้อมูลย้อนหลัง 2 วันเข้าไปหนึ่งแถวก่อนปล่อยใช้จริง |
| เพิ่ม `shared_buffers` เกินแรมที่จัดสรร | Postgres start ไม่ขึ้น | ตั้งไม่เกิน 25% ของแรมที่ให้ container |

## หมายเหตุ

migration เป็น idempotent แต่ `add_retention_policy` ที่มี `if_not_exists => TRUE`
**จะไม่อัปเดต policy เดิมที่มีอยู่แล้ว** ต้องลบก่อนตั้งใหม่

```sql
SELECT remove_retention_policy('raw.pump_telemetry', if_exists => TRUE);
SELECT add_retention_policy('raw.pump_telemetry', INTERVAL '2 days', if_not_exists => TRUE);
```

ให้เขียนคู่ `remove` + `add` ไว้ใน `008_retention.sql` เพื่อให้แก้ค่าแล้วมีผลจริง
ไม่ใช่เขียนแค่ `add` แล้วคิดว่าเปลี่ยนแล้ว — นี่คือกับดักที่หาสาเหตุยากถ้าพลาด
