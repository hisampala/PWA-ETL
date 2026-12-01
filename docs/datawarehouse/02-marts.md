# data mart ทุกตัว

> **สรุปแบบอ่านง่าย**
>
> ไฟล์นี้คือรายการตารางคำตอบทั้งหมดที่ dashboard อ่าน
> แต่ละตารางตอบคำถามเดียว เช่น "DMA ไหนน้ำรั่วมากที่สุด" หรือ "เครื่องไหนควรซ่อมก่อน"
>
> **ทุกตารางในไฟล์นี้ลบแล้วสร้างใหม่ได้** ด้วยคำสั่งเดียว ไม่ใช่ข้อมูลต้นฉบับ
> ข้อมูลต้นฉบับอยู่ใน schema `dw` ซึ่งลบไม่ได้
>
> ภาพรวมทั้งระบบสำหรับผู้บริหารอยู่ที่ [../README.md](../README.md)


`mart` มี 11 ตารางและ 16 view

**ตาราง** คือผลคำนวณที่ job เขียนไว้ล่วงหน้า เปิดอ่านเร็วแต่ข้อมูลเก่าได้ถึง 5 นาที
**view** คือ query ที่คำนวณสด ๆ ตอนเปิด ข้อมูลใหม่เสมอแต่หนักกว่า

เส้นแบ่ง: ตัวเลขที่ต้องการ "เดี๋ยวนี้" (แรงดันตอนนี้ alarm ที่ยังค้าง) ใช้ view
ตัวเลขที่ต้องย้อนหลังและเทียบวันต่อวัน ใช้ตาราง

---

## ตารางทั้ง 11 ตัว

| ตาราง | grain (1 แถว = ) | job ที่สร้าง | dashboard ที่ใช้ |
|---|---|---|---|
| `nrw_daily` | 1 วัน × 1 DMA | `build_core_marts` | 02 NRW water balance |
| `service_level_daily` | 1 วัน × 1 DMA | `build_core_marts` | 03 quality & service |
| `water_quality_daily` | 1 วัน × 1 จุดเก็บตัวอย่าง | `build_core_marts` | 03 quality & service |
| `device_health_daily` | 1 วัน × 1 เครื่องสูบ | `build_core_marts` | 04 asset & energy |
| `energy_performance_daily` | 1 วัน × 1 เครื่องสูบ | `build_core_marts` | 04 asset & energy |
| `alarm_pareto` | 1 หน้าต่างเวลา × 1 เขต × 1 รหัส alarm | `build_core_marts` | 04 asset & energy |
| `reliability_monthly` | 1 เดือน × 1 เครื่องสูบ | `build_core_marts` | 04 asset & energy |
| `customer_meter_insight` | 1 มาตรวัดน้ำผู้ใช้ (สถานะล่าสุด) | `build_core_marts` | 02 NRW water balance |
| `leakage_candidates` | 1 DMA (สถานะล่าสุด) | `build_leakage_candidates` | 02 NRW water balance |
| `maintenance_priority` | 1 เครื่องสูบ (สถานะล่าสุด) | `build_maintenance_priority` | 04 asset & energy |
| `dq_daily` | 1 วัน (ทั้งระบบ) | `run_quality_checks` (สร้างใหม่ทุก 900 วินาที) | 05 pipeline & DQ |

**ข้อสังเกตเรื่อง grain** — 4 ตารางเป็น "สถานะล่าสุด" ไม่ใช่รายวัน
(`leakage_candidates`, `maintenance_priority`, `customer_meter_insight`)
ตารางกลุ่มนี้ **ไม่เก็บประวัติ** ทุกครั้งที่ job รันจะเขียนทับค่าเดิม
ถ้าต้องการย้อนดูว่าสัปดาห์ก่อน DMA ไหนขึ้นอันดับหนึ่ง ต้องดูจาก `nrw_daily` แทน

---

## 1. `nrw_daily` — น้ำสูญเสียรายวันราย DMA

