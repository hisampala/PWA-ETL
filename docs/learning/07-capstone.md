# 07 — โปรเจกต์จบ เพิ่ม mart ใหม่หนึ่งตัว

**สัปดาห์ที่ 7–8**

บทนี้สำคัญกว่าการอ่านทฤษฎีสิบสัปดาห์
เพราะเป็นจุดที่ทุกอย่างที่เรียนมาต่อกันติด ตั้งแต่ grain ไปจนถึงกราฟบนหน้าจอ

อย่าข้ามบทนี้ และอย่าทำครึ่ง ๆ ต้องขึ้นกราฟให้ได้

---

## เป้าหมายของบท

สร้าง data mart ใหม่หนึ่งตัวครบวงจรด้วยตัวเอง
ตั้งแต่กำหนดคำถามทางธุรกิจ ออกแบบตาราง เขียน job ลงทะเบียน ทดสอบ จนขึ้น Grafana

---

## ขั้นที่ 0 — เลือกคำถาม

เลือกคำถามเดียวที่ตอบได้ด้วยข้อมูลที่มีอยู่แล้ว ตัวอย่างที่ใช้ได้

1. DMA ไหนมีอัตราน้ำสูญเสียแย่ลงเร็วที่สุดในช่วง 30 วัน
2. สถานีไหนใช้พลังงานต่อน้ำหนึ่งลูกบาศก์เมตรแย่ลงเทียบกับเดือนก่อน
3. ชั่วโมงไหนของวันที่แรงดันในระบบตกต่ำกว่าเกณฑ์บ่อยที่สุด
4. อุปกรณ์ไหนที่มี alarm ถี่ขึ้นใน 7 วันล่าสุดเทียบกับค่าปกติของตัวเอง

คู่มือนี้จะเดินตามตัวอย่างที่ 3 คือ **แรงดันต่ำกว่าเกณฑ์แยกตามชั่วโมงของวัน**
เพราะคำนวณไม่ซับซ้อนแต่ครบทุกขั้นตอน

กฎในการเลือก ห้ามเลือกคำถามที่ต้องต่อข้อมูลจากข้างนอกเข้ามาใหม่
เพราะจะกลายเป็นงานรับข้อมูลเข้า ซึ่งไม่ใช่โจทย์ของบทนี้

---

## ขั้นที่ 1 — กำหนด grain ก่อนเขียนอะไรทั้งนั้น

เขียนลงกระดาษให้ชัดก่อน

```
ชื่อตาราง   : mart.pressure_hour_profile
grain      : หนึ่งแถว = หนึ่ง DMA + หนึ่งชั่วโมงของวัน (0–23) + หนึ่งวัน
primary key : (day, dma_sk, hour_of_day)
```

จากนั้นเขียนรายการคอลัมน์พร้อมหน่วย

| คอลัมน์ | ชนิด | ความหมาย |
|---|---|---|
| `day` | `DATE` | วันที่ |
| `dma_sk` | `INTEGER` | DMA |
| `hour_of_day` | `SMALLINT` | ชั่วโมงของวัน 0–23 |
| `samples` | `INTEGER` | จำนวนค่าวัดที่ใช้คำนวณ |
| `avg_pressure_bar` | `DOUBLE PRECISION` | แรงดันเฉลี่ย |
| `min_pressure_bar` | `DOUBLE PRECISION` | แรงดันต่ำสุด |
| `below_limit_pct` | `DOUBLE PRECISION` | สัดส่วนค่าวัดที่ต่ำกว่าเกณฑ์ |
| `updated_at` | `TIMESTAMPTZ` | คำนวณเมื่อไร |

**คำถามที่ต้องตอบก่อนไปต่อ** ถ้าชั่วโมงหนึ่งมีค่าวัดแค่ 2 ค่า
`below_limit_pct` ควรเป็นเท่าไร

