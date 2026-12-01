# สูตรทั้งหมดในระบบ

เอกสารนี้บอกว่า**ระบบคำนวณอะไรอย่างไร** และคำนวณที่ไฟล์ไหน
ส่วนที่บอกว่า**สูตรและตัวเลขเอามาจากไหน** อยู่ที่ [`../references/`](../references/README.md)

> ก่อนนำตัวเลขไปรายงานต่อหน่วยงานภายนอก อ่าน
> [`../references/06-internal-models.md`](../references/06-internal-models.md) ก่อน
> มีบางสูตรที่กำหนดขึ้นเองใน project นี้ ไม่มีมาตรฐานรองรับ

---

## 1 · water balance (สมดุลน้ำ) และน้ำสูญเสีย

### โครงสร้าง water balance

```
น้ำเข้า DMA (System Input Volume)
 ├─ น้ำที่ใช้อย่างถูกต้อง (Authorized Consumption)
 │   ├─ น้ำจำหน่าย      (Billed Authorized — ออกใบแจ้งหนี้ได้)      ← billed_m3
 │   └─ ใช้ถูกต้องแต่ไม่เก็บเงิน     (Unbilled Authorized)    ← unbilled_authorized_m3
 └─ น้ำสูญเสีย (Water Losses)
     ├─ น้ำสูญเสียทางธุรกิจ (Apparent Losses)                 ← apparent_loss_m3
     │   ├─ มาตรอ่านค่าได้ต่ำกว่าจริง
     │   └─ ใช้น้ำโดยไม่ได้รับอนุญาต
     └─ น้ำสูญเสียทางกายภาพ (Real Losses)                            ← real_loss_m3

NRW = น้ำเข้า DMA − น้ำจำหน่าย
```

| ค่า | สูตร |
|---|---|
| `water_loss_m3` | `system_input_m3 − billed_m3 − unbilled_authorized_m3` |
| `nrw_m3` | `system_input_m3 − billed_m3` |
| `nrw_pct` | `100 × nrw_m3 / system_input_m3` |
| `apparent_loss_m3` | `billed_m3 × (ค่าเฉลี่ย abs(accuracy_error_pct) ของมาตรใน DMA / 100) + system_input_m3 × unauthorized_use_pct / 100` |
| `real_loss_m3` | `GREATEST(0, water_loss_m3 − apparent_loss_m3)` |

**น้ำสูญเสียทางธุรกิจ ไม่ได้ใช้ตัวเลขสมมติ** ส่วนที่มาตรอ่านต่ำกว่าจริงประเมินจาก
`dim_customer_meter.accuracy_error_pct` ที่บันทึกไว้ต่อมาตร แล้วเฉลี่ยใน DMA นั้น
ส่วนการใช้น้ำโดยไม่ได้รับอนุญาตใช้สัดส่วนที่ตั้งไว้ (ค่าเริ่มต้น 0.5%)
เพราะวัดตรงไม่ได้โดยธรรมชาติ

**การแยก apparent ออกจาก real สำคัญเพราะวิธีแก้ต่างกันคนละเรื่อง**
apparent แก้ด้วยการเปลี่ยนมาตรและตรวจการลักใช้น้ำ
real แก้ด้วยการซ่อมท่อและคุมแรงดัน
ถ้ารวมกันเป็นก้อนเดียวแล้วเรียกว่า "น้ำสูญเสีย" จะตัดสินใจลงทุนผิด

คำนวณที่ `etl/etl/jobs/mart/core_marts/nrw_daily.py` → `NRW_DAILY_SQL`

### การปรับเป็นอัตราต่อวันเต็ม

ตัวชี้วัดที่เทียบระหว่าง DMA ได้ต้องเป็นอัตราต่อวันเต็ม ไม่ใช่ปริมาณของช่วงที่มีข้อมูล

```
day_scale = 86400 / covered_seconds     ถ้า covered_seconds >= 900
            NULL                         ถ้าน้อยกว่านั้น
```

