# 04 · หัวข้อควบคุม simulator

**ขนาด** M · **ขึ้นกับ** ไม่มี (ทำขนานกับงานอื่นได้) · **สถานะ** ⬜ ยังไม่เริ่ม

## ปัญหา

พารามิเตอร์ของ simulator อ่านจาก environment ตอน process start
แล้วแช่อยู่ในออบเจกต์ `CFG` ที่ `simulator/index.js` ส่วนค่าราย DMA อยู่ในบล็อก `sim`
ที่ `simulator/lib/assets.js` ซึ่ง generator สร้างขึ้นตอน import

ผลคือ

- เปลี่ยนความแรงของข้อมูลสกปรกหรือตัวเร่งการสึกหรอ ต้อง restart ทั้ง container
- ทดสอบเส้นทาง alarm ต้องรอให้สุ่มเกิดเอง ซึ่งอาจรอหลายนาทีและไม่ตรง DMA ที่ต้องการ
- สาธิตให้คนดูไม่ได้ว่า "ถ้าท่อเมน DMA นี้แตกจะเกิดอะไร" ต้องรอโชค

## เป้าหมาย

สั่งปรับพารามิเตอร์และสั่งสถานการณ์ได้สดผ่าน MQTT โดยไม่ restart และไม่ต้องพึ่งฐานข้อมูล

simulator เป็น MQTT client อยู่แล้ว การเพิ่ม subscriber หนึ่งตัวจึงเป็นทางที่สั้นที่สุด
และตรงกับการสั่ง setpoint ของระบบ SCADA จริง

## ทำไมใช้ MQTT ไม่ใช่ฐานข้อมูล

| ทางเลือก | ข้อดี | ข้อเสีย |
|---|---|---|
| **MQTT control topic** | simulator ต่อ MQTT อยู่แล้ว, ไม่เพิ่ม dependency, สั่งแล้วมีผลทันที, ตรงกับการสั่ง setpoint จริง | ไม่มีสถานะถาวร — restart แล้วกลับไปใช้ค่า env |
| เขียน DB แล้ว simulator poll | ค่าคงอยู่ข้าม restart | ทำให้ simulator ต้องรู้จัก Postgres ซึ่งตอนนี้ไม่รู้จักเลย ขัดกับหลักที่ simulator เป็นตัวแทน "อุปกรณ์หน้างาน" ที่ไม่ควรเข้าถึง warehouse |

เลือก MQTT ส่วนความไม่ถาวรแก้ด้วย retain flag: ส่งคำสั่งปรับค่าแบบ retain
simulator ที่ start ใหม่จะได้ค่าล่าสุดทันทีที่ subscribe

## รูปแบบหัวข้อ

```
sim/control/global          ปรับค่าทั้งระบบ        (retain)
sim/control/dma/<DMA_CODE>  ปรับค่าราย DMA          (retain)
sim/command                 สั่งสถานการณ์ทันที      (ไม่ retain)
sim/state                   simulator รายงานค่าที่ใช้อยู่ (retain, simulator เป็นคนส่ง)
```

แยก `control` กับ `command` เพราะความหมายต่างกัน
`control` คือค่าที่คงอยู่ จึง retain ได้
`command` คือเหตุการณ์ครั้งเดียว ถ้า retain ไว้ simulator ที่ start ใหม่จะทำซ้ำโดยไม่มีใครสั่ง

`sim/state` ให้ Node-RED แสดงว่าตอนนี้ simulator ใช้ค่าอะไรจริง
ไม่ใช่แสดงค่าที่ฟอร์มส่งไปล่าสุด สองอย่างนี้ต่างกันเมื่อคำสั่งถูกปฏิเสธ

## ค่าที่ปรับได้

### `sim/control/global`

| key | ชนิด | ช่วงที่ยอมรับ | ค่าเริ่มต้น | ผล |
|---|---|---|---|---|
| `interval_ms` | int | 500–60000 | 2000 | ความถี่ tick ของ telemetry |
| `chaos` | float | 0–5 | 1 | ความแรงข้อมูลสกปรก (0 = สะอาด) |
| `wear_accel` | float | 1–20000 | 1500 | ตัวเร่งการสึกหรอเครื่องสูบ |
| `leak_accel` | float | 1–20000 | 1500 | ตัวเร่งการโตของน้ำรั่ว |
| `dropout_rate` | float | 0–0.05 | 0.0006 | โอกาส gateway หลุดต่อ tick |
| `sensor_fault_rate` | float | 0–0.05 | 0.0004 | โอกาสเซ็นเซอร์ค้างต่อ tick |

### `sim/control/dma/<DMA_CODE>`

| key | ชนิด | ผล |
|---|---|---|
| `base_leak_m3h` | float | น้ำรั่วพื้นฐานของ DMA → NRW, ILI, MNF |
| `target_pressure_bar` | float | แรงดันเป้าหมายที่ตัวควบคุมรักษา |
| `burst_rate_per_tick` | float | โอกาสท่อเมนแตก |
| `meter_under_reg_pct` | float | ความคลาดเคลื่อนมาตร → น้ำสูญเสียทางธุรกิจ (apparent loss) |
| `unauthorized_pct` | float | การใช้น้ำที่ไม่ได้รับอนุญาต → น้ำสูญเสียทางธุรกิจ (apparent loss) |
| `litres_per_conn_day` | float | การใช้น้ำต่อราย → ความต้องการทั้ง DMA |

