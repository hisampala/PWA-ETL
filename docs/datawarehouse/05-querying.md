# วิธี query warehouse ให้ได้คำตอบที่ถูก

> **สรุปแบบอ่านง่าย**
>
> ไฟล์นี้สำหรับคนที่เขียน SQL หรือทำ dashboard เอง
>
> มีกับดัก 9 ข้อที่ทำให้ได้ตัวเลขที่ "ดูเหมือนถูก" แต่ผิด
> ที่พบบ่อยที่สุดคือลืมกรอง `is_current` ตอน join ข้อมูลเครื่องสูบ
> ซึ่งจะได้คำตอบเป็นจำนวนเท่าของจำนวนเวอร์ชันที่เครื่องนั้นมี
>
> ภาพรวมทั้งระบบสำหรับผู้บริหารอยู่ที่ [../README.md](../README.md)


```bash
make psql    # เปิด psql เข้าฐานข้อมูล
make db      # เปิด pgweb บน browser
```

---

## เริ่มจากตารางไหน

| คำถาม | อ่านจาก |
|---|---|
| ตอนนี้เป็นอย่างไร | `mart.v_*_live`, `mart.v_alarm_active` |
| ย้อนหลังเป็นกราฟ | `mart.v_*_trend_1m` (ละเอียด) หรือ `v_*_trend_1h` (ยาว) |
| เทียบวันต่อวัน | `mart.*_daily` |
| ควรทำอะไรก่อน | `mart.leakage_candidates`, `mart.maintenance_priority` |
| ค่าวัดดิบวินาทีต่อวินาที | `dw.fact_*` — ใช้เมื่อจำเป็นเท่านั้น |

**อย่าเริ่มที่ `dw.fact_pump_telemetry`** ถ้าคำถามตอบได้จาก `mart` หรือ view
fact ดิบมีแถวใหม่ทุก 2 วินาทีต่อเครื่อง query ที่ไม่กรองเวลาจะสแกนเป็นล้านแถว

---

## กับดัก 9 ข้อ

### 1. ลืมกรอง `is_current` ตอน join `dim_device`

`dim_device` เป็น SCD Type 2 เครื่องหนึ่งตัวมีได้หลายแถว

```sql
-- ผิด: ได้แถวซ้ำตามจำนวนเวอร์ชันของเครื่องนั้น
SELECT d.device_code, count(*)
  FROM dw.fact_alarm_episode e
  JOIN dw.dim_device d ON d.device_code = e.device_code   -- join ด้วยรหัส
 GROUP BY 1;

-- ถูก: join ด้วย surrogate key ซึ่งชี้เวอร์ชันที่เป็นจริงตอนนั้น
SELECT d.device_code, count(*)
  FROM dw.fact_alarm_episode e
  JOIN dw.dim_device d ON d.device_sk = e.device_sk
 GROUP BY 1;
```

**ถ้าต้องการสถานะปัจจุบันของเครื่อง** (เช่นเกณฑ์ alarm ที่ใช้อยู่วันนี้)
ให้ join ด้วย `device_code` **พร้อม** `WHERE d.is_current`

**ถ้าต้องการรู้ว่าตอนนั้นใช้เกณฑ์อะไร** ให้ join ด้วย `device_sk` เท่านั้น
นี่คือเหตุผลทั้งหมดที่ระบบเก็บ SCD2

### 2. ไม่กรองเวลาเมื่ออ่าน fact

```sql
-- ผิด: สแกนทุก chunk ทุกวันที่เก็บไว้
SELECT avg(vibration_mms) FROM dw.fact_pump_telemetry WHERE device_sk = 42;

-- ถูก: TimescaleDB ตัด chunk ที่ไม่เกี่ยวออกได้
SELECT avg(vibration_mms) FROM dw.fact_pump_telemetry
 WHERE device_sk = 42 AND event_ts >= now() - INTERVAL '24 hours';
```

ตัวกรองเวลาต้องอยู่บนคอลัมน์เวลาของ hypertable ตรง ๆ (`event_ts` หรือ `hour_ts`)
ถ้าห่อด้วยฟังก์ชัน เช่น `date(event_ts) = ...` จะตัด chunk ไม่ได้

### 3. อ่านเปอร์เซ็นต์โดยไม่ดูจำนวนตัวอย่าง

```sql
-- ผิด: จุดที่มีตัวอย่าง 2 ตัวจะขึ้นอันดับหนึ่งเท่ากับจุดที่มี 2,000 ตัว
SELECT point_code, overall_compliance_pct
  FROM mart.water_quality_daily WHERE date_sk = 20261127
 ORDER BY 2 DESC;

-- ถูก
SELECT point_code, overall_compliance_pct, sample_count
  FROM mart.water_quality_daily
 WHERE date_sk = 20261127 AND sample_count >= 10
 ORDER BY 2 DESC;
```