ตารางที่สำคัญที่สุดของระบบ 36 คอลัมน์ แบ่งเป็น 5 กลุ่ม

| กลุ่ม | คอลัมน์หลัก | ใช้ทำอะไร |
|---|---|---|
| water balance | `system_input_m3`, `billed_m3`, `water_loss_m3`, `apparent_loss_m3`, `real_loss_m3` | โครงสร้างบัญชีน้ำตาม IWA |
| ตัวชี้วัดเทียบข้าม DMA | `real_loss_l_conn_day`, `real_loss_m3_km_day`, `uarl_l_day`, `carl_l_day`, `ili` | เทียบ DMA ใหญ่กับ DMA เล็กได้อย่างยุติธรรม |
| MNF | `mnf_m3h`, `legit_night_use_m3h`, `net_night_flow_m3h`, `leakage_from_mnf_m3_day` | ยืนยันตัวเลขรั่วด้วยวิธีที่สองที่ไม่พึ่งข้อมูลบิล |
| มูลค่า | `water_value_lost_thb`, `energy_cost_lost_thb`, `total_loss_cost_thb` | แปลงน้ำรั่วเป็นเงินเพื่อใช้ตัดสินใจงบ |
| เทียบเป้า | `nrw_target_pct`, `vs_target_pp`, `performance_band` | GOOD / ACCEPTABLE / POOR / CRITICAL |

**อ่าน `ili` ไม่ใช่ `nrw_pct`** เมื่อเทียบระหว่าง DMA
`nrw_pct` ขึ้นกับว่า DMA นั้นขายน้ำได้มากแค่ไหน DMA ที่คนใช้น้ำน้อยจะดู NRW สูงทั้งที่รั่วเท่ากัน
เหตุผลเต็มอยู่ที่ [`../references/01-water-loss.md`](../references/01-water-loss.md)

**`system_input_m3` นับจากชั่วโมงที่จบแล้วเท่านั้น** job ใช้ `date_trunc('hour', now())`
เป็นเพดาน ดังนั้นแถวของวันนี้จะไม่ครบจนถึงเที่ยงคืน **ห้ามเทียบแถววันนี้กับแถวเมื่อวาน**
ยกเว้นตอนระบบเพิ่งเริ่มรันและยังไม่มีชั่วโมงที่จบเลย job จะยอมใช้ชั่วโมงปัจจุบัน
เพื่อไม่ให้ dashboard ว่างในชั่วโมงแรก

## 2. `service_level_daily` — ระดับบริการที่ผู้ใช้น้ำรู้สึกได้

| คอลัมน์ | ความหมาย |
|---|---|
| `pressure_compliance_pct` | สัดส่วนตัวอย่างที่แรงดันถึงเกณฑ์ของ DMA นั้น |
| `service_min_pressure_bar` | เกณฑ์ที่ใช้ตัดสิน มาจาก `dim_dma` ต่อ DMA ไม่ใช่ค่าเดียวทั้งระบบ |
| `supply_hours` / `continuity_pct` | จ่ายน้ำได้ตามเกณฑ์กี่ชั่วโมงใน 24 ชั่วโมง |
| `connection_hours_lost` | ชั่วโมง × จำนวนราย ที่น้ำไม่ถึงเกณฑ์ |
| `reservoir_min_hours_storage` | น้ำในถังเหลือพอจ่ายได้อีกกี่ชั่วโมงถ้าน้ำเข้าหยุด |

**`connection_hours_lost` สมมติว่าทั้ง DMA ไม่มีน้ำพร้อมกัน** ซึ่งมากกว่าความจริง
เมื่อเกิดแรงดันตกบางส่วน ใช้เปรียบเทียบความรุนแรงระหว่างเหตุการณ์ได้
แต่ใช้เป็นตัวเลขรายงานต่อผู้กำกับไม่ได้ ดู [`../references/05-reliability.md`](../references/05-reliability.md)

## 3. `water_quality_daily` — คุณภาพน้ำเทียบเกณฑ์

