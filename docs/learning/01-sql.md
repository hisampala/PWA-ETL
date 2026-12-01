# 01 — SQL

**สัปดาห์ที่ 1**

SQL คือทักษะที่สำคัญที่สุดของ data engineer ไม่ใช่ Python ไม่ใช่ Airflow
ถ้าบทนี้ไม่แน่น ทุกบทหลังจากนี้จะตันทั้งหมด เพราะงานจริงของสายนี้คือการแปลงข้อมูล
และการแปลงข้อมูลส่วนใหญ่เขียนด้วย SQL

อย่ารีบข้ามบทนี้ ถ้าเช็กลิสต์ท้ายบททำไม่ได้ครบ ให้อยู่ต่ออีกสัปดาห์

---

## เป้าหมายของบท

เมื่อจบบทนี้คุณต้องเขียน query ที่มี JOIN หลายตาราง มีการจัดกลุ่ม
และมี window function ได้เองโดยไม่ดูตัวอย่าง และอ่านผล `EXPLAIN` ออก

---

## 1. JOIN

### สิ่งที่ต้องเข้าใจ

`INNER JOIN` เอาเฉพาะแถวที่จับคู่กันได้ทั้งสองฝั่ง
`LEFT JOIN` เอาแถวฝั่งซ้ายทั้งหมด ฝั่งขวาไม่มีคู่ก็เป็น NULL
`RIGHT JOIN` กลับกัน
`FULL OUTER JOIN` เอาทั้งสองฝั่งหมด

คำถามที่ต้องตอบได้ คือ **ถ้าเปลี่ยนจาก `INNER` เป็น `LEFT` จำนวนแถวจะเปลี่ยนไหม และเพราะอะไร**

### ทำไมเรื่องนี้สำคัญกับงานจริง

ถ้าใช้ `INNER JOIN` ตอนนับ KPI คุณจะทำให้อุปกรณ์ที่ยังไม่ได้ลงทะเบียนใน dimension
หายออกจากรายงานไปเงียบ ๆ ตัวเลขจะดูสวยกว่าความจริง
นี่คือบั๊กประเภทที่ไม่มี error แต่ทำให้ตัดสินใจผิด

### ลงมือทำ

```bash
make psql
```

```sql
-- 1. ปั๊มทุกตัวใน dimension พร้อมจำนวนแถวที่วัดได้วันนี้
--    อุปกรณ์ที่ไม่มีข้อมูลต้องยังปรากฏในผลลัพธ์ และนับได้ 0
SELECT d.device_code,
       count(f.msg_id) AS readings
FROM dw.dim_device d
LEFT JOIN dw.fact_pump_telemetry f
       ON f.device_sk = d.device_sk
      AND f.event_ts >= now() - interval '1 day'
WHERE d.is_current
GROUP BY d.device_code
ORDER BY readings ASC
LIMIT 20;
```

โจทย์ต่อ

1. เปลี่ยน `LEFT JOIN` เป็น `INNER JOIN` แล้วเทียบจำนวนแถวที่ได้ อธิบายผลต่าง
2. ลบ `WHERE d.is_current` ออก แล้วดูว่าจำนวนแถวเปลี่ยนไหม ทำไม
   (คำใบ้ `dw.dim_device` เป็น SCD2 จะได้เรียนเต็ม ๆ ในบท 02)
3. ย้ายเงื่อนไข `f.event_ts >= ...` จาก `ON` ไปไว้ใน `WHERE` แล้วดูว่าผลเปลี่ยนไหม
   ข้อนี้สำคัญมาก เพราะเป็นจุดที่คนพลาดบ่อยที่สุดเรื่อง `LEFT JOIN`

---

## 2. GROUP BY และ HAVING

### สิ่งที่ต้องเข้าใจ

`WHERE` กรองแถวก่อนจัดกลุ่ม `HAVING` กรองกลุ่มหลังจัดกลุ่มแล้ว
ทุกคอลัมน์ใน `SELECT` ที่ไม่ได้อยู่ในฟังก์ชันรวมค่า ต้องอยู่ใน `GROUP BY`

ฟังก์ชันรวมค่าที่ต้องใช้ให้คล่อง `count`, `sum`, `avg`, `min`, `max`,
`count(DISTINCT ...)` และ `percentile_cont`

### ลงมือทำ

```sql
-- ค่าเฉลี่ยและค่ากลางของแรงดันด้านจ่ายรายชั่วโมง แยกตาม DMA
-- เอาเฉพาะชั่วโมงที่มีข้อมูลพอ (อย่างน้อย 30 แถว) จะได้ไม่เอาชั่วโมงที่ข้อมูลขาดมาสรุป
SELECT date_trunc('hour', event_ts) AS hour,
       dma_code,
       count(*)                                                   AS n,
       round(avg(discharge_bar)::numeric, 3)                      AS avg_bar,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY discharge_bar)::numeric, 3) AS median_bar
FROM stg.pump_telemetry
WHERE event_ts >= now() - interval '6 hours'
  AND is_valid
GROUP BY 1, 2
HAVING count(*) >= 30
ORDER BY hour DESC, dma_code
LIMIT 40;
```