ใช้ได้กับทุกคอลัมน์ที่ลงท้าย `_pct` ในทุก mart

### 4. ลืมกรอง `window_days` ของ `alarm_pareto`

ตารางนี้เก็บทั้งหน้าต่าง 7 วันและ 30 วันไว้ด้วยกัน

```sql
-- ผิด: นับซ้อนสองหน้าต่าง ตัวเลขเกินความจริงเกือบเท่าตัว
SELECT alarm_code, sum(episode_count) FROM mart.alarm_pareto GROUP BY 1;

-- ถูก
SELECT alarm_code, sum(episode_count) FROM mart.alarm_pareto
 WHERE window_days = 7 GROUP BY 1;
```

### 5. คิดว่าแถวของวันนี้ครบแล้ว

`mart.nrw_daily` นับจากชั่วโมงที่**จบแล้ว**เท่านั้น

```sql
-- ผิด: เทียบวันนี้ที่ยังไม่จบกับเมื่อวานที่จบแล้ว
SELECT full_date, system_input_m3 FROM mart.nrw_daily
 WHERE dma_code = 'DMA-0101' ORDER BY full_date DESC LIMIT 2;

-- ถูก: เทียบเฉพาะวันที่จบแล้ว
SELECT full_date, system_input_m3 FROM mart.nrw_daily
 WHERE dma_code = 'DMA-0101' AND full_date < current_date
 ORDER BY full_date DESC LIMIT 2;
```

กับดักนี้ทำให้เห็น "น้ำจ่ายลดลงฮวบฮาบ" ทุกเช้าทั้งที่ไม่มีอะไรเกิดขึ้น

### 6. นับเวลาด้วยจำนวนแถว

```sql
-- ผิด: สมมติว่าทุกแถวห่างกัน 2 วินาทีเสมอ นับต่ำกว่าจริงราว 14%
SELECT count(*) * 2.0 / 60 AS running_minutes
  FROM dw.fact_pump_telemetry WHERE is_running;

-- ถูก: dt_seconds คือช่วงเวลาที่แถวนั้นแทนจริง
SELECT sum(dt_seconds) / 60 AS running_minutes
  FROM dw.fact_pump_telemetry WHERE is_running;
```

`dt_seconds` ถูกจำกัดช่วงไว้ที่ 0.5–120 วินาที ช่วงที่ข้อมูลหายยาวกว่านั้น
จึงไม่ถูกนับเป็นเวลาเดินเครื่อง

### 7. อ่าน `NULL` เป็น 0 หรือเป็น false

ค่าที่เซ็นเซอร์ไม่ส่งมา และค่าที่ถูกตัดเพราะหลุดช่วงที่เป็นไปได้ ได้ `NULL`

```sql
-- ผิด: เครื่องที่หยุด (health_index เป็น NULL) จะถูกนับเป็นสุขภาพ 0 และลากค่าเฉลี่ยลง
SELECT avg(COALESCE(health_index, 0)) FROM dw.fact_pump_telemetry;

-- ถูก: avg ข้าม NULL ให้เองอยู่แล้ว
SELECT avg(health_index) FROM dw.fact_pump_telemetry;
```

`health_index` เป็น `NULL` เมื่อเครื่องไม่ได้เดิน **ไม่ใช่ 0 และไม่ใช่ 100**
เครื่องที่จอดอยู่ไม่ใช่เครื่องที่สุขภาพแย่ และไม่ใช่เครื่องที่สุขภาพดี

### 8. เรียก `dw.date_sk_at()` ในคำสั่งที่สแกนเป็นล้านแถว

ฟังก์ชันนี้ถูกต้องและสะดวกสำหรับ query ทีละน้อยแถว
แต่ **PostgreSQL ไม่ inline มัน** จึงจ่ายค่าเรียกฟังก์ชันทุกแถว

```sql
-- ช้า: 5,503–8,455 ms บน 1.59 ล้านแถว
SELECT dw.date_sk_at(event_ts) d, count(*)
  FROM stg.pump_telemetry
 WHERE event_ts >= current_date GROUP BY 1;

-- เร็ว: 1,138–1,806 ms ผลลัพธ์เท่ากันทุกแถว
SELECT to_char((event_ts AT TIME ZONE 'Asia/Bangkok')::date, 'YYYYMMDD')::int d, count(*)
  FROM stg.pump_telemetry
 WHERE event_ts >= current_date GROUP BY 1;
```

