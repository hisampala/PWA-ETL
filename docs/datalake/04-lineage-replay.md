# 04 · การสืบย้อน watermark และการ replay

## สืบย้อนตัวเลขหนึ่งตัวกลับไปถึงข้อความ MQTT

ทุกชั้นเก็บกุญแจชี้กลับไปชั้นก่อนหน้า

```
mart.nrw_daily
  │ (date_sk, dma_code)
  ▼
dw.fact_dma_hourly
  │ (dma_sk, hour_ts)
  ▼
dw.fact_dma_flow
  │ (msg_id, event_ts)
  ▼
stg.dma_flow
  │ raw_id
  ▼
raw.dma_flow
  │ topic, payload
  ▼
ข้อความ MQTT ต้นฉบับ
```

### ตัวอย่างจริง

```sql
-- NRW ของ DMA หนึ่งวันหนึ่ง สูงผิดปกติ มาจากชั่วโมงไหน
SELECT h.hour_ts, h.system_input_m3, h.billed_m3,
       round(100 * h.nrw_m3 / NULLIF(h.system_input_m3, 0), 1) AS nrw_pct,
       h.covered_seconds, h.pressure_samples
  FROM dw.fact_dma_hourly h
  JOIN dw.dim_dma d ON d.dma_sk = h.dma_sk
 WHERE d.dma_code = 'DMA-0102'
   AND h.hour_ts::date = '2026-11-27'
 ORDER BY h.hour_ts;

-- ชั่วโมงนั้นมาจากค่าวัดกี่ครั้ง และมีแถวไหนที่คุณภาพต่ำ
SELECT f.event_ts, f.inlet_flow_m3h, f.zone_pressure_bar,
       f.dt_seconds, f.volume_m3, f.dq_score, f.anomaly_reasons
  FROM dw.fact_dma_flow f
  JOIN dw.dim_dma d ON d.dma_sk = f.dma_sk
 WHERE d.dma_code = 'DMA-0102'
   AND f.event_ts >= '2026-11-27 03:00+07' AND f.event_ts < '2026-11-27 04:00+07'
 ORDER BY f.event_ts;

-- ค่าวัดหนึ่งครั้ง ย้อนไปถึง payload ดิบ
SELECT s.msg_id, s.event_ts, s.ingest_ts, s.lag_seconds,
       s.dq_flags, s.dq_score, r.topic, r.payload
  FROM dw.fact_dma_flow f
  JOIN stg.dma_flow s      ON s.msg_id = f.msg_id AND s.event_ts = f.event_ts
  JOIN raw.dma_flow r      ON r.raw_id = s.raw_id
 WHERE f.msg_id = '<msg_id ที่สนใจ>';
```

ข้อจำกัด: สืบถึง `raw` ได้เฉพาะในช่วงที่ retention ยังเก็บไว้
ชั้น `raw` เก็บ 7 วัน (ดู [แผนงาน 01](../planning/01-capacity-and-retention.md)
ที่เสนอลดเป็น 2 วัน) เกินกว่านั้นสืบได้ถึง `stg` ซึ่งมี `dq_flags`
และค่าที่แปลงแล้ว แต่ไม่มี payload ดิบ

### สืบย้อน dimension ที่เปลี่ยน

`dim_device` เป็น SCD Type 2 จึงตอบได้ว่าตอนที่คำนวณ fact นั้น
เกณฑ์ alarm ของเครื่องคืออะไร

```sql
SELECT f.event_ts, f.motor_temp_c, f.health_index,
       d.device_code, d.temp_warn_c, d.temp_alarm_c,
       d.valid_from, d.valid_to, d.is_current
  FROM dw.fact_pump_telemetry f
  JOIN dw.dim_device d ON d.device_sk = f.device_sk   -- join ด้วย sk ไม่ใช่ code
 WHERE d.device_code = 'PMP-0101-01'
 ORDER BY f.event_ts DESC LIMIT 5;
```

**join ด้วย `device_sk` ไม่ใช่ `device_code`** นี่คือจุดสำคัญของ SCD Type 2
ถ้า join ด้วย `device_code` จะได้เกณฑ์ปัจจุบัน ไม่ใช่เกณฑ์ที่ใช้ตอนคำนวณ

### สืบย้อนว่าใครแก้ข้อมูลหลัก