`covered_seconds` คือผลรวม `dt_seconds` ของแถวใน `fact_dma_flow` ชั่วโมงนั้น
ไม่ใช่จำนวน bucket ชั่วโมง

เงื่อนไข 900 วินาที (15 นาที) มีอยู่เพราะการปรับช่วงสั้นมากให้เป็นอัตราต่อวัน
ทำให้ตัวเลขเพี้ยนหลายสิบเท่า เคยเกิดขึ้นจริงตอนที่หารด้วยจำนวน bucket
ทำให้ CARL อ่านได้ 7,023 m³/วัน ขณะที่ความจริงคือ 480 m³/วัน

### ตัวชี้วัดที่เทียบระหว่าง DMA ได้

| ค่า | สูตร |
|---|---|
| `real_loss_l_conn_day` | `real_loss_m3 × 1000 × day_scale / connection_count` |
| `real_loss_m3_km_day` | `real_loss_m3 × day_scale / mains_length_km` |
| `carl_l_day` | `real_loss_m3 × 1000 × day_scale` |

### UARL และ ILI

```
UARL (ลิตร/วัน) = (18 × Lm + 0.8 × Nc + 25 × Lp) × P

  Lm = ความยาวท่อเมน (กม.)          ← dim_dma.mains_length_km
  Nc = จำนวนผู้ใช้น้ำ (ราย)           ← dim_dma.connection_count
  Lp = ความยาวท่อบริการ (กม.)        ← dim_dma.service_line_length_km
  P  = แรงดันเฉลี่ย (เมตร)            ← avg_pressure_bar × 10.197

ILI = CARL / UARL
```

**ทำไมต้องมี ILI เมื่อมี NRW % อยู่แล้ว**

NRW % เทียบข้าม DMA ไม่ได้อย่างเป็นธรรม DMA ชานเมืองที่มีท่อยาวต่อหนึ่งราย 11 เมตร
กับ DMA เมืองที่ 6 เมตร ย่อมมีน้ำรั่วพื้นฐานไม่เท่ากันโดยธรรมชาติ
และ DMA ที่แรงดันสูงกว่าก็รั่วมากกว่าที่ปริมาณท่อเท่ากัน

ILI หารด้วย "ระดับที่หลีกเลี่ยงไม่ได้ของ DMA นั้นเอง" จึงเทียบกันได้
ILI = 1 หมายถึงรั่วเท่าที่หลีกเลี่ยงไม่ได้ ซึ่งเป็นขีดจำกัดทางเทคนิค

ฟังก์ชัน `dw.uarl_l_day()` และ `dw.bar_to_m()` อยู่ที่ `etl/sql/012_helpers.sql`

**สัมประสิทธิ์ 18 / 0.8 / 25 เป็นค่าตามมาตรฐาน ห้ามแก้**
ถ้าแก้ ค่า ILI จะเทียบกับการประปาอื่นไม่ได้ ซึ่งทำลายเหตุผลทั้งหมดที่มี ILI
(ดู [ADR 0005](../planning/adr/0005-what-must-not-be-configurable.md))

### Minimum Night Flow

```
MNF              = min(min_flow_m3h) ในช่วง 01:00–04:00 เวลาท้องถิ่น
การใช้น้ำกลางคืนที่ปกติ = connection_count × legit_night_use_l_conn_h / 1000
น้ำรั่วกลางคืนสุทธิ    = MNF − การใช้น้ำกลางคืนที่ปกติ   (ต่ำสุด 0)
น้ำรั่วทั้งวันจาก MNF  = น้ำรั่วกลางคืนสุทธิ × Night-Day Factor
```

ช่วงตีหนึ่งถึงตีสี่คนแทบไม่ใช้น้ำ น้ำที่ยังไหลอยู่จึงเกือบทั้งหมดคือน้ำรั่ว
เป็นวิธีที่ทีมสำรวจใช้เลือก DMA ที่ควรเข้า step test ก่อน

**ถ้ายังไม่มีข้อมูลในช่วงนั้น `mnf_m3h` และ `net_night_flow_m3h` เป็น `NULL` ไม่ใช่ `0`**
เพราะ 0 หมายถึง "วัดแล้วไม่มีน้ำรั่ว" ซึ่งคนละเรื่องกับ "ยังไม่ได้วัด"