ตารางเดียวในระบบที่เกณฑ์ **มีผลทางกฎหมาย** เกณฑ์อยู่ใน `dw.ref_quality_limit`

| คอลัมน์ | ความหมาย |
|---|---|
| `sample_count` | **ต้องอ่านทุกครั้งที่อ่าน `*_compliance_pct`** |
| `chlorine_compliance_pct` ฯลฯ | สัดส่วนตัวอย่างที่ผ่านเกณฑ์ของค่านั้น |
| `overall_compliance_pct` | ผ่านทุกค่าในตัวอย่างเดียวกัน |
| `worst_violation` | ค่าที่ผิดเกณฑ์หนักสุดของวันนั้น |
| `compliance_band` | จัดระดับเพื่อใช้สีบน dashboard |

**`NULL` ไม่นับเป็นทั้งผ่านและไม่ผ่าน** จุดที่เซ็นเซอร์เสียจะได้ `compliance_pct` สูง
เพราะตัวอย่างที่เหลือน้อยและผ่านหมด `sample_count` คือตัวที่เปิดโปงกรณีนี้

## 4. `device_health_daily` — สุขภาพเครื่องสูบรายวัน

| คอลัมน์ | ความหมาย |
|---|---|
| `avg_health_index` / `min_health_index` | คะแนน 0–100 คำนวณจากอุณหภูมิ ความสั่น ประสิทธิภาพ แรงดันด้านดูด |
| `health_trend_7d` | ทิศทางคะแนน 7 วัน ลบคือแย่ลง |
| `availability_pct` | สัดส่วนเวลาที่เครื่องเดินได้ **เครื่องสำรองจะต่ำโดยธรรมชาติ** |
| `risk_score` / `risk_band` | ความเสี่ยงที่ถ่วงด้วยความสำคัญของเครื่องแล้ว |

**คะแนนเป็น `NULL` เมื่อเครื่องหยุด ไม่ใช่ 100** เครื่องที่จอดอยู่ไม่ใช่เครื่องที่สุขภาพดี
สูตรและเหตุผลอยู่ที่ [03-formulas.md](03-formulas.md)
และคำเตือนเรื่องการใช้คะแนนนี้อยู่ที่ [`../references/06-internal-models.md`](../references/06-internal-models.md)

**`running_minutes` และ `availability_pct` คิดจากเวลาจริง ไม่ใช่จำนวนตัวอย่าง**
(แก้เมื่อ 2026-11-28) เดิมใช้ `running_samples * 2.0 / 60` ซึ่งสมมติว่าทุกแถว
ห่างกัน 2 วินาทีเสมอ ตอนนี้ใช้ `sum(dt_seconds) FILTER (WHERE is_running)`
และ `availability_pct` = เวลาที่เดิน ÷ เวลาที่มีข้อมูล เป็นบั๊กคลาสเดียวกับที่
แก้ไปแล้วใน `reliability_monthly` ดู [`../references/05-reliability.md`](../references/05-reliability.md)

**ตัวเลขของชั่วโมงที่กำลังเดินอยู่เข้า mart นี้ช้าได้ถึง ~70 นาที**
เพราะอ่านจาก `dw.cagg_pump_1h_roll` ที่ปิด real-time aggregation ไว้โดยตั้งใจ
ตัวเลขของชั่วโมงที่จบแล้วถูกต้องครบ ค่าที่ต้องสดระดับวินาทีอ่านจาก `mart.v_pump_live`
เหตุผลอยู่ที่ [04-timescale-retention.md](04-timescale-retention.md)

**mart นี้รวมตาม `device_code` ไม่ใช่ `device_sk`** เพราะ `dim_device` เป็น SCD Type 2
วันที่ข้อมูลหลักของอุปกรณ์เปลี่ยน จะมี `device_sk` สองตัวที่ `device_code` เดียวกัน
มีข้อมูลในวันเดียวกัน ถ้ารวมตาม `device_sk` จะได้สองแถวต่อ `(date_sk, device_code)`
แล้ว `ON CONFLICT` ล้มด้วย `CardinalityViolation` ทั้งวัน (พบจริงเมื่อ 2026-11-28)
`energy_performance_daily` และ `reliability_monthly` ใช้กฎเดียวกัน

