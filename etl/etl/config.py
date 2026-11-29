"""ค่าตั้งต้นของ ETL service

ทุกค่าอ่านจาก environment variable เพื่อให้ image เดียวกันรันได้ทั้งบนเครื่อง dev
บน Compose และบน CI โดยไม่ต้องแก้โค้ด
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class RangeRule:
    """ช่วงค่าที่เป็นไปได้ทางกายภาพของค่าวัดหนึ่งตัว ใช้ตรวจความถูกต้อง (validity)"""

    low: float
    high: float
    allow_negative: bool = False


# ค่าที่หลุดออกนอกช่วงเหล่านี้ เป็นไปไม่ได้สำหรับระบบประปาที่จำลองไว้
# จึงถือว่าเป็นความผิดพลาดของเซ็นเซอร์หรือการ scale ที่ PLC ไม่ใช่กระบวนการเบี่ยงเบนจริง

PUMP_RANGES: dict[str, RangeRule] = {
    "suction_bar": RangeRule(0.0, 15.0),
    "discharge_bar": RangeRule(0.0, 20.0),
    "flow_m3h": RangeRule(0.0, 500.0),
    "motor_temp_c": RangeRule(-10.0, 180.0),
    "current_amp": RangeRule(0.0, 200.0),
    "voltage_v": RangeRule(180.0, 520.0),
    "power_kw": RangeRule(0.0, 150.0),
    "vibration_mms": RangeRule(0.0, 60.0),
    "rpm": RangeRule(0.0, 4000.0),
    "runtime_hours": RangeRule(0.0, 500_000.0),
}

DMA_RANGES: dict[str, RangeRule] = {
    "inlet_flow_m3h": RangeRule(0.0, 1500.0),
    "inlet_total_m3": RangeRule(0.0, 1e9),
    "zone_pressure_bar": RangeRule(0.0, 12.0),
    "min_pressure_bar": RangeRule(0.0, 12.0),
    "valve_position_pct": RangeRule(0.0, 100.0),
}

RESERVOIR_RANGES: dict[str, RangeRule] = {
    "level_m": RangeRule(0.0, 30.0),
    "volume_m3": RangeRule(0.0, 200_000.0),
    "pct_full": RangeRule(0.0, 105.0),
    "inflow_m3h": RangeRule(0.0, 3000.0),
    "outflow_m3h": RangeRule(0.0, 3000.0),
}

QUALITY_RANGES: dict[str, RangeRule] = {
    "chlorine_mg_l": RangeRule(0.0, 10.0),
    "turbidity_ntu": RangeRule(0.0, 200.0),
    "ph": RangeRule(0.0, 14.0),
    "conductivity_us_cm": RangeRule(0.0, 5000.0),
    "water_temp_c": RangeRule(0.0, 60.0),
}

AMI_RANGES: dict[str, RangeRule] = {
    "index_m3": RangeRule(0.0, 10_000_000.0),
    # ปริมาณใช้น้ำติดลบเป็นไปได้ในโลกจริง (น้ำไหลย้อน) จึงยอมรับแต่ติด flag ไว้
    "consumption_m3": RangeRule(-50.0, 500.0, allow_negative=True),
    "flow_lph": RangeRule(-50_000.0, 500_000.0, allow_negative=True),
    "battery_pct": RangeRule(0.0, 100.0),
}

VALID_PUMP_STATUSES = {"RUNNING", "STANDBY", "STARTING", "STOPPING", "FAULT", "MAINTENANCE"}


@dataclass(frozen=True)
class QualityLimit:
    """เกณฑ์คุณภาพน้ำ ค่าเดียวกับที่เก็บใน dw.ref_quality_limit"""

    param: str
    column: str
    min_value: float | None
    max_value: float | None
    violation_code: str


# อ้างอิงเกณฑ์น้ำประปาดื่มได้ของไทยและแนวทางของ WHO
QUALITY_LIMITS: tuple[QualityLimit, ...] = (
    QualityLimit("chlorine", "chlorine_mg_l", 0.20, 1.00, "LOW_CHLORINE"),
    QualityLimit("turbidity", "turbidity_ntu", None, 4.00, "HIGH_TURBIDITY"),
    QualityLimit("ph", "ph", 6.50, 8.50, "PH_OUT_OF_RANGE"),
    QualityLimit("conductivity", "conductivity_us_cm", None, 1200.0, "HIGH_CONDUCTIVITY"),
)


@dataclass(frozen=True)
class Settings:
    # --- ฐานข้อมูล ------------------------------------------------------
    pg_host: str = os.environ.get("PGHOST", "timescaledb")
    pg_port: int = _int("PGPORT", 5432)
    pg_db: str = os.environ.get("PGDATABASE", "scada_db")
    pg_user: str = os.environ.get("PGUSER", "scada_user")
    pg_password: str = os.environ.get("PGPASSWORD", "scada_password")
    pool_min: int = _int("PG_POOL_MIN", 1)
    # 22 job รันพร้อมกันได้ และแต่ละ job ขอ connection หลายครั้งต่อหนึ่งรอบ
    # (เปิด run log, อ่านข้อมูล, เขียน, เลื่อน watermark, ปิด run log)
    # pool เล็กเกินจะได้ PoolTimeout ไม่ใช่เพราะฐานข้อมูลช้า แต่เพราะรอคิว connection
    pool_max: int = _int("PG_POOL_MAX", 32)

    # --- พฤติกรรมการทำงาน ----------------------------------------------
    timezone: str = os.environ.get("ETL_TZ", "Asia/Bangkok")
    log_level: str = os.environ.get("LOG_LEVEL", "INFO")
    run_migrations: bool = _bool("RUN_MIGRATIONS", True)
    batch_size: int = _int("ETL_BATCH_SIZE", 5_000)
    # orchestrator: "apscheduler" (ค่าเริ่มต้น) หรือ "prefect"
    # ทั้งสองทางใช้ job ชุดเดียวกันและคาบเดียวกัน ต่างกันแค่ตัวจัดตารางงานและหน้าจอ
    orchestrator: str = os.environ.get("ORCHESTRATOR", "apscheduler")
    # จำนวน flow run ที่ Prefect รันพร้อมกันได้ เครื่อง 2 vCPU ใช้งานเต็มกำลังที่ 2.07 core
    # จึงต้องกั้น ไม่งั้น flow run ที่ค้างคิวจะยิง DB พร้อมกันทั้งหมด
    prefect_run_limit: int = _int("PREFECT_RUN_LIMIT", 4)

    # เผื่อเวลาสำหรับข้อมูลที่มาช้า micro-batch จะอ่านย้อนหลังเท่านี้ทุกครั้ง
    # ข้อความที่มาผิดลำดับจึงยังถูกหยิบไปประมวลผล ไม่ถูกข้ามไปตลอดกาล
    late_grace_seconds: int = _int("ETL_LATE_GRACE_SECONDS", 300)
    # raw.ingest_ts ถูกกำหนดตอน insert จึงเดินหน้าเสมอ ไม่ต้องย้อนไกลเท่า event_ts
    raw_grace_seconds: int = _int("ETL_RAW_GRACE_SECONDS", 5)
    stale_telemetry_seconds: int = _int("ETL_STALE_SECONDS", 120)

    # --- ตารางเวลา (วินาที) ---------------------------------------------
    stage_interval_seconds: int = _int("SCHED_STAGE_SECONDS", 10)
    fact_interval_seconds: int = _int("SCHED_FACT_SECONDS", 10)
    episode_interval_seconds: int = _int("SCHED_EPISODE_SECONDS", 60)
    hourly_agg_interval_seconds: int = _int("SCHED_HOURLY_SECONDS", 120)
    mart_interval_seconds: int = _int("SCHED_MART_SECONDS", 300)
    dq_interval_seconds: int = _int("SCHED_DQ_SECONDS", 180)
    # ภาพรวมคุณภาพข้อมูลรายวันไม่ต้องสร้างใหม่ทุกรอบของ job
    #
    # เดิมตั้ง 900 วินาทีเพราะคำสั่งสร้างใช้เวลา 23 วินาที
    # ตอนนี้อ่านจาก continuous aggregate แล้วเหลือ 163–725 ms
    # จึงลดเหลือ 300 วินาที ให้ตัวเลขบน dashboard ใหม่กว่าเดิม
    dq_daily_interval_seconds: int = _int("SCHED_DQ_DAILY_SECONDS", 300)
    dimension_interval_seconds: int = _int("SCHED_DIM_SECONDS", 30)

    # --- เกณฑ์เชิงธุรกิจของการประปา --------------------------------------
    # พลังงานจำเพาะที่ถือว่าดีสำหรับการสูบจ่ายน้ำ (kWh ต่อน้ำ 1 m3)
    energy_benchmark_kwh_m3: float = _float("ENERGY_BENCHMARK_KWH_M3", 0.32)
    # ขอบเขตการจัดระดับผลงานด้านน้ำสูญเสีย (NRW %) เทียบเป้าของแต่ละ DMA
    nrw_good_pct: float = _float("NRW_GOOD_PCT", 15.0)
    nrw_acceptable_pct: float = _float("NRW_ACCEPTABLE_PCT", 25.0)
    nrw_poor_pct: float = _float("NRW_POOR_PCT", 35.0)
    # ILI (Infrastructure Leakage Index) ตามแนวทาง World Bank
    # ต่ำกว่า 2 = ดีมาก, 2-4 = พอใช้, 4-8 = ต้องปรับปรุง, เกิน 8 = แย่
    ili_good: float = _float("ILI_GOOD", 2.0)
    ili_acceptable: float = _float("ILI_ACCEPTABLE", 4.0)
    ili_poor: float = _float("ILI_POOR", 8.0)
    # ช่วงเวลากลางคืนที่ใช้หา Minimum Night Flow (ชั่วโมงตามเวลาท้องถิ่น)
    mnf_window_start_hour: int = _int("MNF_START_HOUR", 1)
    mnf_window_end_hour: int = _int("MNF_END_HOUR", 4)
    # ตัวคูณแปลงน้ำรั่วช่วงกลางคืนเป็นน้ำรั่วทั้งวัน (Night-Day Factor)
    # กลางวันแรงดันต่ำกว่าเล็กน้อย น้ำรั่วจึงน้อยกว่าตอนกลางคืน ค่าทั่วไปอยู่ราว 20-22
    night_day_factor: float = _float("NIGHT_DAY_FACTOR", 21.0)
    # เกณฑ์แรงดันบริการขั้นต่ำสำหรับ DMA ที่ไม่ได้ระบุไว้ใน dimension
    default_min_pressure_bar: float = _float("DEFAULT_MIN_PRESSURE_BAR", 1.0)
    # อายุสูงสุดของ alarm episode ที่ยอมให้เปิดค้างไว้
    #
    # ถ้าอุปกรณ์หยุดส่งข้อมูลระหว่างที่ยังเตือนอยู่ จะไม่มีทั้ง event เคลียร์
    # และข้อมูลใหม่ที่ยืนยันว่ากลับมาปกติ episode จึงเปิดค้างถาวร
    # และ downtime_minutes ของมันจะโตขึ้นเองทุกวินาทีเพราะคิดจาก now()
    # พบจริงเมื่อ 2026-11-28: episode ค้าง 836 นาทีของอุปกรณ์ที่เงียบไปแล้ว
    alarm_episode_max_open_hours: int = _int("ALARM_EPISODE_MAX_OPEN_HOURS", 12)
    # health index ที่ต่ำกว่านี้ถือว่าเครื่องสูบต้องเข้าซ่อม
    health_action_threshold: float = _float("HEALTH_ACTION_THRESHOLD", 55.0)

    # --- คุณภาพข้อมูล ----------------------------------------------------
    dq_warn_ratio: float = _float("DQ_WARN_RATIO", 0.02)
    dq_critical_ratio: float = _float("DQ_CRITICAL_RATIO", 0.10)
    mart_lookback_days: int = _int("MART_LOOKBACK_DAYS", 7)

    dq_dimensions: tuple[str, ...] = field(
        default=("completeness", "validity", "uniqueness", "timeliness", "consistency")
    )

    @property
    def dsn(self) -> str:
        return (
            f"host={self.pg_host} port={self.pg_port} dbname={self.pg_db} "
            f"user={self.pg_user} password={self.pg_password} "
            f"application_name=python-etl"
        )


settings = Settings()
