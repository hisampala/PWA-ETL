# 03 · คุณภาพข้อมูล

ชั้นนี้มีอยู่เพราะข้อมูลจากหน้างานไม่สะอาด และตัวเลขที่เอาไปตัดสินใจ
ต้องบอกได้ว่าเชื่อถือได้แค่ไหน ไม่ใช่แค่บอกว่าเป็นเท่าไร

ตรวจสองระดับ: **ระดับแถว** ตอนยกจาก `raw` ขึ้น `stg`
และ **ระดับตาราง** เป็นภาพรวมทุก 3 นาที

---

## ระดับแถว

อยู่ใน `etl/etl/transform/quality.py` ฟังก์ชัน `clean(kind, payload, raw_id, ingest_ts)`

เหตุที่เก็บกฎไว้ใน Python ไม่ใช่ซ่อนใน SQL: อ่านรู้เรื่อง เขียน unit test ได้
และเพิ่มค่าวัดตัวใหม่ได้ที่เดียว

### หลักการ: ทิ้งค่า ไม่ทิ้งแถว

ค่าที่ใช้ไม่ได้หนึ่งค่า ไม่ควรทำให้ค่าที่ใช้ได้อีกแปดค่าหายไปด้วย

```
pressure 3.2 ✓ | flow 9999 ✗ | temp null ✗ | current -5 ✗ | voltage 400 ✓ | ...
                  ↓
แถวยังอยู่  flow = NULL  temp = NULL  current = NULL
dq_flags = {OUT_OF_RANGE, NULL_MEASURE, NEGATIVE_VALUE}
dq_score = 0.38   is_valid = true  (pressure กับ voltage ยังใช้ได้)
```

ปฏิเสธทั้งแถวเฉพาะเมื่อแถวนั้นไม่มีตัวตนหรือไม่มีเวลา

### flag ทั้งหมดและโทษที่หัก

| flag | เกิดเมื่อ | ทำกับค่า | โทษ |
|---|---|---|---|
| `CAST_COERCED` | ตัวเลขส่งมาเป็น string | แปลงให้ | 0.05 |
| `NULL_MEASURE` | ค่าเป็น null | เป็น NULL | 0.12 |
| `OUT_OF_RANGE` | หลุดช่วงที่เป็นไปได้ | ทิ้งค่านั้น | 0.25 |
| `NEGATIVE_VALUE` | ติดลบในค่าที่ติดลบไม่ได้ | ทิ้งค่านั้น | 0.25 |
| `MISSING_MEASURE` | ไม่มี field ค่าวัดหลัก | — | 0.15 |
| `FUTURE_TIMESTAMP` | เวลาอนาคตเกิน 60 วินาที | ตรึงเป็นเวลาที่รับ | 0.15 |
| `LATE_ARRIVAL` | มาช้าเกิน 120 วินาที | ยังใช้เวลาเกิดเหตุจริง | 0.05 |
| `UNKNOWN_STATUS` | `status` ไม่อยู่ในชุดที่รู้จัก | แทนด้วย `UNKNOWN` | 0.10 |
| `UNKNOWN_ALARM` | `alarm` ไม่อยู่ในชุดที่รู้จัก | แทนด้วย `UNKNOWN` | 0.05 |

```
dq_score = max(0, 1.0 − ผลรวมโทษของทุก flag ที่ติด)
```

`OUT_OF_RANGE` และ `NEGATIVE_VALUE` โทษหนักที่สุด (0.25) เพราะบ่งชี้ว่า
อุปกรณ์หรือการ scale ที่ PLC มีปัญหา ไม่ใช่แค่ข้อมูลหายชั่วคราว

### ช่วงค่าที่เป็นไปได้

อยู่ใน `etl/etl/core/config.py` **เป็นข้อเท็จจริงของอุปกรณ์ ไม่ใช่เกณฑ์ที่ปรับได้**
(ดู [ADR 0005](../planning/adr/0005-what-must-not-be-configurable.md))

| ชนิด | ตัวอย่างช่วง |
|---|---|
| `pump` | `discharge_bar` 0–20 · `flow_m3h` 0–500 · `motor_temp_c` −10–180 · `vibration_mms` 0–60 |
| `dma_flow` | `inlet_flow_m3h` 0–1500 · `zone_pressure_bar` 0–12 |
| `reservoir` | `level_m` 0–30 · `pct_full` 0–105 |
| `water_quality` | `chlorine_mg_l` 0–10 · `turbidity_ntu` 0–200 · `ph` 0–14 |
| `ami` | `consumption_m3` −50–500 (**ยอมให้ติดลบ**) |