## 5. `energy_performance_daily` — พลังงานและต้นทุนการสูบ

| คอลัมน์ | ความหมาย |
|---|---|
| `specific_energy_kwh_m3` | kWh ต่อน้ำ 1 m³ ที่สูบจ่าย |
| `kwh_per_billed_m3` | kWh ต่อน้ำ 1 m³ ที่**ขายได้** สูงกว่าตัวบน เพราะน้ำที่รั่วก็ใช้ไฟสูบ |
| `benchmark_kwh_m3` / `excess_kwh` / `excess_cost_thb` | ส่วนที่เกินเกณฑ์ |

**ห้ามเทียบ `specific_energy_kwh_m3` ระหว่างสถานีที่ความสูงสูบไม่เท่ากัน**
สถานีที่ต้องสูบขึ้นที่สูงกินไฟต่อ m³ มากกว่าโดยธรรมชาติ ไม่ใช่เพราะเครื่องแย่

**`energy_cost_thb` ใช้อัตราค่าไฟอัตราเดียว** ไม่มีค่าความต้องการพลังไฟฟ้า
และไม่มีอัตราตามช่วงเวลา **ตัวเลขนี้ใช้ดูแนวโน้มได้ แต่ตั้งงบไม่ได้**
ดู [`../references/04-energy.md`](../references/04-energy.md)

## 6. `alarm_pareto` — alarm ไหนกินเวลามากที่สุด

grain มี `window_days` อยู่ในคีย์ job สร้างทั้ง 7 วันและ 30 วันทุกรอบ
**query ต้องใส่ `WHERE window_days = 7` เสมอ** ไม่อย่างนั้นจะได้ตัวเลขซ้อนสองหน้าต่าง

| คอลัมน์ | ความหมาย |
|---|---|
| `episode_count` / `total_minutes` | จำนวนครั้งและเวลารวมที่ alarm นั้นค้าง |
| `connection_hours_affected` | ผลกระทบที่ถ่วงด้วยจำนวนผู้ใช้น้ำ |
| `pct_of_total` / `cum_pct` / `pareto_rank` | ใช้วาดกราฟ Pareto หา 20% ที่ก่อปัญหา 80% |

## 7. `reliability_monthly` — MTBF, MTTR, availability

grain เป็นเดือน job คำนวณย้อนหลัง 3 เดือนทุกรอบ

`uptime_minutes` คำนวณจาก `sum(dt_seconds)` ของแถวที่สถานะเป็น RUNNING
ไม่ใช่การนับจำนวนแถวคูณคาบคงที่ (วิธีเดิมนับต่ำกว่าจริงราว 14%)

`mtbf_hours` เป็น `NULL` ถ้าเครื่องไม่เสียเลยในหน้าต่างนั้น ไม่ใช่ค่าอนันต์หรือศูนย์

`mttr_hours` คำนวณจากเวลาที่ alarm ค้าง ซึ่ง **รวมเวลารออะไหล่และรอทีมด้วย**
ไม่ใช่เวลาซ่อมสุทธิ

## 8. `customer_meter_insight` — ความผิดปกติฝั่งผู้ใช้น้ำ

ใช้ข้อมูล AMI รายชั่วโมงย้อนหลัง 7 วัน

| `issue_code` | ความหมาย |
|---|---|
| `CUSTOMER_SIDE_LEAK` | มีน้ำไหลตลอดรวมถึงกลางคืน แปลว่ารั่วในบ้าน |
| `NO_CONSUMPTION` | ไม่มีการใช้น้ำเลย บ้านว่างหรือมาตรเสีย |
| `REVERSE_FLOW` | น้ำไหลกลับ ติดตั้งผิดหรือมีปั๊มดูดจากท่อเมน |
| `METER_BATTERY_LOW` | แบตเตอรี่มาตรใกล้หมด จะขาดข้อมูลเร็ว ๆ นี้ |
| `OK` | ปกติ |

