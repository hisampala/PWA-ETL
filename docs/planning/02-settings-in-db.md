# 02 · ย้ายค่าตั้งต้นมาเก็บใน database

**ขนาด** M · **ขึ้นกับ** ไม่มี (แต่ควรทำงาน 01 ก่อนเพื่อให้วัดผลได้) · **สถานะ** ⬜ ยังไม่เริ่ม

## ปัญหา

เกณฑ์เชิงธุรกิจทั้งหมดอ่านจาก environment variable ตอน container start แล้วแช่อยู่ใน
frozen dataclass ที่ `etl/etl/core/config.py` ผลคือ

- แก้เกณฑ์ต้อง restart container ซึ่งทำให้ ETL หยุดและเกิดของค้าง
- ไม่มีบันทึกว่าใครแก้อะไรเมื่อไร ต่างจากข้อมูลหลักที่มี audit trail แล้ว
- แก้ผ่าน Node-RED ไม่ได้เลย
- บางค่าไม่ได้อยู่ใน env ด้วยซ้ำ ฝังอยู่ในโค้ด (`LEAK_RECOVERY_RATE`)

## เป้าหมาย

เกณฑ์อยู่ในตาราง อ่านใหม่ทุกครั้งที่ job รัน แก้แล้วมีผลในรอบถัดไปโดยไม่ต้อง restart
และมีบันทึกว่าใครแก้

**ไม่ใช่เป้าหมาย**: ย้ายค่าที่เป็นเรื่องโครงสร้างระบบ (host, port, pool size, รอบการรัน)
ค่าพวกนั้นเป็น deployment config ควรอยู่ที่ environment ต่อไป
เส้นแบ่งคือ "ถ้าแก้ค่านี้แล้วความหมายของตัวเลขปลายทางเปลี่ยน" → ไป DB
"ถ้าแก้แล้วแค่ระบบทำงานเร็วหรือช้า" → อยู่ env

## ค่าที่ต้องย้าย

| key | ตอนนี้อยู่ที่ | ชนิด | ค่าเริ่มต้น | มีผลต่อ |
|---|---|---|---|---|
| `energy_benchmark_kwh_m3` | env `ENERGY_BENCHMARK_KWH_M3` | float | 0.32 | kWh ที่ใช้เกินเกณฑ์, ค่าไฟที่เสียเปล่า, anomaly `ENERGY_EXCESS` |
| `nrw_good_pct` | env | float | 15 | ป้ายระดับใน `mart.nrw_daily` |
| `nrw_acceptable_pct` | env | float | 25 | เหมือนกัน |
| `nrw_poor_pct` | env | float | 35 | เหมือนกัน |
| `ili_good` | env | float | 2 | คะแนนความเร่งด่วนงานสำรวจท่อรั่ว |
| `ili_acceptable` | env | float | 4 | เหมือนกัน + ข้อความข้อเสนอแนะ |
| `ili_poor` | env | float | 8 | เหมือนกัน |
| `mnf_window_start_hour` | env | int | 1 | ช่วงเวลาที่ใช้หา Minimum Night Flow |
| `mnf_window_end_hour` | env | int | 4 | เหมือนกัน |
| `night_day_factor` | env | float | 21 | แปลงน้ำรั่วกลางคืนเป็นน้ำรั่วทั้งวัน |
| `health_action_threshold` | env | float | 55 | จำนวนวันถึงเกณฑ์, คะแนนความเสี่ยงเครื่องสูบ |
| `dq_warn_ratio` | env | float | 0.02 | ระดับผลตรวจคุณภาพข้อมูล |
| `dq_critical_ratio` | env | float | 0.10 | เหมือนกัน |
| `mart_lookback_days` | env | int | 7 | ช่วงย้อนหลังที่สร้าง mart ใหม่ |
| `default_min_pressure_bar` | env | float | 1.0 | แรงดันขั้นต่ำของ DMA ที่ไม่ได้ระบุไว้ |
| `leak_recovery_rate` | **ฝังในโค้ด** `jobs/mart/insights/` | float | 0.70 | ปริมาณและมูลค่าน้ำที่ประเมินว่ากู้คืนได้ |
| `unauthorized_use_pct` | **ฝังในโค้ด** `jobs/mart/core_marts/` | float | 0.5 | การแยกน้ำสูญเสียทางธุรกิจ (apparent loss) ออกจากน้ำสูญเสียทางกายภาพ |