โจทย์ต่อ

1. เอา `AND is_valid` ออก แล้วเทียบค่าเฉลี่ยที่ได้ อธิบายว่าทำไมต่างกัน
2. ย้าย `count(*) >= 30` จาก `HAVING` ไปใส่ `WHERE` แล้วดู error ที่ได้ อธิบายว่าทำไม error
3. เขียน query หา DMA ที่มีจำนวนอุปกรณ์ส่งข้อมูลไม่ซ้ำกันมากที่สุด
   (ใช้ `count(DISTINCT device_code)`)

### จุดที่คนมักพลาด

เขียน `WHERE avg(x) > 5` แล้วงงว่าทำไม error
และใช้ `SELECT *` จนไม่รู้ว่าตารางมีคอลัมน์อะไร ทำให้เขียน `GROUP BY` ผิดเสมอ

---

## 3. Window function

นี่คือหัวข้อที่แยกคนเขียน SQL พอใช้ ออกจากคนเขียน SQL เป็น

### สิ่งที่ต้องเข้าใจ

ฟังก์ชันรวมค่าธรรมดายุบหลายแถวให้เป็นแถวเดียว
window function คำนวณค่าจากหลายแถวแต่ **ไม่ยุบแถว** แถวเดิมยังอยู่ครบ

ตัวที่ต้องใช้ให้คล่อง

- `ROW_NUMBER() OVER (PARTITION BY ... ORDER BY ...)` ให้เลขลำดับในแต่ละกลุ่ม
  ใช้มากที่สุดสำหรับการ "เอาแถวล่าสุดของแต่ละอุปกรณ์"
- `LAG(x)` และ `LEAD(x)` ดึงค่าแถวก่อนหน้าหรือแถวถัดไป
  ใช้คำนวณผลต่าง เช่น ค่ามิเตอร์สะสมเป็นปริมาณที่ใช้จริง
- `SUM(x) OVER (ORDER BY ts)` ผลรวมแบบวิ่งสะสม
- `AVG(x) OVER (ORDER BY ts ROWS BETWEEN 5 PRECEDING AND CURRENT ROW)` ค่าเฉลี่ยเคลื่อนที่

### ลงมือทำ

```sql
-- เอาค่าวัดล่าสุดของปั๊มแต่ละตัว หนึ่งแถวต่อหนึ่งปั๊ม
WITH ranked AS (
    SELECT device_code,
           event_ts,
           discharge_bar,
           motor_temp_c,
           ROW_NUMBER() OVER (PARTITION BY device_code ORDER BY event_ts DESC) AS rn
    FROM stg.pump_telemetry
    WHERE event_ts >= now() - interval '1 hour'
)
SELECT device_code, event_ts, discharge_bar, motor_temp_c
FROM ranked
WHERE rn = 1
ORDER BY device_code
LIMIT 20;
```

```sql
-- ค่ามิเตอร์ผู้ใช้น้ำเป็นค่าสะสม ต้องใช้ LAG หาปริมาณที่ใช้ระหว่างสองครั้งที่อ่าน
SELECT meter_code,
       event_ts,
       index_m3,
       index_m3 - LAG(index_m3) OVER (PARTITION BY meter_code ORDER BY event_ts) AS used_m3
FROM stg.ami_reading
WHERE event_ts >= now() - interval '1 day'
ORDER BY meter_code, event_ts
LIMIT 40;
```

โจทย์ต่อ

1. จาก query ข้างบน หาแถวที่ `used_m3` ติดลบ แล้วอธิบายว่าเกิดจากอะไรได้บ้าง
   (คำใบ้ มิเตอร์เปลี่ยนตัว ค่ารีเซ็ต หรือข้อมูลมาสายแล้วเรียงผิด)
2. เขียน query หาค่าเฉลี่ยเคลื่อนที่ 10 แถวของ `vibration_mms` ของปั๊มหนึ่งตัว
3. เขียน query หา 3 อุปกรณ์ที่อุณหภูมิมอเตอร์สูงสุดในแต่ละ DMA
   (ใช้ `ROW_NUMBER()` หรือ `RANK()` แล้วกรอง `<= 3`)

### จุดที่คนมักพลาด

ใส่ window function ใน `WHERE` ตรง ๆ แล้ว error
ต้องห่อด้วย CTE หรือ subquery ก่อนเสมอ เพราะ `WHERE` ทำงานก่อน window function

---

## 4. CTE

### สิ่งที่ต้องเข้าใจ

`WITH ชื่อ AS (...)` คือการตั้งชื่อผลลัพธ์กลางทางเพื่อให้ query อ่านรู้เรื่อง
ซ้อนได้หลายชั้น และแต่ละชั้นอ้างชั้นก่อนหน้าได้

