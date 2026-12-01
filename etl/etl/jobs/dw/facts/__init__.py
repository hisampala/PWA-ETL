"""stg -> dw: ตาราง fact

การโหลด fact ใช้ SQL แบบ set-based โดยเจตนา การ lookup dimension การคำนวณค่าทางวิศวกรรม
และการทดสอบความผิดปกติทางสถิติ ทำในฐานข้อมูลทั้งหมด คือทำอยู่ข้างข้อมูล
ไม่ต้องดึงข้อมูลหลายล้านแถวเข้ามาใน Python
ฝั่ง Python รับผิดชอบเรื่องช่วงเวลา watermark และ log การรัน

หนึ่งไฟล์ต่อหนึ่ง fact: SQL ของ fact นั้นกับ job ที่รันมันอยู่ด้วยกัน
"""

from .alarm_episodes import load_alarm_episodes
from .dma_flow import load_fact_dma_flow
from .hourly import load_hourly_facts
from .meter_readings import load_fact_meter_readings
from .pump import load_fact_pump_telemetry
from .reservoir import load_fact_reservoir
from .water_quality import load_fact_water_quality
from .work_orders import load_work_orders

__all__ = [
    "load_alarm_episodes",
    "load_fact_dma_flow",
    "load_fact_meter_readings",
    "load_fact_pump_telemetry",
    "load_fact_reservoir",
    "load_fact_water_quality",
    "load_hourly_facts",
    "load_work_orders",
]

# หมายเหตุ: เคยมี job `refresh_caggs` ที่เรียก refresh_continuous_aggregate เองทุก 60 วินาที
# ถูกถอดออกเพราะสองเหตุผล
#   1. policy ของ TimescaleDB รีเฟรชให้อยู่แล้ว (ทุก 1 นาทีสำหรับ cagg ราย 1 นาที)
#      และเปิด real-time aggregation ไว้ ช่วงท้ายที่ยังไม่ materialise จึงถูกอ่านสด ๆ อยู่แล้ว
#   2. การเรียกเองพร้อมกับ policy ทำให้ชนกันจริง เกิด
#      LockNotAvailable: could not refresh continuous aggregate due to a concurrent refresh
#      ซึ่งทำให้ job ล้มเป็นระยะโดยไม่ได้ประโยชน์อะไรเพิ่ม