## สิ่งที่ต้องทำ

### 2.1 สร้างตาราง `ops.setting` — migration ใหม่ `014_settings.sql`

```sql
CREATE TABLE IF NOT EXISTS ops.setting (
    key          TEXT        PRIMARY KEY,
    value        TEXT        NOT NULL,
    value_type   TEXT        NOT NULL,   -- float | int | bool | text
    unit         TEXT,
    min_value    DOUBLE PRECISION,
    max_value    DOUBLE PRECISION,
    description  TEXT        NOT NULL,
    affects      TEXT,                   -- บอกว่าแก้แล้วกระทบอะไร ให้ผู้กรอกเห็นก่อนแก้
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by   TEXT,
    CONSTRAINT setting_type_chk CHECK (value_type IN ('float','int','bool','text'))
);

-- ประวัติการแก้ ต้องมีเพราะเกณฑ์เป็นตัวตั้งของตัวเลขที่เอาไปรายงาน
-- ถ้าตัวเลขเดือนนี้ต่างจากเดือนก่อน ต้องตอบได้ว่าเพราะน้ำเปลี่ยนหรือเพราะเกณฑ์เปลี่ยน
CREATE TABLE IF NOT EXISTS ops.setting_history (
    history_id   BIGSERIAL   PRIMARY KEY,
    key          TEXT        NOT NULL,
    old_value    TEXT,
    new_value    TEXT        NOT NULL,
    changed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_by   TEXT,
    reason       TEXT
);
```

พร้อม `INSERT ... ON CONFLICT (key) DO NOTHING` ใส่ค่าเริ่มต้นทั้ง 17 ตัว
พร้อมคำอธิบายและช่วงที่ยอมรับ **`DO NOTHING` ไม่ใช่ `DO UPDATE`** เพราะ migration
รันทุกครั้งที่ start ถ้าใช้ `DO UPDATE` ค่าที่คนแก้ไว้จะถูกเขียนทับกลับเป็นค่าเริ่มต้นทุกครั้ง

เพิ่ม view ให้ฟอร์มอ่าน

```sql
CREATE OR REPLACE VIEW mart.v_setting_admin AS
SELECT key, value, value_type, unit, min_value, max_value,
       description, affects, updated_at, COALESCE(updated_by, '-') AS updated_by
  FROM ops.setting ORDER BY key;
```

### 2.2 เปลี่ยนตัวอ่าน config — `etl/etl/core/config.py`

`Settings` เป็น `@dataclass(frozen=True)` ที่สร้างครั้งเดียวตอน import
ต้องแยกเป็นสองส่วน

- **`Settings`** คงไว้สำหรับ deployment config (DB, pool, log level, รอบการรัน, timezone)
  อ่านจาก env ตอน start เหมือนเดิม
- **`BusinessRules`** ใหม่ อ่านจาก `ops.setting` พร้อม fallback ไปที่ env แล้วค่อยไปที่ค่า default
  ในโค้ด (สามชั้น) เพื่อให้ระบบยังขึ้นได้ถ้าตารางยังไม่มี

```python
# etl/etl/rules.py (ไฟล์ใหม่)
@dataclass(frozen=True)
class BusinessRules:
    energy_benchmark_kwh_m3: float
    nrw_good_pct: float
    ...

def load_rules() -> BusinessRules:
    """อ่านเกณฑ์จาก ops.setting ถ้าไม่มีให้ถอยไป env แล้วถอยไปค่า default

    อ่านใหม่ทุกครั้งที่ job เริ่ม ไม่ cache ข้ามรอบ
    ตารางมี 17 แถว การอ่านใหม่จึงถูกกว่าการจัดการ cache invalidation
    """
```

**สำคัญ**: อ่านครั้งเดียวที่ต้นของแต่ละ job แล้วส่งค่าลงไปใช้ ไม่ใช่อ่านทีละที่
ไม่อย่างนั้น job หนึ่งรอบอาจใช้เกณฑ์สองชุดถ้ามีคนแก้กลางทาง

### 2.3 แก้ job ที่ใช้ค่าเหล่านี้