### มูลค่าความสูญเสีย

| ค่า | สูตร | ตอบคำถามว่า |
|---|---|---|
| `energy_lost_kwh` | `specific_energy_kwh_m3 × nrw_m3` | ใช้ไฟไปเท่าไรกับน้ำที่ขายไม่ได้ |
| `water_value_lost_thb` | `nrw_m3 × tariff_thb_m3` | **รายได้ที่หายไป** |
| `energy_cost_lost_thb` | `energy_lost_kwh × energy_tariff_thb_kwh` | ค่าไฟที่เสียไปกับน้ำที่หาย |
| `total_loss_cost_thb` | `nrw_m3 × production_cost_thb_m3 + energy_cost_lost_thb` | **ต้นทุนที่จ่ายจริงไปกับน้ำสูญเสีย** |

สองตัวท้ายตอบคำถามต่างกันและ **ห้ามบวกกัน**
"รายได้ที่หายไป" คือเงินที่ควรได้แต่ไม่ได้
"ต้นทุนที่จ่ายไป" คือเงินที่จ่ายออกไปแล้วกับน้ำที่หาย
การบวกสองค่านี้เป็นการนับซ้ำ

### การจัดระดับผลงาน

```
nrw_pct <= nrw_good_pct        → GOOD         (ค่าเริ่มต้น 15%)
nrw_pct <= nrw_acceptable_pct  → ACCEPTABLE   (25%)
nrw_pct <= nrw_poor_pct        → POOR         (35%)
มิฉะนั้น                        → CRITICAL
```

---

## 2 · การจัดอันดับ DMA ที่ควรสำรวจท่อรั่ว

คำนวณด้วย Python ที่ `etl/etl/jobs/mart/insights/leakage.py` → `build_leakage_candidates()`

### ความชันของแนวโน้ม

least squares บนชุดจุด (วันที่, ค่า) ต้องมีอย่างน้อย 3 จุด

```
slope = Σ(x − x̄)(y − ȳ) / Σ(x − x̄)²
```

`mnf_slope_m3h_day` คือความชันของน้ำรั่วกลางคืนสุทธิต่อวัน
บวกมากหมายถึงรอยรั่วกำลังโตขึ้น

### น้ำที่กู้คืนได้

```
น้ำรั่วที่หลีกเลี่ยงได้ = real_loss_m3_day − UARL_m3_day
recoverable_m3_day   = GREATEST(0, น้ำรั่วที่หลีกเลี่ยงได้) × leak_recovery_rate
recoverable_thb_year = recoverable_m3_day × 365 × (tariff_thb_m3 + production_cost_thb_m3)
```

**หักด้วย UARL ก่อน** เพราะส่วนที่หลีกเลี่ยงไม่ได้ซ่อมไปก็ไม่หาย
ถ้าไม่หัก จะประเมินผลตอบแทนสูงเกินจริงทุก DMA

`leak_recovery_rate` ค่าเริ่มต้น 0.70 — ไม่มีทีมไหนกู้คืนได้ 100%
เพราะรอยรั่วเล็กกระจายทั่วเครือข่ายหาไม่หมด

### คะแนนความเร่งด่วน

```
คะแนน =   min(35, ILI / ili_poor × 35)                    ← น้ำรั่วเทียบระดับที่หลีกเลี่ยงไม่ได้
        + min(25, max(0, nrw_pct − nrw_target_pct) × 1.5) ← เกินเป้าของ DMA เท่าไร
        + min(15, max(0, mnf_slope) × 10)                 ← รั่วกำลังโตขึ้นหรือทรงตัว
        + 20  ถ้าสงสัยท่อแตก                                ← เร่งด่วนที่สุด
        + min(15, recoverable_thb_year / 1,000,000 × 15)  ← ความคุ้มค่า

เพดาน 100

คะแนน >= 70 → CRITICAL   >= 50 → HIGH   >= 30 → MEDIUM   มิฉะนั้น LOW
```