เป้าหมายคือทำให้คนอ่านเข้าใจลำดับความคิด ไม่ใช่เขียน subquery ซ้อนกันห้าชั้น

### ลงมือทำ

อ่าน SQL จริงใน repo นี้แล้วดูว่าเขาวางลำดับ CTE อย่างไร

```bash
cat etl/etl/jobs/mart/core_marts/nrw_daily.py
```

สิ่งที่ควรสังเกตคือแต่ละ CTE ทำงานเดียว และชื่อบอกได้ว่าทำอะไร

โจทย์ เขียน query คำนวณสามชั้นต่อกัน
ชั้นแรกรวมปริมาณน้ำเข้าแต่ละ DMA รายวัน
ชั้นสองรวมปริมาณที่มิเตอร์ผู้ใช้อ่านได้รายวัน
ชั้นสามคำนวณผลต่างเป็นเปอร์เซ็นต์

---

## 5. อ่าน EXPLAIN ให้ออก

### สิ่งที่ต้องเข้าใจ

`EXPLAIN` บอกแผนที่ฐานข้อมูลจะใช้ `EXPLAIN ANALYZE` รัน query จริงแล้วบอกเวลาที่ใช้

คำที่ต้องอ่านออก

- **Seq Scan** อ่านทั้งตาราง ถ้าตารางใหญ่แปลว่าช้า
- **Index Scan** ใช้ index ช่วย เร็วกว่ามาก
- **Bitmap Heap Scan** ใช้ index หาตำแหน่งก่อนแล้วไปอ่าน เหมาะกับผลลัพธ์ปานกลาง
- **Hash Join / Merge Join / Nested Loop** วิธี join ที่เลือกใช้
- **rows=** จำนวนแถวที่คาดไว้ ถ้าต่างจากความจริงมาก สถิติของตารางอาจเก่า

### ลงมือทำ

```sql
EXPLAIN ANALYZE
SELECT count(*)
FROM dw.fact_pump_telemetry
WHERE event_ts >= now() - interval '1 day';
```

```sql
-- เทียบกับการไม่ระบุช่วงเวลา
EXPLAIN ANALYZE
SELECT count(*) FROM dw.fact_pump_telemetry;
```

โจทย์ต่อ

1. อธิบายว่าทำไม query แรกเร็วกว่ามาก
   (คำใบ้ TimescaleDB แบ่งตารางเป็น chunk ตามเวลา ดู `make chunks`)
2. ลอง query ที่กรองด้วย `device_sk` โดยไม่ระบุช่วงเวลา แล้วดูแผนที่ได้
3. สรุปเป็นกฎให้ตัวเองหนึ่งข้อ ว่าเวลา query ตารางแบบ time series ต้องใส่อะไรเสมอ

---

## 6. สิ่งที่ยังไม่ต้องรู้ตอนนี้

- stored procedure และ trigger
- การปรับแต่ง index ขั้นลึก
- recursive CTE
- การ tune ค่า config ของ PostgreSQL

ไว้ค่อยเรียนเมื่อเจอปัญหาจริงที่ต้องใช้

---

## เช็กลิสต์ก่อนไปบทต่อไป

ทำได้ทุกข้อโดยไม่เปิดดูตัวอย่าง

- [ ] อธิบายความต่างของ `INNER JOIN` กับ `LEFT JOIN` ด้วยตัวอย่างจาก repo นี้ได้
- [ ] อธิบายได้ว่าทำไมเงื่อนไขเวลาใน `ON` กับใน `WHERE` ให้ผลไม่เหมือนกันเมื่อใช้ `LEFT JOIN`
- [ ] เขียน query ที่เอา "แถวล่าสุดของแต่ละอุปกรณ์" ได้ด้วย `ROW_NUMBER()`
- [ ] เขียน query ที่ใช้ `LAG()` คำนวณผลต่างของค่าสะสมได้
- [ ] อธิบายได้ว่าทำไม window function ใส่ใน `WHERE` ตรง ๆ ไม่ได้
- [ ] อ่านผล `EXPLAIN ANALYZE` แล้วชี้ได้ว่าตรงไหนคือ Seq Scan และมันแพงเพราะอะไร
- [ ] เขียน query 3 ชั้นด้วย CTE ที่คนอื่นอ่านเข้าใจได้

---

## อ่านเพิ่ม

- `docs/datawarehouse/05-querying.md` ตัวอย่าง query ของระบบนี้ที่เขียนไว้แล้ว
- `etl/sql/012_helpers.sql` ตัวอย่างฟังก์ชัน SQL ที่เขียนไว้ใช้ซ้ำ

---

ก่อนหน้า [00 — เตรียมเครื่อง](00-setup.md) · ถัดไป [02 — โมเดลข้อมูล](02-data-modeling.md)