```sql
SELECT entry_id, ingest_ts, entity, action, entity_code,
       submitted_by, status, message, payload
  FROM mart.v_manual_master_log
 WHERE entity_code = 'DMA-0102'
 ORDER BY ingest_ts DESC;
```

---

## watermark

### หลักการ

แต่ละ job จำว่าอ่านถึงไหนแล้ว เก็บใน `ops.watermark`

```sql
job_name    TEXT PRIMARY KEY
last_value  TIMESTAMPTZ
updated_at  TIMESTAMPTZ
```

upsert ด้วย `GREATEST(last_value, EXCLUDED.last_value)` — **watermark ไม่ถอยหลัง**
แม้ job รันเหลื่อมกันแล้วจบไม่เรียงลำดับ

### ใช้คอลัมน์ไหนเป็น watermark

| job กลุ่ม | watermark บน | เพราะ |
|---|---|---|
| `stage_*` | `raw.*.ingest_ts` | ถูกกำหนดตอน insert จึงเดินหน้าเสมอ |
| `load_fact_*` | `stg.*.loaded_at` | ข้อความที่มาช้ามี `event_ts` เก่าแต่ `loaded_at` ใหม่ |
| `load_dimensions` | `raw.asset_master.ingest_ts` | ข้ามการ upsert ทั้งก้อนถ้า feed ไม่เปลี่ยน |

**ทำไม `load_fact_*` ต้องใช้ `loaded_at` ไม่ใช่ `event_ts`**

ข้อความที่มาช้า 3 นาที จะมี `event_ts` เป็นเวลา 3 นาทีที่แล้ว
ถ้าเลือกแถวด้วย `event_ts > watermark` และ watermark เดินไปแล้ว
ข้อความนั้นจะถูกข้ามไป**ตลอดกาล** และข้อมูลหายเงียบ ๆ

ใช้ `loaded_at` แทน ซึ่งเป็นเวลาที่แถวเข้า `stg` จึงเดินหน้าเสมอ
ข้อความที่มาช้าจึงยังถูกหยิบไปประมวลผล โดยที่ fact ยังบันทึก `event_ts` จริงไว้

### ช่วงเผื่อ (grace period)

อ่านย้อนหลังเล็กน้อยเสมอ เพราะ transaction หลายตัวอาจ commit สลับลำดับกัน
ทำให้แถวที่มี `ingest_ts` เก่ากว่าปรากฏหลัง watermark เดินไปแล้ว

| ค่า | ใช้กับ | ค่าเริ่มต้น |
|---|---|---|
| `raw_grace_seconds` | job `stage_*` | 5 วินาที |
| `late_grace_seconds` | ค่าทั่วไป | 300 วินาที |

ปลอดภัยเพราะทุก job เป็น idempotent การอ่านซ้ำช่วงท้ายสั้น ๆ ไม่ทำให้ข้อมูลซ้ำ

### ขอบบนของ batch ต้องเป็นเวลา ไม่ใช่จำนวนแถว

ช่วงเผื่อข้างบนมีกับดักหนึ่งข้อ ถ้า batch ถูกกั้นด้วย `LIMIT batch_size`
และแถวที่เข้ามาในหนึ่งช่วงเผื่อมีมากกว่า `batch_size` ขอบบนของ batch จะตกอยู่
**ก่อน** watermark เดิมทุกรอบ cursor จึงไม่เดินหน้าเลย ทั้ง job รายงาน `SUCCESS`
และเขียนครบ batch ทุกรอบ

เกิดขึ้นจริงเมื่อ 2026-11-28: `load_fact_pump_telemetry` ค้างที่ `13:26:29`
นาน 12.6 ชั่วโมง `watermark_from`/`watermark_to` ใน `ops.etl_run` ซ้ำค่าเดิมทุกรอบ
ต้นเหตุคือรอบไล่ข้อมูลย้อนหลังของ `stage_pump_telemetry` เขียน 4,148 แถวใน
`loaded_at` ค่าเดียว ทำให้ 5,000 แถวกินเวลาไม่ถึงช่วงเผื่อ 5 วินาที

อาการที่ทำให้ cursor ค้าง เขียนเป็นรูปได้แบบนี้