`AMI_RANGES` ตั้ง `allow_negative = True` สำหรับ `consumption_m3` และ `flow_lph`
เพราะน้ำไหลย้อนเกิดได้จริง (ติดตั้งมาตรผิดทาง หรือแรงดันย้อน)
ค่าติดลบที่นี่เป็นข้อมูล ไม่ใช่ข้อบกพร่อง

### แถวที่ถูกปฏิเสธ

ขาด identity, `ts` หรือ `msg_id` → `RowRejected` → `ops.dead_letter`

```sql
SELECT reason, count(*), max(created_at) AS latest
  FROM ops.dead_letter GROUP BY 1 ORDER BY 2 DESC;
```

เก็บ payload ทั้งก้อนไว้ด้วย จึง replay ได้หลังแก้สาเหตุ

### `is_valid`

```
is_valid = มีค่าวัดหลักอย่างน้อยหนึ่งตัวที่รอดจากการตรวจ
```

ค่าวัดหลักต่างกันตามชนิด (ดู [02-data-contracts.md](02-data-contracts.md))

job ที่สร้าง fact เลือกเฉพาะ `is_valid = true` แถวที่ `false` ยังอยู่ใน `stg`
เพื่อให้นับได้ว่าเสียไปเท่าไร แต่ไม่ขึ้น warehouse

### การตรวจคุณภาพน้ำ: NULL ไม่ใช่ false

`evaluate_quality_limits()` คืนค่าสามสถานะ

| ค่าที่วัดได้ | ผล |
|---|---|
| อยู่ในเกณฑ์ | `true` |
| หลุดเกณฑ์ | `false` |
| ไม่มีค่า (เซ็นเซอร์ไม่ส่ง หรือถูกตัดเพราะหลุดช่วง) | **`NULL`** |

การคิด compliance นับเฉพาะตัวอย่างที่มีค่า

```
compliance_pct = จำนวนที่ผ่าน / จำนวนที่มีค่า × 100
```

ถ้าให้ NULL เป็น `false` เครื่องวัดที่เสียจะทำให้รายงานบอกว่าน้ำไม่ผ่านเกณฑ์
ซึ่งผิด และจะนำไปสู่การแก้ปัญหาที่ไม่มีอยู่
ถ้าให้ NULL เป็น `true` เครื่องวัดที่เสียจะทำให้รายงานบอกว่าทุกอย่างปกติ
ซึ่งอันตรายกว่า

---

## ระดับตาราง

อยู่ใน `etl/etl/jobs/quality/` รันทุก 180 วินาที
ผลลง `ops.dq_result` และสรุปรายวันลง `mart.dq_daily`

### 12 check แยกตาม 5 มิติ

| มิติ | check | ดูอะไร |
|---|---|---|
| completeness | `pump_core_measures_present` | ค่าวัดหลักของเครื่องสูบหายไปมากแค่ไหน |
| completeness | `dma_flow_measures_present` | flow และแรงดันของ DMA หายไปมากแค่ไหน |
| validity | `pump_rows_valid` | แถวที่ validator ปฏิเสธทั้งแถว |
| uniqueness | `pump_msg_id_unique` | `msg_id` ซ้ำในชั้น raw (gateway ส่งซ้ำ) |
| timeliness | `pump_arrival_lag` | สัดส่วนข้อมูลที่มาช้า + p95 ของความหน่วง |
| timeliness | `pump_reporting_coverage` | เครื่องสูบที่ไม่ส่งข้อมูล |
| timeliness | `dma_reporting_coverage` | DMA ที่ไม่ส่งข้อมูล |
| timeliness | `billing_feed_freshness` | ข้อมูล billing มาทันคิด water balance หรือไม่ |
| consistency | `staging_to_warehouse_parity` | แถวที่ขึ้น stg แล้วไม่ไปถึง dw |
| consistency | **`water_balance_closure`** | น้ำจำหน่ายมากกว่าน้ำที่เข้า DMA หรือไม่ |
| consistency | `pump_vs_bulk_meter_agreement` | ผลรวม flow ของเครื่องสูบตรงกับมาตรวัดน้ำเข้า DMA หรือไม่ |
| consistency | `status_measure_agreement` | ค่าที่ขัดแย้งกันเอง |