คำตอบที่ถูกตามหลักของ repo นี้คือ **`NULL`** ไม่ใช่ `0` และไม่ใช่ `100`
เพราะข้อมูลไม่พอที่จะสรุป ให้ตั้งเกณฑ์ขั้นต่ำของ `samples` ไว้ และต่ำกว่านั้นคืน `NULL`

จดเกณฑ์นั้นไว้ด้วย เช่น ต้องมีอย่างน้อย 10 ค่าวัด

---

## ขั้นที่ 2 — เขียนไฟล์ migration

สร้างไฟล์หมายเลขถัดไป ห้ามแก้ไฟล์เก่า

```bash
ls etl/sql/ | tail -3
```

สมมติไฟล์ล่าสุดคือ `021_...` ไฟล์ใหม่จะเป็น `022_pressure_hour_profile.sql`

```sql
-- 022: mart แรงดันรายชั่วโมงของวัน
-- grain: หนึ่งแถว = หนึ่ง DMA + หนึ่งชั่วโมงของวัน + หนึ่งวัน
CREATE TABLE IF NOT EXISTS mart.pressure_hour_profile (
    day              DATE        NOT NULL,
    dma_sk           INTEGER     NOT NULL,
    hour_of_day      SMALLINT    NOT NULL,
    samples          INTEGER     NOT NULL DEFAULT 0,
    avg_pressure_bar DOUBLE PRECISION,
    min_pressure_bar DOUBLE PRECISION,
    -- NULL เมื่อค่าวัดไม่ถึงเกณฑ์ขั้นต่ำ ไม่ใช่ 0 เพราะข้อมูลไม่พอไม่เท่ากับผ่านเกณฑ์
    below_limit_pct  DOUBLE PRECISION,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (day, dma_sk, hour_of_day)
);

CREATE INDEX IF NOT EXISTS pressure_hour_profile_day_idx
    ON mart.pressure_hour_profile (day DESC);
```

ตรวจว่ารันซ้ำได้

```bash
make migrate
make migrate
```

สองครั้งติดกันต้องไม่มี error

---

## ขั้นที่ 3 — เขียน SQL คำนวณให้ได้ก่อน

ก่อนเขียน Python ให้เขียน query ให้ได้คำตอบที่ถูกใน psql ก่อน
วิธีนี้แยกปัญหาสองชนิดออกจากกัน คือปัญหาตรรกะ กับปัญหาโค้ด

```bash
make psql
```

```sql
WITH src AS (
    SELECT f.dma_sk,
           (f.event_ts AT TIME ZONE 'Asia/Bangkok')::date         AS day,
           EXTRACT(hour FROM f.event_ts AT TIME ZONE 'Asia/Bangkok')::smallint AS hour_of_day,
           f.zone_pressure_bar
    FROM dw.fact_dma_flow f
    WHERE f.event_ts >= now() - interval '2 days'
      AND f.zone_pressure_bar IS NOT NULL
)
SELECT day,
       dma_sk,
       hour_of_day,
       count(*)                                  AS samples,
       avg(zone_pressure_bar)                    AS avg_pressure_bar,
       min(zone_pressure_bar)                    AS min_pressure_bar,
       CASE WHEN count(*) >= 10
            THEN 100.0 * count(*) FILTER (WHERE zone_pressure_bar < 1.5) / count(*)
            ELSE NULL
       END                                       AS below_limit_pct
FROM src
GROUP BY day, dma_sk, hour_of_day
ORDER BY day DESC, dma_sk, hour_of_day
LIMIT 50;
```

สิ่งที่ต้องตรวจก่อนไปต่อ

1. เขตเวลาถูกไหม ชั่วโมงของวันต้องเป็นเวลาท้องถิ่น ไม่ใช่ UTC
   ไม่งั้น "ตีสาม" จะเพี้ยนไปเจ็ดชั่วโมง