`min_night_flow_lph` คือตัวตัดสินหลัก บ้านที่ยังมีน้ำไหลตอนตีสองถึงตีสี่
ไม่ใช่คนใช้น้ำ **ข้อควรระวังสำหรับบริบทไทย**: บ้านที่มีถังเก็บน้ำและปั๊มทำงานกลางคืน
จะถูกนับเป็นรั่วทั้งที่เป็นการเติมถัง

## 9. `leakage_candidates` — DMA ที่ควรส่งทีมสำรวจก่อน

ตารางนี้ **ตอบว่าทำอะไรก่อน** ไม่ใช่แค่รายงานสถานะ

| คอลัมน์ | ความหมาย |
|---|---|
| `priority_score` / `priority_band` | ลำดับความสำคัญที่คำนวณจาก ILI, NRW, ปริมาณรั่ว, แนวโน้ม MNF |
| `mnf_slope_m3h_day` | ความชันของ MNF บวกมากคือรั่วกำลังโตขึ้น |
| `burst_suspected` | สัญญาณท่อแตกเฉียบพลัน ไม่ใช่รั่วซึมสะสม |
| `recoverable_m3_day` / `recoverable_thb_year` | ประเมินผลตอบแทนถ้าเข้าซ่อม |
| `recommended_action` | ข้อความที่ทีมสำรวจอ่านแล้วทำได้เลย |

`recoverable_*` เป็นการประเมิน **ไม่ใช่การรับประกัน** อัตราการกู้คืนที่ทำได้จริง
ต้องแทนด้วยสถิติของทีมสำรวจเองเมื่อมีข้อมูลพอ

## 10. `maintenance_priority` — เครื่องสูบที่ควรเข้าซ่อมก่อน

| คอลัมน์ | ความหมาย |
|---|---|
| `health_slope_per_day` | คะแนนสุขภาพเปลี่ยนวันละเท่าไร |
| `days_to_threshold` | อีกกี่วันคะแนนจะถึงจุดที่ต้องลงมือ |
| `vib_slope` / `temp_slope` / `specific_energy_slope` | สัญญาณเตือนล่วงหน้าแยกตามอาการ |
| `connections_at_risk` | จำนวนผู้ใช้น้ำที่เครื่องนี้รับผิดชอบ |
| `risk_score` / `risk_band` / `recommended_action` | ลำดับและสิ่งที่ควรทำ |

**`days_to_threshold` มองโลกในแง่ดีเสมอ** เพราะคิดบนสมมติฐานว่าการเสื่อมเป็นเส้นตรง
ของจริงเร่งตัวช่วงท้าย ใช้เป็นลำดับความสำคัญได้ แต่ใช้เป็นกำหนดการซ่อมไม่ได้

**เครื่องที่ offline ได้คะแนนความเสี่ยงขั้นต่ำ 45** เพราะเครื่องที่ไม่ส่งข้อมูล
คือเครื่องที่เรามองไม่เห็น ไม่ใช่เครื่องที่ปลอดภัย

## 11. `dq_daily` — สุขภาพของ pipeline เอง

grain คือ 1 วันทั้งระบบ ไม่แยกตาม DMA หรือเครื่อง

| คอลัมน์ | ใช้ตอบ |
|---|---|
| `rows_landed` / `rows_staged` / `rows_warehoused` | ข้อมูลหายระหว่างชั้นไหน |
| `rows_rejected` / `invalid_rows` / `out_of_range_rows` | ค่าที่ส่งต่อไปชั้นถัดไปไม่ได้ |
| `duplicate_rows` / `late_rows` | ส่งซ้ำและมาช้า |
| `avg_dq_score` | คะแนนคุณภาพเฉลี่ย |
| `avg_lag_seconds` / `max_lag_seconds` | ข้อมูลช้ากว่าเวลาจริงเท่าไร |
| `completeness_pct` | ได้ข้อมูลครบกี่เปอร์เซ็นต์ของที่ควรได้ |