น้ำหนักเหล่านี้ **กำหนดขึ้นเองใน project** ไม่ใช่มาตรฐาน
ดู [`../references/06-internal-models.md`](../references/06-internal-models.md)

"สงสัยท่อแตก" เป็นจริงเมื่อมี `BURST_MAIN` ที่ยังไม่เคลียร์
หรือพบ `FLOW_SURGE_3SIGMA` เกิน 3 ครั้งใน 24 ชั่วโมง

---

## 3 · ระดับบริการ

คำนวณที่ `etl/etl/jobs/mart/core_marts/service_level.py` → `SERVICE_LEVEL_SQL`

| ค่า | สูตร |
|---|---|
| `pressure_compliance_pct` | `100 × pressure_ok_samples / pressure_samples` |
| `low_pressure_minutes` | `(1 − pressure_ok_samples / pressure_samples) × hours_covered × 60` |
| `supply_hours` | จำนวนชั่วโมงที่แรงดันผ่านเกณฑ์เกินร้อยละ 90 ของเวลาในชั่วโมงนั้น |
| `continuity_pct` | `100 × supply_hours / hours_covered` |
| `connection_hours_lost` | `Σ(duration_hours × connections_affected)` ของช่วง alarm ที่ `affects_service` |

`is_pressure_ok` ตัดสินตอนโหลดเข้า `fact_dma_flow`
โดยเทียบ `zone_pressure_bar >= dim_dma.service_min_pressure_bar`
เกณฑ์จึงต่างกันได้ตาม DMA อาคารสูงต้องการแรงดันที่ทางเข้าสูงกว่าบ้านพักอาศัย

**`connection_hours_lost` เป็นตัวเลขที่ผู้บริหารดู** เพราะแปลงปัญหาทางเทคนิค
เป็นหน่วยที่เข้าใจได้: มีคนเดือดร้อนกี่รายและนานเท่าไร

### การจัดระดับ

```
pressure_ok / pressure_samples >= 0.99 → EXCELLENT
                               >= 0.95 → GOOD
                               >= 0.85 → MARGINAL
มิฉะนั้น                                → POOR
pressure_samples = 0                   → NO_DATA
```

---

## 4 · คุณภาพน้ำ

เกณฑ์อ่านจากตาราง `dw.ref_quality_limit` ไม่ hardcode
การเทียบทำตอนโหลดเข้า `fact_water_quality` ที่ `etl/etl/jobs/dw/facts/water_quality.py` → `FACT_QUALITY_SQL`

| พารามิเตอร์ | เกณฑ์ที่ตั้งไว้ | รหัสเมื่อไม่ผ่าน |
|---|---|---|
| คลอรีนอิสระคงเหลือ | 0.20 – 1.00 mg/L | `LOW_CHLORINE` / `HIGH_CHLORINE` |
| ความขุ่น | ไม่เกิน 4.00 NTU | `HIGH_TURBIDITY` |
| pH | 6.50 – 8.50 | `PH_OUT_OF_RANGE` |
| ค่าการนำไฟฟ้า | ไม่เกิน 1,200 µS/cm | `HIGH_CONDUCTIVITY` |

ที่มาของตัวเลขอยู่ที่ [`../references/02-water-quality.md`](../references/02-water-quality.md)

### การคิด compliance

```
สำหรับแต่ละพารามิเตอร์
  ค่าอยู่ในเกณฑ์      → true
  ค่าหลุดเกณฑ์        → false
  ไม่มีค่า            → NULL  (ไม่นับในตัวหาร)

compliance_pct = จำนวนที่ผ่าน / จำนวนที่มีค่า × 100
all_params_ok  = ทุกพารามิเตอร์ที่มีค่า ผ่านทั้งหมด
```

### การจัดระดับ

```
all_ok / sample_count >= 0.99 → COMPLIANT
                      >= 0.95 → MINOR_DEVIATION
                      >= 0.80 → NON_COMPLIANT
มิฉะนั้น                       → CRITICAL
```

### คลอรีนที่ปลาย DMA ต่ำกว่าที่สถานีเสมอ