**เร็วกว่าเพราะ cast เป็น `date` ก่อนเรียก `to_char`** — `to_char` บน timestamp
ต้องตีความ format ของทั้งวันและเวลา วัดได้ว่าต่างกัน 13 เท่า (22,001 vs 1,667 ms)

**ถ้า fact มีคอลัมน์ `date_sk` อยู่แล้ว ให้ใช้คอลัมน์นั้น** ไม่ต้องคำนวณใหม่
`dw.fact_pump_telemetry` มี `date_sk` เป็นคอลัมน์จริง การ `GROUP BY date_sk`
ใช้เวลา 2 วินาทีบนจำนวนแถวเท่ากัน

### 9. สับสนเรื่องเขตเวลา

ทุกคอลัมน์เวลาเป็น `TIMESTAMPTZ` เก็บเป็น UTC ภายใน
แต่ `date_sk` คำนวณด้วยเขตเวลา **Asia/Bangkok**

```sql
-- date_sk มาจาก dw.date_sk_at() ซึ่งแปลงเป็นเวลาไทยก่อนตัดวัน
SELECT dw.date_sk_at(now());       -- 20261127 ตามวันของไทย
```

ผลที่ต้องรู้: ข้อมูลเวลา 00:30 ของไทยจะอยู่ใน `date_sk` ของวันไทย
ไม่ใช่วันของ UTC ถ้าเขียน query ที่ตัดวันเอง ต้องใส่ `AT TIME ZONE 'Asia/Bangkok'`
ไม่อย่างนั้นจะได้ตัวเลขที่ไม่ตรงกับ mart

---

## query ตัวอย่างที่ใช้ได้เลย

**10 โซนที่ควรส่งทีมสำรวจก่อน**

```sql
SELECT dma_code, priority_band, ili, nrw_pct,
       round(recoverable_thb_year::numeric) AS recoverable_thb_year,
       recommended_action
  FROM mart.leakage_candidates
 ORDER BY priority_score DESC
 LIMIT 10;
```

**เครื่องสูบที่สุขภาพแย่ลงเร็วที่สุด**

```sql
SELECT device_code, criticality, health_index,
       round(health_slope_per_day::numeric, 2) AS slope_per_day,
       round(days_to_threshold::numeric) AS days_left,
       connections_at_risk
  FROM mart.maintenance_priority
 WHERE health_slope_per_day < 0
 ORDER BY risk_score DESC
 LIMIT 10;
```

**ค่าไฟต่อน้ำที่ขายได้ แยกตามเขต เดือนนี้**

```sql
SELECT area_code,
       round(sum(energy_kwh)::numeric) AS kwh,
       round(sum(energy_cost_thb)::numeric) AS cost_thb,
       round(avg(kwh_per_billed_m3)::numeric, 3) AS kwh_per_billed_m3
  FROM mart.energy_performance_daily
 WHERE full_date >= date_trunc('month', current_date)
 GROUP BY 1
 ORDER BY 3 DESC;
```

**จุดเก็บตัวอย่างที่คุณภาพน้ำไม่ผ่านเกณฑ์ 7 วันล่าสุด**

```sql
SELECT point_code, point_type, full_date, worst_violation,
       round(overall_compliance_pct::numeric, 1) AS compliance_pct, sample_count
  FROM mart.water_quality_daily
 WHERE full_date >= current_date - 7
   AND violation_count > 0
   AND sample_count >= 5
 ORDER BY compliance_pct ASC;
```

**pipeline ยังตามทันไหม**

```sql
SELECT * FROM mart.v_pipeline_health;
SELECT * FROM mart.v_etl_job_status ORDER BY started_at DESC NULLS LAST;
```

คำสั่ง `make` ที่ห่อ query เหล่านี้ไว้แล้ว: `make nrw`, `make leaks`,
`make marts`, `make quality`, `make status`, `make dq`

---

## ก่อนเชื่อตัวเลขที่ได้

ไล่สามข้อนี้ทุกครั้งที่ตัวเลขดูน่าสงสัย

1. **`mart.dq_daily` ของวันนั้น `completeness_pct` เท่าไร** ถ้าต่ำ ตัวเลขทุกตัวอ่อนแรงลงตามกัน
2. **`sample_count` ของแถวนั้นเท่าไร** เปอร์เซ็นต์จากตัวอย่างไม่กี่ตัวไม่มีความหมาย
3. **ค่านั้นเป็นเกณฑ์ที่เราตั้งเองหรือมาตรฐานสากล** ดู [`../references/README.md`](../references/README.md)
   ค่าที่เราตั้งเอง (🔴) ใช้จัดลำดับงานภายในได้ แต่รายงานออกนอกองค์กรไม่ได้