### `sim/command`

| command | พารามิเตอร์ | ผล |
|---|---|---|
| `force_burst` | `dma_code`, `extra_m3h` (ไม่บังคับ), `duration_s` (ไม่บังคับ) | ทำให้ท่อเมนแตกเดี๋ยวนี้ → `BURST_MAIN`, น้ำเข้า DMA พุ่ง, แรงดันตก, ความขุ่นพุ่งตามมา, เปิด work order `LEAK_REPAIR` |
| `force_pump_fault` | `device_code`, `alarm_code` (ไม่บังคับ) | ทำให้เครื่องสูบทริป → alarm วิกฤต, เปิด work order `CORRECTIVE` |
| `force_dosing_failure` | `dma_code`, `duration_s` (ไม่บังคับ) | ระบบจ่ายคลอรีนขัดข้อง → `LOW_CHLORINE` ที่ปลาย DMA ก่อนที่สถานี |
| `force_reservoir_drawdown` | `dma_code`, `duration_s` | ลดน้ำต้นทาง → ถังลด → แรงดันด้านดูดตก → คาวิเทชัน → ซีลไหม้ (ทดสอบห่วงโซ่สาเหตุทั้งเส้น) |
| `reset_overrides` | `scope`: `global` หรือ `dma_code` | กลับไปใช้ค่าจาก env และจาก generator |

`force_reservoir_drawdown` มีค่าที่สุดสำหรับการสาธิต เพราะเป็นคำสั่งเดียวที่ทำให้
ห่วงโซ่สาเหตุทั้งเส้นทำงานให้ดู: น้ำต้นทางลด → ถังลด → แรงดันด้านดูดตก →
เครื่องสูบคาวิเทชัน → ซีลเสีย → work order ซึ่งอธิบายด้วยปากยากแต่ดูแล้วเข้าใจทันที

## สิ่งที่ต้องทำ

### 4.1 simulator — รับคำสั่ง

สร้าง `simulator/lib/control.js`

```js
/**
 * ตัวรับคำสั่งควบคุมจาก MQTT
 *
 * ค่าที่สั่งเข้ามาเก็บเป็น "override" แยกจากค่าตั้งต้น ไม่เขียนทับค่าเดิม
 * ทำให้ reset_overrides กลับไปใช้ค่า env และค่าจาก generator ได้
 * และทำให้ sim/state รายงานได้ว่าค่าไหนเป็นค่าตั้งต้นและค่าไหนถูกสั่งทับ
 */
class ControlPlane {
  constructor(opts) { ... }
  applyGlobal(payload) { ... }   // ตรวจช่วงก่อนรับ ปฏิเสธค่าที่หลุดช่วง
  applyDma(dmaCode, payload) { ... }
  runCommand(payload, ctx) { ... }
  effectiveGlobal(key) { ... }   // override ถ้ามี ไม่มีก็ค่าตั้งต้น
  snapshot() { ... }             // สำหรับส่งขึ้น sim/state
}
```

แก้ `simulator/index.js`

- subscribe `sim/control/global`, `sim/control/dma/+`, `sim/command`
- เปลี่ยนจุดที่อ่าน `CFG.chaos` / `CFG.wearAccel` / `CFG.intervalMs` ให้อ่านผ่าน `effectiveGlobal()`
- `interval_ms` ต้อง `clearInterval` + `setInterval` ใหม่ ไม่ใช่แค่เปลี่ยนตัวแปร
- publish `sim/state` แบบ retain ทุกครั้งที่ override เปลี่ยน และทุก 60 วินาที

แก้ `simulator/lib/dma.js`

- รับ override ราย DMA เข้ามาใน `beginTick` หรือเก็บ reference ไปที่ `ControlPlane`
- เพิ่ม `forceBurst(nowMs, extraM3h, durationMs)` ที่ใช้โค้ดเดิมของ `#advanceBurst` ซ้ำ
  ไม่ใช่เขียน path ใหม่ ไม่อย่างนั้นสถานการณ์ที่สั่งจะต่างจากสถานการณ์ที่เกิดเอง
- เพิ่ม `forceDrawdown(nowMs, durationMs)` ตั้ง `transmissionDerateUntil`

แก้ `simulator/lib/pump.js`

- เพิ่ม `forceFault(nowMs, alarmCode)` ที่เรียกผ่านเส้นทางเดิมของ `#evaluateAlarm`

แก้ `simulator/lib/quality.js`

- เพิ่ม `forceDosingFailure(dmaCode, nowMs, durationMs)` ตั้ง `dosing.faultUntil`

### 4.2 Node-RED — แท็บที่ 5

แท็บ `5 · Simulator Control` หน้า `/simulator`

