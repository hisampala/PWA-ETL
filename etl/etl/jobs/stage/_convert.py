"""ตัวแปลงค่าดิบจาก JSON เป็นชนิดที่ stg ต้องการ
"""

from __future__ import annotations

from datetime import datetime, timezone

def parse_ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def norm_code(value) -> str | None:
    if value in (None, ""):
        return None
    return str(value).strip().upper()