| ไฟล์ | จุดที่ต้องแก้ |
|---|---|
| `etl/etl/jobs/dw/facts/pump.py` | `load_fact_pump_telemetry` ส่ง `energy_benchmark` เข้า SQL |
| `etl/etl/jobs/mart/core_marts/build.py` | `build_core_marts` ส่ง `nrw_good/acceptable/poor`, `mnf_start/end`, `night_day_factor`, `unauthorized_pct`, `benchmark`, `lo_date` |
| `etl/etl/jobs/mart/insights/leakage.py` | `build_leakage_candidates` ใช้ `ili_*`, `LEAK_RECOVERY_RATE`; `build_maintenance_priority` ใช้ `health_action_threshold` |
| `etl/etl/jobs/quality/run.py` | `run_quality_checks` ใช้ `dq_warn_ratio`, `dq_critical_ratio` |

ย้าย `LEAK_RECOVERY_RATE` ออกจาก module-level constant ไปเป็นค่าที่รับเข้ามา
และเปลี่ยน `"unauthorized_pct": 0.5` ที่ hardcode ใน `build_core_marts` เป็นค่าจาก rules

### 2.4 บันทึกเกณฑ์ที่ใช้ลงใน run log

เพิ่มใน `ops.etl_run.metrics` ของ job ที่สร้าง mart ว่ารอบนั้นใช้เกณฑ์ชุดไหน
เช่น `{"rules_version": 12}` โดย `rules_version` คือ `max(history_id)` ของ `ops.setting_history`

ทำให้ตอบได้ว่าแถว mart แถวนี้คำนวณด้วยเกณฑ์ชุดใด ซึ่งจำเป็นเมื่อมีคนถามว่า
ทำไมตัวเลขเดือนนี้ต่างจากเดือนก่อน

## เกณฑ์ว่างานเสร็จ

- [ ] `make migrate` สร้าง `ops.setting` และใส่ค่าเริ่มต้น 17 แถว
- [ ] รัน migrate ซ้ำแล้วค่าที่แก้ไว้ไม่ถูกเขียนทับ
- [ ] `UPDATE ops.setting SET value='0.40' WHERE key='energy_benchmark_kwh_m3'` แล้วรัน
      `make etl-job j=build_core_marts` ได้ค่า `excess_kwh` เปลี่ยนตาม โดยไม่ต้อง restart
- [ ] ลบแถวใน `ops.setting` ทิ้งหนึ่งแถวแล้ว job ยังรันได้ด้วยค่าจาก env
- [ ] ลบตาราง `ops.setting` ทั้งตารางแล้ว job ยังรันได้ด้วยค่า default ในโค้ด
- [ ] `ops.setting_history` มีแถวทุกครั้งที่ค่าเปลี่ยน
- [ ] ค่าที่เป็น deployment config ยังอยู่ที่ env ไม่ถูกย้ายมาผิดที่

## ความเสี่ยง

| ความเสี่ยง | ผล | วิธีลด |
|---|---|---|
| `ON CONFLICT DO UPDATE` ใน migration | ค่าที่คนแก้ถูกเขียนทับทุกครั้งที่ start | ใช้ `DO NOTHING` และมี test ว่ารัน migrate ซ้ำแล้วค่าไม่เปลี่ยน |
| อ่าน rules หลายครั้งในหนึ่ง job | รอบเดียวใช้เกณฑ์สองชุดถ้ามีคนแก้กลางทาง | อ่านครั้งเดียวที่ต้น job แล้วส่งต่อ |
| ใส่ค่าเกินช่วงที่สมเหตุสมผล เช่น `night_day_factor = 500` | ตัวเลขน้ำรั่วเพี้ยนไปทั้งระบบโดยไม่มีใครรู้ | ใส่ `min_value` / `max_value` ในตาราง และให้ `load_rules()` ปฏิเสธค่าที่หลุดช่วง พร้อม log เตือนและถอยไปใช้ค่า default |
| อ่าน DB ทุก job ทุกรอบ เพิ่มภาระ | ช้าลง | ตารางมี 17 แถว อ่านครั้งละไม่ถึงมิลลิวินาที ไม่ใช่ปัญหา แต่ห้ามอ่านในลูปต่อแถว |

## สิ่งที่ต้องไม่ย้ายมา DB

ดู [`adr/0005-what-must-not-be-configurable.md`](adr/0005-what-must-not-be-configurable.md)

สรุปสั้น: สัมประสิทธิ์สูตร UARL ตาม IWA (18 / 0.8 / 25), เลขยกกำลัง FAVAD,
กฎ affinity law, ค่าคงที่เวลาของโมเดลความร้อน, น้ำหนักในสูตร health index
และสูตรคะแนนความเสี่ยง ของพวกนี้เป็น model ไม่ใช่ setting