| กลุ่ม | เนื้อหา |
|---|---|
| ค่าที่ simulator ใช้อยู่ | ตารางจาก `sim/state` แสดงค่าตั้งต้นคู่กับค่าที่ถูกสั่งทับ |
| ปรับค่าทั้งระบบ | ฟอร์ม 6 ช่องตามตารางด้านบน |
| ปรับค่าราย DMA | ฟอร์ม: `dma_code` + 6 ช่อง |
| สั่งสถานการณ์ | ปุ่มแยกกันต่อคำสั่ง + ช่องกรอกพารามิเตอร์ |
| ล้าง override | ปุ่มคืนค่าตั้งต้น ทั้งระบบหรือราย DMA |

### 4.3 แยกหน้าจอนี้ออกจากหน้าจอของจริงให้ชัด

หน้า `/simulator` ต้องมีแถบคำเตือนบนสุด

```
หน้านี้ควบคุมตัวจำลองข้อมูล ไม่ใช่ระบบประปาจริง
การปรับค่าที่นี่เปลี่ยนข้อมูลที่ถูกสร้างขึ้น ไม่ได้เปลี่ยนการวิเคราะห์
และไม่ได้ทำให้น้ำสูญเสียของจริงลดลง
```

สีของหน้าต้องต่างจากหน้าอื่นอย่างเห็นได้ชัด

นี่ไม่ใช่เรื่องความสวยงาม ถ้าคนสับสนระหว่าง "ปรับ simulator จนกราฟสวย" กับ
"ปรับปรุงระบบ" ตัวเลขทั้งหมดในระบบจะหมดความหมาย

## เกณฑ์ว่างานเสร็จ

- [ ] ส่ง `{"chaos": 0}` ไปที่ `sim/control/global` → `ops.dead_letter` หยุดโต
      และ `dq_flags` ใน `stg.pump_telemetry` ว่างในข้อมูลใหม่
- [ ] ส่ง `{"chaos": 3}` → จำนวน dead letter เพิ่มขึ้นชัดเจน
- [ ] ส่ง `{"interval_ms": 5000}` → อัตราใน `make status` ลดลงประมาณ 2.5 เท่า
- [ ] ส่ง `force_burst` ที่ DMA หนึ่ง DMA → ภายใน 1 นาทีเห็น
      `BURST_MAIN` ใน `mart.v_alarm_active`, `FLOW_SURGE_3SIGMA` ใน `mart.v_anomaly_recent`,
      ความขุ่นที่ปลาย DMA พุ่ง, work order `LEAK_REPAIR` เปิดขึ้น
- [ ] ส่ง `force_pump_fault` → เครื่องนั้นเข้าสถานะ `FAULT` แล้วไป `MAINTENANCE`
      และมี work order `CORRECTIVE`
- [ ] ส่ง `force_reservoir_drawdown` → เห็นห่วงโซ่ครบ: ถังลด → `RESERVOIR_LOW` →
      แรงดันด้านดูดตก → `LOW_SUCTION` หรือ `CAVITATION`
- [ ] restart simulator → ค่าที่สั่งแบบ retain กลับมาเอง แต่คำสั่งสถานการณ์ไม่ทำซ้ำ
- [ ] ส่ง `reset_overrides` → ค่ากลับไปตรงกับ env และ `sim/state` สะท้อนตาม
- [ ] ส่งค่าที่หลุดช่วง เช่น `{"chaos": 99}` → simulator ปฏิเสธ, log เตือน,
      `sim/state` ยังแสดงค่าเดิม

## ความเสี่ยง

| ความเสี่ยง | ผล | วิธีลด |
|---|---|---|
| retain คำสั่งสถานการณ์ | simulator ที่ start ใหม่ทำท่อแตกซ้ำโดยไม่มีใครสั่ง | `sim/command` ต้องไม่ retain เด็ดขาด แยก topic กับ `sim/control` ชัดเจน |
| คำสั่งที่ทำให้ค่าหลุดความเป็นจริง เช่น `base_leak_m3h` เกินกำลังสูบ | ระบบเข้าสถานะที่เป็นไปไม่ได้ ตัวเลขไม่มีความหมาย | ตรวจช่วงฝั่ง simulator ไม่ใช่ฝั่ง Node-RED อย่างเดียว และ clamp ที่สัดส่วนของ `design_flow_m3h` |
| คนปรับ simulator แล้วเข้าใจว่าแก้ระบบจริงแล้ว | ตัวเลขทั้งระบบหมดความหมาย | แถบคำเตือน + สีหน้าจอต่าง + `sim/state` แสดงชัดว่าค่าไหนถูกสั่งทับ |
| เปลี่ยน `interval_ms` ต่ำมาก | โหลดพุ่งจนระบบล้ม | จำกัดขั้นต่ำที่ 500 ms และคำนวณ msg/s ที่คาดแสดงบนฟอร์มก่อนกดส่ง |
| สั่ง `force_burst` ซ้ำ ๆ จน DMA ค้างในสถานะท่อแตก | สถิติของ DMA นั้นใช้ไม่ได้ | มีเพดานว่า DMA หนึ่งมีท่อแตกได้ครั้งเดียวในเวลาเดียวกัน (โค้ดเดิมเป็นแบบนี้แล้ว ให้ใช้ซ้ำ) |
