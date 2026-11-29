"""ตั้งค่า logging: หนึ่งเหตุการณ์ต่อหนึ่งบรรทัด เพื่อให้ grep ใน log ของ container ได้ง่าย"""

from __future__ import annotations

import logging
import sys

from .config import settings

_FORMAT = "%(asctime)s %(levelname)-7s %(name)-28s %(message)s"


def configure() -> None:
    if logging.getLogger().handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(_FORMAT, datefmt="%Y-%m-%dT%H:%M:%S%z"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(settings.log_level.upper())
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    configure()
    return logging.getLogger(name)