```mermaid
flowchart LR
    LV["last_value<br/>13:26:29"] -->|"ถอยหลังตามช่วงเผื่อ 5 วินาที"| EFF["ขอบล่างของ batch<br/>13:26:24"]
    EFF -->|"หยิบ 5,000 แถวแรก"| HI["ขอบบนที่ได้<br/>13:26:29"]
    HI -->|"hi ไม่พ้น last_value"| STUCK["cursor อยู่ที่เดิม<br/>รอบถัดไปได้ batch เดียวกัน"]
    STUCK -.->|"วนซ้ำตลอดไป"| LV
```

แถวในช่วง 5 วินาทีนั้นมีมากกว่า 5,000 แถว ขอบบนจึงไม่เคยพ้นจุดเริ่ม
job รายงาน SUCCESS และเขียนครบ batch ทุกรอบ แต่ pipeline ไม่เดินหน้าเลย

ทุก job ที่เดิน cursor ด้วยเวลาจึงใช้ [`runlog.batch_bound`](../../etl/etl/core/runlog.py)
หาขอบบนก่อน แล้ว SQL กั้นด้วย `<= hi` ไม่ใช่ `LIMIT`

```mermaid
flowchart TD
    EFF["ขอบล่าง = last_value - ช่วงเผื่อ"] --> TRY["หา hi จาก loaded_at ของแถวที่ batch_size"]
    TRY --> CHECK{"hi พ้น last_value หรือไม่"}
    CHECK -->|"พ้น"| USE["ใช้ hi นั้น"]
    CHECK -->|"ไม่พ้น"| NEXT["เลื่อนไป loaded_at ถัดไปที่มากกว่า last_value<br/>แล้วรับทุกแถวที่มีค่าเท่ากันนั้น"]
    USE --> ADV["cursor เดินหน้าแน่นอน<br/>ไม่มีแถวใดถูกข้าม"]
    NEXT --> ADV
```

ทางขวามืออาจทำให้รอบนั้นเกิน `batch_size` ซึ่งยอมรับได้ เพราะทางเลือกอีกทางคือ
ค้างตลอดไป และการรับทุกแถวที่มีค่าเวลาเท่ากันเป็นสิ่งที่ทำให้ไม่มีแถวใดถูกข้าม

1. `hi` = ค่าเวลาของแถวที่ `batch_size`
2. ถ้า `hi` ไม่พ้น watermark เดิม ให้เลื่อนไปที่ค่าเวลาถัดไปที่มากกว่า watermark เดิม
   แล้วรับ **ทุกแถว** ที่มีค่าเท่ากันนั้น รอบนั้นอาจเกิน `batch_size`
   แต่ cursor เดินหน้าแน่นอน และไม่มีแถวใดถูกข้าม (มี log ระดับ WARNING)

ผลพลอยได้: batch ไม่ตัดกลางกลุ่มแถวที่มีค่าเวลาเท่ากันอีก ซึ่งเป็นสาเหตุที่
cursor ค้างได้ตั้งแต่แรก

**ตัวชี้วัดที่เชื่อได้ว่า pipeline เดินหน้าคือ `watermark_to` ขยับ**
ไม่ใช่ `status` และไม่ใช่ `rows_written`

### ตรวจ watermark

```sql
SELECT job_name, last_value,
       round(EXTRACT(EPOCH FROM (now() - last_value))) AS ตามหลัง_วินาที,
       updated_at
  FROM ops.watermark ORDER BY last_value;
```

ถ้า job ใดตามหลังเกิน 5 นาทีต่อเนื่อง แปลว่าตามไม่ทันหรือค้าง

"ตามไม่ทัน" กับ "ค้าง" ต่างกัน และ `last_value` ตัวเดียวแยกสองกรณีนี้ไม่ได้
`make status` จึงเทียบ `watermark_to` ของ 3 รอบล่าสุดใน `ops.etl_run` ด้วย
ติดธง `ค้าง` เมื่อเข้าเงื่อนไขทั้งสองข้อ

- 3 รอบล่าสุดที่จบแล้วมี `watermark_to` ค่าเดียวกันทั้งหมด (cursor ไม่ขยับ)
- และ `last_value` ตามหลังเกิน 600 วินาที

