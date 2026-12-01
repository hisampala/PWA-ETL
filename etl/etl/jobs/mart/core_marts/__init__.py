"""mart ส่วนที่คำนวณด้วย SQL: หนึ่งไฟล์ต่อหนึ่ง mart กับ `build.py` เป็นตัวสั่งรัน
"""

from .build import build_core_marts

__all__ = ["build_core_marts"]