### check ที่สำคัญที่สุดสามตัว

**`water_balance_closure`** — ถ้าน้ำจำหน่ายมากกว่าน้ำที่เข้า DMA
แปลว่าข้อมูลผิด ไม่ใช่ว่าการประปาทำกำไรจากอากาศ
จับได้สามอย่างพร้อมกัน: มาตรวัดน้ำเข้า DMA เสีย, ข้อมูล billing ซ้ำ, และการ map DMA ผิด

เกณฑ์: `billed_m3 > system_input_m3 × 1.02` หรือ `NRW > 80%`
สองกรณีนี้เป็นไปไม่ได้ทางกายภาพใน DMA ที่ทำงานปกติ

**`pump_vs_bulk_meter_agreement`** — ผลรวมปริมาณน้ำที่เครื่องสูบจ่าย
ควรใกล้เคียงปริมาณที่มาตรวัดน้ำเข้า DMA วัดได้ ต่างกันเกิน 15% แปลว่ามาตรวัดน้ำเข้า DMA คลาด
หรือมีน้ำเข้า DMA จากทางที่ไม่ได้วัด (ท่อเชื่อมที่ไม่มีมาตร)

ตรวจไม่ได้ด้วยวิธีอื่น เพราะแยกกันดูแล้วทั้งสองตัวเลขดูปกติ
ต้องเทียบกันถึงจะเห็น

**`staging_to_warehouse_parity`** — ถ้า dimension join หลุด
ข้อมูลจะหายจาก warehouse **เงียบ ๆ** ไม่มี error ไม่มี log
เป็นความผิดพลาดที่หาไม่เจอถ้าไม่มี check ตัวนี้

เคยจับได้จริงตอนเปลี่ยน domain: แถวใน stg ถูกส่งต่อไปก่อนที่ dimension จะพร้อม
ทำให้หายไป 693 แถวจาก 5,630 (12.31%) check รายงานเป็น `critical` ถูกต้อง
แก้โดยล้าง watermark แล้วโหลดใหม่

### ระดับความรุนแรง

```
fail_ratio = rows_failed / rows_total

fail_ratio >= critical_ratio  → critical
fail_ratio >= warn_ratio      → warning
มิฉะนั้น                       → info (ผ่าน)
```

เกณฑ์เริ่มต้น `DQ_WARN_RATIO = 0.02` และ `DQ_CRITICAL_RATIO = 0.10`
บาง check ตั้งเกณฑ์ของตัวเองที่ต่างจากนี้ เช่น `billing_feed_freshness`
ตั้ง critical ที่ 0.50 เพราะถ้าครึ่งหนึ่งของ DMA ไม่มีข้อมูล billing
water balance ก็คิดไม่ได้อยู่แล้ว

### หน้าต่างเวลา

ค่าเริ่มต้น 5 นาที เคยเป็น 15 นาทีแล้วพบว่าที่ 100 DMA
check ตัวเดียวสแกนแสนกว่าแถว ทำให้ job กินเวลา 42 วินาที

5 นาทีที่ 200 แถวต่อวินาทีคือกลุ่มตัวอย่าง 60,000 แถว
ใหญ่พอจะตัดสินสัดส่วนข้อบกพร่องได้แม่น

---

## `mart.dq_daily` — สรุปรายวัน

| คอลัมน์ | ความหมาย |
|---|---|
| `rows_landed` | เข้าชั้น raw |
| `rows_staged` | ขึ้นชั้น stg สำเร็จ |
| `rows_warehoused` | เข้าชั้น dw สำเร็จ |
| `rows_rejected` | ปฏิเสธเข้า dead letter |
| `duplicate_rows` | `rows_landed − rows_staged − rows_rejected` |
| `late_rows` | มาช้าเกินเกณฑ์ |
| `invalid_rows` | `is_valid = false` |
| `null_measure_rows` | ติด flag `NULL_MEASURE` |
| `out_of_range_rows` | ติด flag `OUT_OF_RANGE` |
| `avg_dq_score` | คะแนนเฉลี่ย |
| `avg/max_lag_seconds` | ความหน่วง |
| `completeness_pct` | `rows_warehoused / rows_landed × 100` |