2. ค่าว่างถูกตัดออกจากตัวหารแล้วจริงไหม
3. ชั่วโมงที่ข้อมูลน้อยได้ `NULL` จริงไหม
4. จำนวนแถวที่ได้สมเหตุสมผลไหม ประมาณ จำนวน DMA คูณ 24 คูณจำนวนวัน

**เกณฑ์ 1.5 bar ที่ใช้ตรงนี้ ห้ามฝังไว้ในโค้ด** ต้องย้ายไปเป็นค่าตั้งใน
`etl/etl/core/config.py` ในขั้นถัดไป

เขตเวลาก็เช่นกัน อย่าเขียน `'Asia/Bangkok'` ไว้ในโค้ด ใช้ `settings.timezone`
ซึ่งอ่านจาก `ETL_TZ` อยู่แล้ว

สองข้อสังเกตเพิ่มเติม

- `dw.fact_dma_flow` มีคอลัมน์ `is_pressure_ok` และ `pressure_margin_bar` อยู่แล้ว
  ซึ่ง ETL คำนวณไว้ตอนโหลด fact ลองเขียน query อีกเวอร์ชันที่ใช้คอลัมน์นั้นแทน
  แล้วเทียบผลกับเวอร์ชันที่คำนวณเองจาก `zone_pressure_bar`
- ถ้าสองเวอร์ชันให้ผลไม่ตรงกัน ให้หาสาเหตุให้ได้ก่อนไปต่อ
  นี่คือการฝึกทักษะที่ใช้บ่อยที่สุดในงานจริง คือการตรวจว่าตัวเลขสองทางตรงกันหรือไม่

---

## ขั้นที่ 4 — เพิ่มค่าตั้ง

เปิด `etl/etl/core/config.py` แล้วเพิ่มสองค่า

- เกณฑ์แรงดันต่ำสุดที่ยอมรับได้ มีค่าตั้งต้น และอ่านจาก environment variable
- จำนวนค่าวัดขั้นต่ำต่อชั่วโมง

จากนั้นอัปเดต `.env.example` ให้มีตัวแปรใหม่พร้อมคำอธิบายสั้น ๆ
เพราะ repo นี้ถือว่า `.env.example` คือเอกสารของทุกตัวแปร

กฎที่ต้องทำตาม ค่าที่เป็นเกณฑ์ตัดสินต้องปรับได้ แต่ **โครงสร้างของการคำนวณห้ามปรับได้**
อ่านเหตุผลใน `docs/planning/adr/0005-what-must-not-be-configurable.md`

---

## ขั้นที่ 5 — เขียน job

สร้างไฟล์ `etl/etl/jobs/mart/core_marts/pressure_profile.py`

โครงที่ต้องมี โดยดูตัวอย่างจากไฟล์ที่มีอยู่แล้ว

```bash
cat etl/etl/jobs/mart/core_marts/service_level.py
```

สิ่งที่ job ต้องทำ ตามลำดับ

1. เปิด `job_run()` เพื่อเขียนแถวเริ่มต้นใน `ops.etl_run`
2. เรียก `read_window()` เพื่อขอช่วงเวลาที่ต้องคำนวณ โดยถอยตาม grace period
3. รัน SQL `INSERT ... ON CONFLICT (day, dma_sk, hour_of_day) DO UPDATE`
4. บันทึกจำนวนแถวที่อ่านและเขียน
5. เรียก `set_watermark()` **หลังจาก** ข้อมูลลงเรียบร้อยแล้วเท่านั้น

กฎเพิ่มเติม

- ใช้ปฏิทินวันจากเขตเวลาท้องถิ่น
- ต้องคำนวณใหม่ทับวันเดิมได้ เพราะวันที่ยังไม่จบจะถูกคำนวณซ้ำหลายรอบ
- ห้าม `DELETE` แล้ว `INSERT` ใหม่ ใช้ `ON CONFLICT DO UPDATE`
  เพราะการลบก่อนทำให้มีช่วงเวลาที่ dashboard เห็นข้อมูลหาย