**อ่านตารางนี้ก่อนเชื่อตารางอื่น** ถ้า `completeness_pct` ของวันนั้นต่ำ
ตัวเลขทุกตัวในวันนั้นอ่อนแรงลงตามกัน

**ตารางนี้สร้างใหม่ทุก 900 วินาที ไม่ใช่ทุก 180 วินาทีเหมือน check รายตัว**
(`SCHED_DQ_DAILY_SECONDS`) เพราะคำสั่งสร้างต้องสแกนข้อมูลทั้งวัน
`built_at` บอกว่าแถวนี้คำนวณเมื่อไร และเป็นตัวที่ job ใช้ตัดสินว่าต้องสร้างใหม่หรือยัง

**แถวของวันก่อนหน้าไม่ถูกคำนวณซ้ำ** ข้อมูลที่มาช้าข้ามวันจะไม่ถูกนับเข้าแถวเก่า

---

## view ทั้ง 16 ตัว

| view | ตอบอะไร | dashboard |
|---|---|---|
| `v_pump_live` | สถานะเครื่องสูบทุกตัวตอนนี้ | 04 |
| `v_dma_live` | สถานะ DMA ทุก DMA ตอนนี้ | 01 |
| `v_area_live_kpi` | สรุประดับเขตตอนนี้ | 01 |
| `v_alarm_active` | alarm ที่ยังไม่จบ | 01 |
| `v_anomaly_recent` | ค่าผิดปกติที่เพิ่งตรวจพบ | 01 |
| `v_pump_trend_1m` / `v_pump_trend_1h` | แนวโน้มเครื่องสูบจาก continuous aggregate | 04 |
| `v_dma_trend_1m` / `v_dma_trend_1h` | แนวโน้ม DMA | 01, 02 |
| `v_quality_trend_1h` | แนวโน้มคุณภาพน้ำ | 03 |
| `v_pipeline_health` | สุขภาพ pipeline ตอนนี้ | 05 |
| `v_etl_job_status` | job แต่ละตัวรันครั้งล่าสุดเมื่อไร ผลเป็นอะไร | 05 |
| `v_dma_admin` / `v_service_area_admin` | ข้อมูลหลักสำหรับหน้าฟอร์ม Node-RED | — |
| `v_manual_master_log` / `v_manual_master_override` | ประวัติและค่าที่ผู้กรอกทับไว้ | — |

`v_*_trend_*` อ่านจาก continuous aggregate ไม่ใช่จาก fact ดิบ
จึงเร็วพอสำหรับกราฟที่รีเฟรชทุก 5 วินาที ดู [04-timescale-retention.md](04-timescale-retention.md)

---

## สร้าง mart ใหม่ทั้งหมด

```bash
make rebuild-marts
```

ปลอดภัยทุกเมื่อ เพราะทุก job เขียนแบบ `ON CONFLICT ... DO UPDATE`
และ `mart` เป็นผลคำนวณจาก `dw` ทั้งหมด ไม่มีข้อมูลที่หาจากที่อื่นไม่ได้

**ต้องรันเมื่อ** แก้สูตรใน `jobs/mart/core_marts/` หรือ `jobs/mart/insights/`,
แก้เกณฑ์ที่เปลี่ยนความหมายของ band, หรือ backfill ข้อมูลย้อนหลังเข้า `dw`

**ช่วงย้อนหลังที่ job ปกติคำนวณคือ 7 วัน** (`MART_LOOKBACK_DAYS`)
ถ้าแก้สูตรแล้วต้องการให้ตัวเลขเก่ากว่านั้นเปลี่ยนตาม ต้องเพิ่มค่านี้ชั่วคราว