ต้องใช้สองข้อคู่กัน เพราะ feed ที่มาห่าง เช่น `load_work_orders` (คาบ 120 วินาที)
อ่านซ้ำช่วงเผื่อแล้วได้ `watermark_to` เดิมเป็นปกติ ไม่ใช่อาการค้าง

รอบที่ไม่พบแถวใหม่เลยไม่นับ เพราะ job คืนค่าก่อนตั้ง `watermark_to`
ค่าจึงเป็น `NULL` และถูกตัดออกจากการเทียบ

**watermark ของ job ที่เลิกใช้ต้องถูกลบ** ไม่งั้นมันกลบ cursor ตัวที่ค้างจริง
เจอเมื่อ 2026-11-29: แถว `stage_telemetry` จาก domain เดิมค้างอยู่ 43 ชั่วโมง
และขึ้นเป็นอันดับหนึ่งของรายการทุกครั้ง การลบอยู่ใน
[`000_drop_legacy_manufacturing.sql`](../../etl/sql/000_drop_legacy_manufacturing.sql)
แต่เดิมอยู่ใน `DO` block ที่ `RETURN` ทันทีเมื่อไม่พบ object ของ domain เดิม
จึงไม่เคยทำงาน ย้ายคำสั่ง `DELETE` ออกมาไว้นอก block แล้ว

---

## idempotency

ทุก job รันซ้ำบนช่วงเดิมได้โดยได้ผลเดิม

| job กลุ่ม | กลไก |
|---|---|
| `stage_*` | `ON CONFLICT (msg_id, event_ts) DO NOTHING` |
| `stage_work_orders` | `ON CONFLICT (wo_number) DO UPDATE` + `COALESCE` ไม่ให้ null ลบค่าเดิม |
| `load_fact_*` | `ON CONFLICT (sk, event_ts, msg_id) DO UPDATE` |
| `load_hourly_facts` | สร้างทับย้อนหลัง 4 ชั่วโมงทุกรอบ |
| `build_*` (mart) | สร้างทับย้อนหลัง `MART_LOOKBACK_DAYS` ทุกรอบ |
| `load_alarm_episodes` | `WHERE NOT EXISTS (... is_open)` ก่อนเปิดช่วงใหม่ |

### ทำไม mart สร้างทับ ไม่เขียนต่อท้าย

สามเหตุผล

1. **ข้อมูลมาช้า** billing และมาตรวัดน้ำผู้ใช้มาช้ากว่ามาตรวัดน้ำเข้า DMA เสมอ
2. **dimension ถูกแก้** ถ้ามีคนแก้ความยาวท่อ ILI ย้อนหลังต้องเปลี่ยนตาม
3. **เกณฑ์ถูกแก้** ขอบระดับ NRW เปลี่ยน ป้ายระดับต้องเปลี่ยนตาม

ราคาที่จ่าย: งานซ้ำทุกรอบ ที่ 100 DMA × 7 วัน ยังเร็วพอ
ถ้าโตขึ้นให้ลด `MART_LOOKBACK_DAYS` หรือทำแบบเลือกช่วงเฉพาะที่เปลี่ยน

---

## replay

### เมื่อไรต้อง replay

| สาเหตุ | ขอบเขต |
|---|---|
| พบว่ากฎ `transform/quality.py` ตีความผิด | จาก `raw` ใหม่ทั้งหมด |
| สูตรใน fact ผิด | จาก `stg` ใหม่ |
| เกณฑ์ใน mart เปลี่ยนและต้องการให้มีผลย้อนหลัง | จาก `dw` ใหม่ |
| dimension join หลุด ข้อมูลหายจาก warehouse | จาก `stg` ใหม่ |

### ขั้นตอน

**หยุด job ก่อนทุกครั้ง** ไม่อย่างนั้น job ที่กำลังรันจะแข่งกับการ replay

```bash
docker compose stop etl
```

#### replay จาก `stg` → `dw` (ที่ใช้บ่อยที่สุด)

```sql
DELETE FROM ops.watermark
 WHERE job_name IN ('load_fact_pump_telemetry', 'load_fact_dma_flow');
```

```bash
docker compose start etl
# หรือสั่งทันที
docker compose exec etl python -m etl.cli load_fact_pump_telemetry load_fact_dma_flow
```