ไม่ใช่ความผิดพลาด เป็นการสลายตัวตามเวลาที่น้ำเดินทาง

```
คลอรีนที่จุดปลาย = คลอรีนที่สถานี × exp(−k × เวลาที่น้ำอยู่ในระบบ)

เวลาที่น้ำอยู่ในระบบ = ระยะทาง / ความเร็วน้ำ + เวลาค้างในถัง × ตัวคูณการผสม
เวลาค้างในถัง      = ปริมาตรวัดน้ำในถัง / อัตราการจ่ายออก
```

ถังที่น้ำหมุนเวียนช้า (ถังใหญ่แต่จ่ายน้ำน้อย) ทำให้คลอรีนปลาย DMA ต่ำลงจริง
จึงต้องดูสองจุดต่อ DMA ถ้าดูจุดเดียวจะตอบไม่ได้ว่าคลอรีนต่ำเพราะจ่ายน้อยที่ต้นทาง
หรือเพราะสลายตัวระหว่างทาง ซึ่งแก้ต่างกันคนละวิธี

สูตรนี้อยู่ใน simulator (`simulator/lib/quality.js`) ไม่ใช่ใน ETL
ETL ไม่ได้ทำนายคลอรีน แต่วัดและเทียบเกณฑ์

---

## 5 · เครื่องสูบ

### ไฮดรอลิกและพลังงาน

คำนวณที่ `etl/etl/jobs/dw/facts/pump.py` → `FACT_PUMP_SQL`

| ค่า | สูตร |
|---|---|
| `head_bar` | `discharge_bar − suction_bar` |
| `hydraulic_kw` | `head_bar × 10⁵ × (flow_m3h / 3600) / 1000` |
| `efficiency_pct` | `100 × hydraulic_kw / power_kw` (เพดาน 95%) |
| `specific_energy_kwh_m3` | `power_kw / flow_m3h` |
| `volume_m3` | `flow_m3h × dt_seconds / 3600` |
| `energy_kwh` | `power_kw × dt_seconds / 3600` |

`specific_energy_kwh_m3` หน่วยลงตัวพอดี: kW ÷ (m³/h) = kWh/m³

### health index

```
health = 100
  − min(35, 35 × max(0, (motor_temp_c − temp_warn_c) / (temp_alarm_c − temp_warn_c)))
  − min(35, 35 × max(0, (vibration_mms − vib_warn_mms) / (vib_alarm_mms − vib_warn_mms)))
  − min(20, 20 × max(0, (70 − efficiency_pct) / 70))
  − min(10, 10 × max(0, (current_amp − current_warn_a) / (current_warn_a × 0.3)))

ต่ำสุด 0
```

**เป็น NULL เมื่อเครื่องไม่ได้เดิน** (`status` ไม่ใช่ `RUNNING` หรือ `FAULT`)
เครื่องที่จอดอยู่ไม่มีความร้อนและไม่สั่น ถ้าให้ 100 ช่วงที่จอดจะดันค่าเฉลี่ยรายวัน
ให้สวยเกินจริง

เกณฑ์ `temp_warn_c` / `vib_alarm_mms` ฯลฯ มาจาก `dim_device` ซึ่งเป็น SCD Type 2
fact ในอดีตจึงคำนวณด้วยเกณฑ์ที่ใช้ตอนนั้น

น้ำหนัก 35/35/20/10 **กำหนดขึ้นเองใน project**
ดู [`../references/06-internal-models.md`](../references/06-internal-models.md)

### การตรวจความผิดปกติ

`is_anomaly = true` เมื่อมีเหตุใดเหตุหนึ่งต่อไปนี้ และเก็บรายการไว้ใน `anomaly_reasons`

