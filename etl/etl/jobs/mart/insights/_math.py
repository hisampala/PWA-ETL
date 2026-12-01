"""ตัวช่วยคำนวณที่ mart วิเคราะห์ทั้งสองตัวใช้ร่วมกัน
"""

from __future__ import annotations

from datetime import date

def slope(points: list[tuple[float, float]]) -> float | None:
    """ความชันแบบ least squares ของ y เทียบ x คืน None ถ้าคำนวณไม่ได้"""
    n = len(points)
    if n < 3:
        return None
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    if sxx == 0:
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    return sxy / sxx


# ===========================================================================
# mart.leakage_candidates
# ===========================================================================


def round_or_none(value, digits: int):
    return round(value, digits) if value is not None else None


def days_since(value, today: date) -> int | None:
    if value is None:
        return None
    if hasattr(value, "date"):
        value = value.date()
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return None
    return (today - value).days