---

## ขั้นที่ 6 — ลงทะเบียนให้ครบสามที่

นี่คือขั้นที่คนลืมบ่อยที่สุด

**ที่ 1** `etl/etl/jobs/mart/core_marts/__init__.py` export ฟังก์ชันใหม่

**ที่ 2** `etl/etl/jobs/__init__.py` เพิ่มเข้า `JOBS`
วางให้ถูกตำแหน่งในลำดับ คือหลัง fact ที่มันใช้ ก่อน job ที่ใช้ผลของมัน

**ที่ 3** `etl/etl/orchestration/scheduler.py` เพิ่มเข้าแผนใน `schedule_all()`

**ที่ 4** `etl/etl/orchestration/flows.py` เพิ่มเข้า `JOB_INTERVALS` ด้วยคาบเวลาเดียวกับที่ 3

ตรวจว่าขึ้นทะเบียนแล้ว

```bash
make restart s=etl
make jobs
```

ต้องเห็นชื่อ job ใหม่ในรายการ

---

## ขั้นที่ 7 — ทดสอบ

### รันครั้งแรก

```bash
make etl-job j=build_pressure_hour_profile
```

### ตรวจความถูกต้อง

```sql
SELECT * FROM mart.pressure_hour_profile ORDER BY day DESC, dma_sk LIMIT 20;
```

เทียบตัวเลขกับ query ที่เขียนด้วยมือในขั้นที่ 3 ต้องตรงกันทุกค่า

### ตรวจ idempotent

```sql
SELECT count(*) FROM mart.pressure_hour_profile;
```

```bash
make etl-job j=build_pressure_hour_profile
make etl-job j=build_pressure_hour_profile
```

นับใหม่ จำนวนแถวต้องไม่เพิ่ม ถ้าเพิ่มแปลว่า `ON CONFLICT` ไม่ครอบคลุม key ที่ถูก

### ตรวจว่า watermark ขยับ

```sql
SELECT * FROM ops.watermark WHERE job_name = 'build_pressure_hour_profile';
```

```bash
make status
```

คอลัมน์ `flag` ของ job ใหม่ต้องไม่ขึ้นคำว่า `ค้าง`

### ตรวจกรณีขอบ

```sql
-- ชั่วโมงที่ข้อมูลน้อยต้องได้ NULL ไม่ใช่ 0
SELECT samples, below_limit_pct
FROM mart.pressure_hour_profile
WHERE samples < 10
LIMIT 10;
```

ทุกแถวที่ `samples < 10` ต้องมี `below_limit_pct` เป็น `NULL`

### ตรวจว่า replay ได้

```bash
make reset-watermarks
make logs-etl
```

รอให้ประมวลผลใหม่จบ แล้วตรวจว่าจำนวนแถวใน mart ยังเท่าเดิม ไม่ซ้ำ

---

## ขั้นที่ 8 — ขึ้น Grafana

แก้ `grafana/build_dashboards.py` เพิ่ม panel ใหม่ที่อ่านจาก `mart.pressure_hour_profile`

เหมาะกับการทำเป็น heatmap ชั่วโมง 0–23 บนแกนหนึ่ง และ DMA บนอีกแกน

```bash
make dashboards
```

เปิด Grafana ตรวจว่าขึ้นจริง และตัวเลขบนกราฟตรงกับที่ query ได้ใน psql

**ห้ามแก้ไฟล์ JSON ใน `grafana/dashboards/` ด้วยมือ** เพราะจะถูกทับรอบหน้า

---

## ขั้นที่ 9 — เขียนเอกสาร

repo นี้มีธรรมเนียมว่า mart ทุกตัวต้องมีคำอธิบาย

1. เพิ่มหัวข้อใน `docs/datawarehouse/02-marts.md` ว่า mart ใหม่เก็บอะไร grain เป็นอะไร
   และคอลัมน์แต่ละตัวหมายถึงอะไรพร้อมหน่วย