| รหัส | เงื่อนไข |
|---|---|
| `TEMP_ABOVE_ALARM` | `motor_temp_c > temp_alarm_c` |
| `VIB_ABOVE_ALARM` | `vibration_mms > vib_alarm_mms` |
| `CURRENT_ABOVE_WARN` | `current_amp > current_warn_a` |
| `SUCTION_BELOW_MIN` | เดินเครื่องอยู่และ `suction_bar < suction_min_bar` |
| `TEMP_SPIKE_3SIGMA` | `motor_temp_c > ค่าเฉลี่ย + 3 × sd` ของ 90 ค่าวัดก่อนหน้า |
| `VIB_SPIKE_3SIGMA` | เช่นเดียวกันกับความสั่น |
| `FLOW_COLLAPSE` | เดินเครื่องอยู่และ `flow_m3h < rated_flow_m3h × 0.15` |
| `EFFICIENCY_LOSS` | เดินเครื่องอยู่และ `efficiency_pct < 35` |
| `ENERGY_EXCESS` | `specific_energy_kwh_m3 > energy_benchmark × 1.6` |
| `LOW_DATA_QUALITY` | `dq_score < 0.6` |

การตรวจ 3 sigma ใช้หน้าต่าง 90 ค่าวัดก่อนหน้า (ประมาณ 3 นาทีที่รอบ 2 วินาที)
เป็นค่า baseline เฉพาะตัวของเครื่องนั้น จึงจับการเปลี่ยนแปลงผิดปกติได้
แม้ค่าสัมบูรณ์ยังไม่ถึงเกณฑ์ alarm

### การจัดอันดับงานบำรุงรักษา

คำนวณที่ `etl/etl/jobs/mart/insights/maintenance.py` → `build_maintenance_priority()`

```
วันถึงเกณฑ์ = (health_ปัจจุบัน − health_action_threshold) / |health_slope|
              คิดเฉพาะเมื่อ health_slope < −0.01

คะแนนเสี่ยง =   (100 − health) × 0.45
              + min(20, alarms_7d × 4)
              + min(15, downtime_minutes_7d / 8)
              + min(15, max(0, −health_slope) × 3)
              + 10  ถ้าวันถึงเกณฑ์ <= 7
              + min(8, specific_energy_slope × 800)

              × น้ำหนักความสำคัญ × น้ำหนักผลกระทบ

น้ำหนักความสำคัญ  A = 1.00  B = 0.75  C = 0.50
น้ำหนักผลกระทบ    0.7 + 0.3 × (ผู้ใช้น้ำที่ DMA นี้มี / ผู้ใช้น้ำสูงสุดในระบบ)

ถ้าขาดการสื่อสาร  คะแนนไม่ต่ำกว่า 45

คะแนน >= 70 → CRITICAL   >= 50 → HIGH   >= 30 → MEDIUM   มิฉะนั้น LOW
```

**น้ำหนักผลกระทบเป็นสิ่งที่ทำให้ต่างจากโรงงานทั่วไป**
เครื่องสูบของ DMA ที่มีผู้ใช้น้ำสามพันรายสำคัญกว่าเครื่องที่กำลังเท่ากัน
ใน DMA ที่มีเก้าร้อยราย แม้สุขภาพเครื่องเท่ากัน

`specific_energy_slope` ที่เพิ่มขึ้นเป็นสัญญาณใบพัดหรือซีลสึก
ซึ่งมักปรากฏ**ก่อน**ที่ความสั่นจะบอก จึงมีน้ำหนักในคะแนนด้วย

### ความน่าเชื่อถือ

คำนวณที่ `etl/etl/jobs/mart/core_marts/reliability.py` → `RELIABILITY_SQL`

```
MTBF (ชม.)        = uptime_minutes / 60 / failure_count
MTTR (ชม.)        = downtime_minutes / 60 / failure_count
availability_pct = 100 × uptime / (uptime + downtime)
```

`failure_count` นับเฉพาะช่วง alarm ที่ `dim_alarm.is_downtime = true`
`uptime_minutes` นับจากจำนวนค่าวัดที่ `is_running` คูณรอบการวัด

---

## 6 · พลังงาน

คำนวณที่ `etl/etl/jobs/mart/core_marts/energy_performance.py` → `ENERGY_PERFORMANCE_SQL`