`completeness_pct` คือตัวเลขเดียวที่ตอบว่า "ข้อมูลที่ส่งมา ถึงปลายทางกี่เปอร์เซ็นต์"
ถ้าต่ำกว่า 95% ต่อเนื่อง ต้องหาสาเหตุ

---

## การใช้ `dq_score` ต่อ

ทุกแถวใน `fact_pump_telemetry` และ `fact_dma_flow` พา `dq_score` ไปด้วย

ตอนนี้ใช้สองที่

1. anomaly reason `LOW_DATA_QUALITY` เมื่อ `dq_score < 0.6`
2. `cagg_pump_1m.avg_dq_score` สำหรับ dashboard

**สิ่งที่ยังไม่ได้ใช้**: dashboard ยังไม่มีตัวกรองตาม `dq_score`
ถ้ามี จะตอบได้ว่าตัวเลขที่เห็นเปลี่ยนเพราะน้ำเปลี่ยนหรือเพราะเซ็นเซอร์เพี้ยน
อยู่ใน [งานค้าง](../planning/06-backlog.md)

---

## คำสั่งที่ใช้บ่อย

```bash
make dq          # ผลตรวจล่าสุดทุก check
```

```sql
-- check ที่ไม่ผ่านตอนนี้
SELECT check_name, dimension, severity, rows_failed, rows_total,
       round((100*fail_ratio)::numeric, 2) AS fail_pct, details
  FROM ops.dq_result
 WHERE NOT passed AND checked_at > now() - interval '10 min'
 ORDER BY fail_ratio DESC;

-- แถวที่มีข้อบกพร่อง พร้อม payload ต้นทาง
SELECT s.msg_id, s.event_ts, s.dq_flags, s.dq_score, r.topic, r.payload
  FROM stg.pump_telemetry s
  JOIN raw.pump_telemetry r ON r.raw_id = s.raw_id
 WHERE cardinality(s.dq_flags) > 0
 ORDER BY s.event_ts DESC LIMIT 20;

-- flag ที่พบบ่อยที่สุด
SELECT f AS flag, count(*)
  FROM stg.pump_telemetry s, unnest(s.dq_flags) AS f
 WHERE s.event_ts > now() - interval '1 hour'
 GROUP BY 1 ORDER BY 2 DESC;

-- เหตุผลที่แถวถูกปฏิเสธ
SELECT source_layer, reason, count(*)
  FROM ops.dead_letter GROUP BY 1, 2 ORDER BY 3 DESC;
```

---

## รูปร่างของ pipeline ชั้น stg

```mermaid
flowchart TD
    RAW[("raw.pump_telemetry")] -->|"ingest_ts > lo และ <= hi"| DF["DataFrame<br/>batch_size 5,000 แถว"]
    DF --> STEPS["7 step เรียงกัน<br/>payload_shape · identity · event_ts<br/>clock_and_lag · measures · status_alarm · score"]
    STEPS --> SPLIT{"คอลัมน์ _reject"}
    SPLIT -->|"มีเหตุผล"| DL[("ops.dead_letter")]
    SPLIT -->|"ว่าง"| INS["INSERT ... SELECT FROM unnest(...)<br/>หนึ่งคำสั่งต่อหนึ่ง batch"]
    INS --> STG[("stg.pump_telemetry")]
```

**กฎที่สำคัญที่สุดในรูปนี้: step ห้ามลบแถว** การปฏิเสธทำด้วยการเขียนเหตุผลลง
คอลัมน์ `_reject` แล้วแยกแถวออกครั้งเดียวตอนท้าย `Pipeline.run` ตรวจว่าจำนวนแถว
เข้าและออกของทุก step เท่ากัน ถ้าไม่เท่าจะ raise ทันที

เหตุผล: ถ้า step ลบแถวได้ แถวที่หายกลางทางจะไม่ไปถึง dead letter และตัวเลขที่
log ไว้จะโกหก — จำนวนแถวที่อ่านจะไม่เท่ากับแถวที่เขียนบวกแถวที่ถูกปฏิเสธ

`hi` มาจาก `runlog.batch_bound` ไม่ใช่ `LIMIT` เหตุผลอยู่ที่
[04-lineage-replay.md](04-lineage-replay.md)