รันหลายครั้งจนกว่า `rows_read` จะเหลือเท่ากับอัตราปัจจุบัน
เพราะแต่ละรอบจำกัดที่ `ETL_BATCH_SIZE`

```bash
make etl-job j=load_fact_pump_telemetry   # รันซ้ำจนไล่ทัน
```

#### replay จาก `raw` → `stg` → `dw` (ทั้งหมด)

```bash
make reset-watermarks     # TRUNCATE ops.watermark
```

ถ้าต้องการให้ `stg` สะอาดจริงต้องล้างก่อน ไม่อย่างนั้น `ON CONFLICT DO NOTHING`
จะทำให้แถวเดิมที่ตีความผิดยังอยู่

```sql
TRUNCATE stg.pump_telemetry, stg.dma_flow, stg.reservoir,
         stg.water_quality, stg.ami_reading;
```

**ข้อควรระวัง**: `raw` เก็บแค่ 7 วัน (หรือ 2 วันตามแผนงาน 01)
การ replay จาก `raw` จึงกู้ได้เฉพาะช่วงนั้น ข้อมูล `dw` ที่เก่ากว่า
จะหายถ้า truncate `stg` แล้ว replay ไม่ครบ
ถ้าไม่มั่นใจ ให้ `pg_dump` ตาราง `dw` ออกก่อน

#### สร้าง mart ใหม่ย้อนหลัง

ไม่ต้องแตะ watermark เพราะ mart สร้างทับอยู่แล้ว

```bash
make rebuild-marts
```

ถ้าต้องการย้อนไกลกว่า 7 วัน ให้ตั้ง `MART_LOOKBACK_DAYS` ชั่วคราว

```bash
docker compose exec -e MART_LOOKBACK_DAYS=30 etl \
  python -m etl.cli build_core_marts build_leakage_candidates build_maintenance_priority
```

#### replay คำขอจากฟอร์มข้อมูลหลัก

```sql
DELETE FROM ops.manual_master_result WHERE entry_id >= <id ที่ต้องการ>;
```

job `load_dimensions` จะเห็นคำขอเหล่านั้นเป็น pending แล้วประมวลผลใหม่
ใช้เมื่อกฎการนำไปใช้เปลี่ยน

### ตรวจหลัง replay

```sql
-- stg กับ dw ต้องตรงกัน
SELECT (SELECT count(*) FROM stg.pump_telemetry WHERE is_valid
         AND event_ts BETWEEN $1 AND $2)  AS staged,
       (SELECT count(*) FROM dw.fact_pump_telemetry
         WHERE event_ts BETWEEN $1 AND $2) AS warehoused;
```

```bash
make dq        # staging_to_warehouse_parity ต้องกลับมา info
make status    # raw_backlog_rows ต้องลดลงจนปกติ
```

---

## สิ่งที่ replay ไม่ได้

| สิ่ง | เพราะ |
|---|---|
| ข้อมูลที่เกิน retention ของ `raw` และ `stg` | ถูกลบไปแล้ว |
| `ops.etl_run` ของรอบที่แล้ว | เป็นบันทึกเหตุการณ์ ไม่ใช่ข้อมูลที่คำนวณได้ |
| ผลผ่าน/ไม่ผ่านของคุณภาพน้ำในอดีต | **ตั้งใจไม่ให้ replay** — เป็นหลักฐานที่อ้างอิงไปแล้ว การเปลี่ยนคำตัดสินของอดีตย้อนหลังต้องมีเหตุผลรองรับ ไม่ใช่ผลข้างเคียงของการแก้เกณฑ์ |
| ช่วง alarm ที่ปิดด้วยกลไกอัตโนมัติ | เวลาที่ปิดเป็นการประมาณ ไม่ใช่เวลาจริงที่ alarm หาย |

เรื่องผลคุณภาพน้ำเป็นข้อจำกัดที่ตั้งใจ ไม่ใช่ข้อบกพร่อง
`fact_water_quality` เก็บ `chlorine_ok` / `turbidity_ok` / `ph_ok`
ที่ตัดสินด้วยเกณฑ์ ณ เวลาที่โหลด ถ้าแก้ `dw.ref_quality_limit` แล้ว
ค่าเหล่านี้ของอดีตไม่เปลี่ยน ซึ่งถูกต้องตามหลักการเก็บหลักฐาน