| ค่า | สูตร |
|---|---|
| `specific_energy_kwh_m3` | `energy_kwh / volume_m3` |
| `excess_kwh` | `GREATEST(0, energy_kwh − benchmark × volume_m3)` |
| `excess_cost_thb` | `excess_kwh × energy_tariff_thb_kwh` |
| `kwh_per_billed_m3` | `specific_energy_kwh_m3 × system_input_m3 / billed_m3` |

**`kwh_per_billed_m3` คือตัวเลขที่ผู้บริหารการประปาสนใจจริง**
สูงกว่า `specific_energy_kwh_m3` เสมอ เพราะพลังงานส่วนหนึ่งถูกใช้สูบน้ำที่รั่วทิ้งไป

ตัวอย่าง: DMA ที่ใช้ 0.30 kWh/m³ และมี NRW 35%
จะมี `kwh_per_billed_m3` = 0.30 ÷ 0.65 = 0.46 kWh ต่อน้ำจำหน่าย 1 m³
คือจ่ายค่าไฟเพิ่ม 54% ต่อหน่วยที่ขายได้ เทียบกับ DMA ที่ไม่มีน้ำสูญเสีย

---

## 7 · คุณภาพข้อมูล

```
dq_score = max(0, 1.0 − Σ โทษของทุก flag ที่ติด)
```

รายการ flag และโทษอยู่ที่ [../datalake/03-data-quality.md](../datalake/03-data-quality.md)

```
fail_ratio = rows_failed / rows_total

fail_ratio >= critical_ratio → critical
fail_ratio >= warn_ratio     → warning
มิฉะนั้น                      → info
```

ค่าโทษของแต่ละ flag และเกณฑ์ critical/warn **กำหนดขึ้นเองใน project**

---

## ตารางสรุป: สูตรไหนอยู่ไฟล์ไหน

| กลุ่มสูตร | ไฟล์ |
|---|---|
| ค่าทางไฟฟ้าและไฮดรอลิกของเครื่องสูบ, health index, anomaly | `etl/etl/jobs/dw/facts/pump.py` → `FACT_PUMP_SQL` |
| แรงดันเทียบเกณฑ์, ตรวจท่อแตกด้วย 3 sigma | `etl/etl/jobs/dw/facts/dma_flow.py` → `FACT_DMA_FLOW_SQL` |
| เทียบเกณฑ์คุณภาพน้ำ | `etl/etl/jobs/dw/facts/water_quality.py` → `FACT_QUALITY_SQL` |
| water balance รายชั่วโมง | `etl/etl/jobs/dw/facts/hourly.py` → `DMA_HOURLY_SQL` |
| NRW, UARL, ILI, MNF, มูลค่าความสูญเสีย | `etl/etl/jobs/mart/core_marts/nrw_daily.py` → `NRW_DAILY_SQL` |
| ระดับบริการ | `etl/etl/jobs/mart/core_marts/service_level.py` → `SERVICE_LEVEL_SQL` |
| compliance คุณภาพน้ำรายวัน | `etl/etl/jobs/mart/core_marts/water_quality.py` → `WATER_QUALITY_SQL` |
| MTBF / MTTR | `etl/etl/jobs/mart/core_marts/reliability.py` → `RELIABILITY_SQL` |
| พลังงานและ kWh ต่อน้ำจำหน่าย | `etl/etl/jobs/mart/core_marts/energy_performance.py` → `ENERGY_PERFORMANCE_SQL` |
| ความชันของแนวโน้ม, คะแนนความเร่งด่วน, คะแนนความเสี่ยง | `etl/etl/jobs/mart/insights/` |
| กฎคุณภาพข้อมูลระดับแถว | `etl/etl/transform/quality.py` |
| UARL, แปลง bar เป็นเมตร, date_sk, shift_sk | `etl/sql/012_helpers.sql` |
| เกณฑ์คุณภาพน้ำ (ข้อมูล ไม่ใช่โค้ด) | `dw.ref_quality_limit` |
| ฟิสิกส์ของการจำลอง (ไม่ใช่การวิเคราะห์) | `simulator/lib/pump.js`, `dma.js`, `quality.js` |
