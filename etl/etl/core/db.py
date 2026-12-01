"""การเข้าถึงฐานข้อมูล: ใช้ connection pool ตัวเดียวร่วมกันทั้ง service"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from tenacity import retry, stop_after_attempt, wait_exponential

from .config import settings
from .logging_setup import get_logger

log = get_logger(__name__)

_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            conninfo=settings.dsn,
            min_size=settings.pool_min,
            max_size=settings.pool_max,
            kwargs={"row_factory": dict_row},
            open=True,
            timeout=30,
        )
    return _pool


@retry(stop=stop_after_attempt(30), wait=wait_exponential(multiplier=1, min=1, max=10))
def wait_for_database() -> None:
    """รอจนกว่า Postgres จะรับ connection ได้ เพราะลำดับ start ของ Compose อย่างเดียวยังไม่พอ"""
    with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
        conn.execute("SELECT 1")
    log.info("database reachable at %s:%s/%s", settings.pg_host, settings.pg_port, settings.pg_db)


@contextlib.contextmanager
def transaction() -> Iterator[psycopg.Connection]:
    """connection ที่เปิด transaction ชัดเจน ถ้ามี exception จะ rollback ให้อัตโนมัติ"""
    with pool().connection() as conn:
        with conn.transaction():
            yield conn


@contextlib.contextmanager
def autocommit() -> Iterator[psycopg.Connection]:
    """connection แบบ autocommit จำเป็นสำหรับ DDL ที่รันใน transaction ไม่ได้"""
    conn = psycopg.connect(settings.dsn, autocommit=True, row_factory=dict_row)
    try:
        yield conn
    finally:
        conn.close()


def fetch_all(sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> list[dict]:
    with pool().connection() as conn:
        return conn.execute(sql, params).fetchall()


def fetch_one(sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> dict | None:
    with pool().connection() as conn:
        return conn.execute(sql, params).fetchone()


def execute(sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> int:
    with transaction() as conn:
        cur = conn.execute(sql, params)
        return cur.rowcount


def close() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None