## กฎอยู่ที่ไหน และใครเป็นฉบับอ้างอิง

กฎทุกข้อเขียนครั้งเดียวใน [`transform/quality.py`](../../etl/etl/transform/quality.py) เป็น `KIND_SPECS`
กับ `RangeRule` ส่วนตัวที่รันจริงบนข้อมูลคือ pipeline แบบ DataFrame ใน
[`transform/transforms.py`](../../etl/etl/transform/transforms.py) ซึ่งอ่านสเปกชุดเดียวกัน ไม่ได้เขียนกฎซ้ำ

| ไฟล์ | บทบาท |
|---|---|
| `transform/quality.py` → `KIND_SPECS` | นิยามของกฎ ทั้งสองทางอ่านจากที่นี่ |
| `transform/quality.py` → `clean()` | ฉบับอ้างอิง ทำทีละแถว ใช้ตรวจความถูกต้องของอีกทาง |
| `transform/transforms.py` → `build_pipeline()` | ตัวที่รันจริง ทำทั้ง batch |
| `transform/parity.py` | เทียบสองทางว่าให้ผลตรงกันทุกคอลัมน์ |

เหตุที่ต้องเก็บสองทาง: `clean()` เป็นตัวที่สร้าง `stg` ทั้งหมดที่มีอยู่
ถ้าทางใหม่ให้ผลต่างแม้แต่จุดเดียว ตัวเลขคุณภาพข้อมูลย้อนหลังจะเทียบกับข้อมูลใหม่ไม่ได้

```bash
make parity                 # ทุกชนิด 20,000 แถวจริง + เคสที่สร้างขึ้น
make parity args=synthetic  # เฉพาะเคสที่สร้างขึ้น ไม่แตะฐานข้อมูล
```

ผลเมื่อ 2026-11-29: ข้อมูลจริง 100,000 แถว (5 ชนิด) และเคสที่สร้างขึ้น 28 เคส
ตรงกันทุกแถวทุกคอลัมน์ รวมถึงลำดับของ `dq_flags` ค่า `dq_score` และเหตุผลที่ถูกปฏิเสธ

### ลำดับของ `dq_flags` เป็นส่วนหนึ่งของสัญญา

`dq_flags` เก็บเป็น array ไม่ใช่ set ลำดับคือลำดับที่ตรวจพบ และ dashboard บางตัว
อ่าน flag ตัวแรกเป็น "สาเหตุหลัก" การทำทั้ง batch พร้อมกันจึงต้องสร้างลำดับเดิมให้ได้

วิธีที่ใช้: ให้เลขเหตุการณ์กับทุกจุดที่ flag เกิดได้ แล้วเรียงตามเลขต่ำสุดของแต่ละชนิด

| เลข | flag |
|---|---|
| 0 | `FUTURE_TIMESTAMP` |
| 1 | `LATE_ARRIVAL` |
| 2 + 2i | `CAST_COERCED` ของค่าวัดลำดับที่ i |
| 3 + 2i | `MISSING_MEASURE` / `NULL_MEASURE` / `NEGATIVE_VALUE` / `OUT_OF_RANGE` ของค่าวัดลำดับที่ i |
| 2 + 2n | `UNKNOWN_STATUS` |
| 3 + 2n | `UNKNOWN_ALARM` |

เคสที่พิสูจน์เรื่องนี้โดยตรงอยู่ใน `transform/parity.py`: ค่าวัดตัวแรกหลุดช่วงกับตัวหลังเป็น null
แล้วสลับกัน ลำดับ flag ต้องกลับกันด้วย

### ข้อต่างที่ยอมรับไว้ หนึ่งข้อ

string ที่เป็น `"nan"` ฉบับอ้างอิงเก็บเป็นค่า NaN จริงในคอลัมน์ `float8`
ทางใหม่เก็บเป็น `NULL` เพราะ pandas แยก NaN จาก "ไม่มีค่า" ไม่ได้ในคอลัมน์เดียว

ไม่กระทบข้อมูลชุดนี้ เพราะตัวจำลองไม่สร้าง string แบบนั้น
([`chaos.js`](../../simulator/lib/chaos.js) แปลงเป็น string ด้วย `String(number)`
ซึ่งได้ `"123.45"` เสมอ) และ `is_valid` ยังคิดเหมือนกันทั้งสองทาง