2. ถ้าสูตรที่ใช้มีที่มาจากมาตรฐานหรือเอกสารอ้างอิง ให้บันทึกใน `docs/references/`
3. เขียนคอมเมนต์ในโค้ดอธิบายเกณฑ์ที่เลือก พร้อมวันที่ ตามธรรมเนียมของ repo

เอกสารคือส่วนหนึ่งของงาน ไม่ใช่ของแถม
ถ้าไม่มีใครรู้ว่าตัวเลขมาจากไหน ตัวเลขนั้นจะไม่มีใครกล้าใช้

---

## เกณฑ์ว่าผ่าน

ทำได้ครบทุกข้อถือว่าจบบทนี้

- [ ] migration รันซ้ำสองครั้งไม่มี error
- [ ] ตัวเลขใน mart ตรงกับ query ที่เขียนด้วยมือทุกค่า
- [ ] รัน job ซ้ำสองครั้งแล้วจำนวนแถวไม่เพิ่ม
- [ ] watermark ขยับ และ `make status` ไม่ขึ้น flag ค้าง
- [ ] ชั่วโมงที่ข้อมูลไม่พอได้ `NULL` ไม่ใช่ `0`
- [ ] เกณฑ์ตัดสินอยู่ใน `config.py` และมีใน `.env.example`
- [ ] ลงทะเบียนครบทั้ง `JOBS`, `scheduler.py` และ `flows.py` ด้วยคาบเวลาที่ตรงกัน
- [ ] `make reset-watermarks` แล้วคำนวณใหม่ได้ ข้อมูลไม่ซ้ำ
- [ ] panel ขึ้นใน Grafana และตัวเลขตรงกับ psql
- [ ] มีเอกสารของ mart ใหม่ใน `docs/datawarehouse/02-marts.md`

---

## ถ้าติด

| อาการ | ที่น่าสงสัย |
|---|---|
| job ไม่ขึ้นใน `make jobs` | ยังไม่ได้เพิ่มใน `JOBS` หรือยังไม่ `make restart s=etl` |
| job รันมือได้ แต่ไม่รันเอง | ยังไม่ได้เพิ่มใน `scheduler.py` |
| รันเองเฉพาะบาง orchestrator | คาบเวลาใน `flows.py` กับ `scheduler.py` ไม่ตรง |
| แถวเพิ่มทุกครั้งที่รัน | `ON CONFLICT` ไม่ครอบคลุม primary key ที่ถูก |
| ชั่วโมงเพี้ยนไป 7 ชั่วโมง | ลืมแปลงเขตเวลาก่อน `EXTRACT(hour ...)` |
| `flag` ขึ้น `ค้าง` | ตัด batch ด้วยจำนวนแถว หรือเขียน watermark ก่อนข้อมูลลง |
| ตัวเลขไม่ตรงกับ query มือ | ตัวหารนับค่าว่างเข้าไปด้วย |
| panel หายหลัง generate | ไปแก้ JSON ด้วยมือแทนที่จะแก้ `build_dashboards.py` |

---

## ถ้าอยากทำต่อ

ทำ mart ตัวที่สองโดยเลือกตัวที่ยากขึ้น
เช่นตัวที่ต้องคำนวณแนวโน้มด้วย regression หรือจัดอันดับด้วยน้ำหนักหลายปัจจัย
ซึ่งจะต้องเขียนด้วย Python ไม่ใช่ SQL

ดูตัวอย่างสองตัวที่ทำแบบนั้นอยู่แล้ว

```bash
cat etl/etl/jobs/mart/insights/leakage.py
cat etl/etl/jobs/mart/insights/maintenance.py
```

---

ก่อนหน้า [06 — Orchestration](06-orchestration.md) · ถัดไป [08 — ประเมินตัวเอง](08-self-assessment.md)
