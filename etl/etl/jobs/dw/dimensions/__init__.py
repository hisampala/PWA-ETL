"""โหลด dimension: `load.py` (feed asset master, SCD1/SCD2) และ `manual_master.py` (ฟอร์มกรอกมือ)
"""

from .load import load_dimensions, register_unknown_devices

__all__ = ["load_dimensions", "register_unknown_devices"]
