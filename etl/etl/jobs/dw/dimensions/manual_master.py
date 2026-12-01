"""นำคำขอจากฟอร์มข้อมูลหลัก (raw.manual_master) ไปใช้กับ dw.dim_*

ผลการนำไปใช้เขียนกลับที่ ops.manual_master_result ฟอร์มไม่เขียน dim_* เอง
log ที่ append-only คือร่องรอยการตรวจสอบ และกฎทั้งหมดอยู่ที่เดียวนี้
"""

from __future__ import annotations

from ....core import db
from ....core.logging_setup import get_logger

log = get_logger(__name__)


PENDING_MANUAL_SQL = """
SELECT m.entry_id, m.entity, m.action, m.entity_code, m.payload, m.submitted_by
  FROM raw.manual_master m
  LEFT JOIN ops.manual_master_result r ON r.entry_id = m.entry_id
 WHERE r.entry_id IS NULL
 ORDER BY m.entry_id
"""

MANUAL_AREA_UPSERT_SQL = """
INSERT INTO dw.dim_service_area
    (area_code, area_name, province, region, timezone,
     energy_tariff_thb_kwh, production_cost_thb_m3, tariff_thb_m3)
VALUES (%(area_code)s, %(area_name)s, %(province)s, %(region)s,
        COALESCE(%(timezone)s, 'Asia/Bangkok'),
        COALESCE(%(energy_tariff_thb_kwh)s, 4.20),
        COALESCE(%(production_cost_thb_m3)s, 9.50),
        COALESCE(%(tariff_thb_m3)s, 14.00))
ON CONFLICT (area_code) DO UPDATE SET
    area_name              = COALESCE(EXCLUDED.area_name, dw.dim_service_area.area_name),
    province               = COALESCE(EXCLUDED.province, dw.dim_service_area.province),
    region                 = COALESCE(EXCLUDED.region, dw.dim_service_area.region),
    energy_tariff_thb_kwh  = EXCLUDED.energy_tariff_thb_kwh,
    production_cost_thb_m3 = EXCLUDED.production_cost_thb_m3,
    tariff_thb_m3          = EXCLUDED.tariff_thb_m3,
    updated_at             = now()
"""

MANUAL_DMA_UPSERT_SQL = """
INSERT INTO dw.dim_dma (
    dma_code, dma_name, area_sk, customer_profile, connection_count, population_served,
    mains_length_km, service_line_length_km, avg_pipe_age_years, ground_elevation_m,
    service_min_pressure_bar, service_max_pressure_bar, legit_night_use_l_conn_h, nrw_target_pct)
SELECT %(dma_code)s, %(dma_name)s, a.area_sk, %(customer_profile)s,
       COALESCE(%(connection_count)s, 0), %(population_served)s,
       COALESCE(%(mains_length_km)s, 0), COALESCE(%(service_line_length_km)s, 0),
       %(avg_pipe_age_years)s, %(ground_elevation_m)s,
       COALESCE(%(service_min_pressure_bar)s, 1.0),
       COALESCE(%(service_max_pressure_bar)s, 5.5),
       COALESCE(%(legit_night_use_l_conn_h)s, 1.7),
       COALESCE(%(nrw_target_pct)s, 15.0)
  FROM dw.dim_service_area a
 WHERE a.area_code = %(area_code)s
ON CONFLICT (dma_code) DO UPDATE SET
    dma_name                 = COALESCE(EXCLUDED.dma_name, dw.dim_dma.dma_name),
    area_sk                  = EXCLUDED.area_sk,
    customer_profile         = COALESCE(EXCLUDED.customer_profile, dw.dim_dma.customer_profile),
    connection_count         = EXCLUDED.connection_count,
    population_served        = COALESCE(EXCLUDED.population_served, dw.dim_dma.population_served),
    mains_length_km          = EXCLUDED.mains_length_km,
    service_line_length_km   = EXCLUDED.service_line_length_km,
    avg_pipe_age_years       = COALESCE(EXCLUDED.avg_pipe_age_years, dw.dim_dma.avg_pipe_age_years),
    ground_elevation_m       = COALESCE(EXCLUDED.ground_elevation_m, dw.dim_dma.ground_elevation_m),
    service_min_pressure_bar = EXCLUDED.service_min_pressure_bar,
    service_max_pressure_bar = EXCLUDED.service_max_pressure_bar,
    legit_night_use_l_conn_h = EXCLUDED.legit_night_use_l_conn_h,
    nrw_target_pct           = EXCLUDED.nrw_target_pct,
    updated_at               = now()
"""

AREA_FIELDS = (
    "area_name", "province", "region", "timezone",
    "energy_tariff_thb_kwh", "production_cost_thb_m3", "tariff_thb_m3",
)
AREA_NUMERIC = ("energy_tariff_thb_kwh", "production_cost_thb_m3", "tariff_thb_m3")

DMA_FIELDS = (
    "dma_name", "area_code", "customer_profile", "connection_count", "population_served",
    "mains_length_km", "service_line_length_km", "avg_pipe_age_years", "ground_elevation_m",
    "service_min_pressure_bar", "service_max_pressure_bar",
    "legit_night_use_l_conn_h", "nrw_target_pct",
)
DMA_NUMERIC = (
    "connection_count", "population_served", "mains_length_km", "service_line_length_km",
    "avg_pipe_age_years", "ground_elevation_m", "service_min_pressure_bar",
    "service_max_pressure_bar", "legit_night_use_l_conn_h", "nrw_target_pct",
)
VALID_PROFILES = {"RESIDENTIAL", "DENSE_URBAN", "COMMERCIAL", "SUBURBAN"}


class ManualRejected(Exception):
    """คำขอจาก form ขัดกฎของ warehouse ข้อความจะถูกส่งกลับไปแสดงบนหน้าจอ"""


def _num(payload: dict, key: str) -> float | None:
    """อ่านค่าตัวเลขจาก form โดยถือว่าช่องว่างคือ "ไม่ระบุ" ไม่ใช่ศูนย์"""
    value = payload.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ManualRejected(f"ช่อง {key} ต้องเป็นตัวเลข ได้รับ {value!r}") from exc


def _text(payload: dict, key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _apply_area_upsert(conn, code: str, payload: dict) -> str:
    params = {"area_code": code}
    for field in AREA_FIELDS:
        params[field] = _num(payload, field) if field in AREA_NUMERIC else _text(payload, field)

    if not params["area_name"]:
        raise ManualRejected("ต้องระบุชื่อเขตจ่ายน้ำ")
    for field in AREA_NUMERIC:
        if params[field] is not None and params[field] <= 0:
            raise ManualRejected(f"ช่อง {field} ต้องมากกว่า 0")

    existed = conn.execute(
        "SELECT 1 FROM dw.dim_service_area WHERE area_code = %s", (code,)
    ).fetchone()
    conn.execute(MANUAL_AREA_UPSERT_SQL, params)
    return f"{'แก้ไข' if existed else 'เพิ่ม'}เขตจ่ายน้ำ {code} สำเร็จ"


def _apply_dma_upsert(conn, code: str, payload: dict) -> str:
    params = {"dma_code": code}
    for field in DMA_FIELDS:
        params[field] = _num(payload, field) if field in DMA_NUMERIC else _text(payload, field)

    if not params["dma_name"]:
        raise ManualRejected("ต้องระบุชื่อ DMA")
    if not params["area_code"]:
        raise ManualRejected("ต้องระบุรหัสเขตจ่ายน้ำที่ DMA นี้สังกัด")

    # DMA ต้องสังกัดเขตจ่ายน้ำที่มีอยู่จริง ไม่อย่างนั้น join หา surrogate key ไม่เจอ
    # แล้วข้อมูลของ DMA นี้จะหายจาก warehouse แบบเงียบ ๆ
    if not conn.execute(
        "SELECT 1 FROM dw.dim_service_area WHERE area_code = %s", (params["area_code"],)
    ).fetchone():
        raise ManualRejected(f"ไม่พบเขตจ่ายน้ำ {params['area_code']} ให้สร้างเขตก่อน")

    profile = params["customer_profile"]
    if profile and profile.upper() not in VALID_PROFILES:
        raise ManualRejected(
            f"ประเภทผู้ใช้น้ำต้องเป็นหนึ่งใน {', '.join(sorted(VALID_PROFILES))}"
        )
    params["customer_profile"] = profile.upper() if profile else None

    for field in ("connection_count", "mains_length_km", "service_line_length_km"):
        if params[field] is not None and params[field] < 0:
            raise ManualRejected(f"ช่อง {field} ติดลบไม่ได้")

    p_min = params["service_min_pressure_bar"]
    p_max = params["service_max_pressure_bar"]
    if p_min is not None and p_min <= 0:
        raise ManualRejected("เกณฑ์แรงดันขั้นต่ำต้องมากกว่า 0")
    if p_min is not None and p_max is not None and p_min >= p_max:
        raise ManualRejected("เกณฑ์แรงดันขั้นต่ำต้องน้อยกว่าขั้นสูง")

    target = params["nrw_target_pct"]
    if target is not None and not 0 <= target <= 100:
        raise ManualRejected("เป้า NRW ต้องอยู่ระหว่าง 0 ถึง 100")

    night_use = params["legit_night_use_l_conn_h"]
    if night_use is not None and night_use < 0:
        raise ManualRejected("การใช้น้ำกลางคืนที่ปกติติดลบไม่ได้")

    existed = conn.execute("SELECT 1 FROM dw.dim_dma WHERE dma_code = %s", (code,)).fetchone()
    conn.execute(MANUAL_DMA_UPSERT_SQL, params)
    return f"{'แก้ไข' if existed else 'เพิ่ม'} DMA {code} สำเร็จ"


def _apply_area_delete(conn, code: str) -> str:
    row = conn.execute(
        """
        SELECT a.area_sk,
               (SELECT count(*) FROM dw.dim_dma d WHERE d.area_sk = a.area_sk)     AS dmas,
               (SELECT count(*) FROM dw.dim_station s WHERE s.area_sk = a.area_sk) AS stations,
               (SELECT count(*) FROM dw.dim_device v WHERE v.area_sk = a.area_sk)  AS devices
          FROM dw.dim_service_area a
         WHERE a.area_code = %s
        """,
        (code,),
    ).fetchone()
    if row is None:
        raise ManualRejected(f"ไม่พบเขตจ่ายน้ำ {code}")

    blockers = [
        f"{row['dmas']} DMA" if row["dmas"] else None,
        f"{row['stations']} สถานี" if row["stations"] else None,
        f"{row['devices']} เครื่องสูบ" if row["devices"] else None,
    ]
    blockers = [b for b in blockers if b]
    if blockers:
        raise ManualRejected(
            f"ลบเขต {code} ไม่ได้ เพราะยังมี {' และ '.join(blockers)} อ้างอิงอยู่ ให้ย้ายหรือลบของพวกนั้นก่อน"
        )

    conn.execute("DELETE FROM dw.dim_service_area WHERE area_code = %s", (code,))
    return f"ลบเขตจ่ายน้ำ {code} แล้ว"


def _apply_dma_delete(conn, code: str) -> str:
    row = conn.execute(
        """
        SELECT d.dma_sk,
               (SELECT count(*) FROM dw.dim_station s WHERE s.dma_sk = d.dma_sk) AS stations,
               (SELECT count(*) FROM dw.dim_device v WHERE v.dma_sk = d.dma_sk)  AS devices,
               (SELECT count(*) FROM dw.fact_dma_hourly h WHERE h.dma_sk = d.dma_sk) AS hours
          FROM dw.dim_dma d
         WHERE d.dma_code = %s
        """,
        (code,),
    ).fetchone()
    if row is None:
        raise ManualRejected(f"ไม่พบ DMA {code}")

    if row["stations"] or row["devices"]:
        parts = []
        if row["stations"]:
            parts.append(f"{row['stations']} สถานี")
        if row["devices"]:
            parts.append(f"{row['devices']} เครื่องสูบ")
        raise ManualRejected(
            f"ลบ DMA {code} ไม่ได้ เพราะยังมี {' และ '.join(parts)} อ้างอิงอยู่"
        )
    # มีประวัติแล้วลบไม่ได้ เพราะ fact ที่ชี้มาจะกลายเป็นแถวที่ไม่มี dimension
    # ซึ่งทำให้ตัวเลขย้อนหลังอธิบายไม่ได้ ถือเป็นหลักพื้นฐานของ warehouse
    if row["hours"]:
        raise ManualRejected(
            f"ลบ DMA {code} ไม่ได้ เพราะมีข้อมูลย้อนหลังแล้ว {row['hours']} ชั่วโมง "
            f"การลบจะทำให้ fact ที่ชี้มาอธิบายไม่ได้"
        )

    conn.execute("DELETE FROM dw.dim_dma WHERE dma_code = %s", (code,))
    return f"ลบ DMA {code} แล้ว"


def apply_manual_master(ctx) -> None:
    """นำคำขอที่ผู้กรอกผ่าน form ไปใช้ ทีละรายการ

    แต่ละรายการอยู่ใน transaction ของตัวเอง รายการที่ถูกปฏิเสธจึงไม่ทำให้
    รายการอื่นใน batch เดียวกันตกไปด้วย
    """
    pending = db.fetch_all(PENDING_MANUAL_SQL)
    if not pending:
        return

    applied = rejected = 0
    for entry in pending:
        code = str(entry["entity_code"]).strip().upper()
        payload = entry["payload"] or {}
        try:
            with db.transaction() as conn:
                if entry["action"] == "RELEASE":
                    # ไม่แตะ dimension เลย แค่บันทึกว่าเลิกยึดค่าที่กรอกมือ
                    # รอบถัดไป feed asset/master จะกลับมาเป็นเจ้าของเรกคอร์ดนี้
                    message = (
                        f"คืนสิทธิ์ {code} ให้ feed asset/master เป็นเจ้าของแล้ว "
                        f"ค่าที่กรอกมือจะไม่ถูกนำไปใช้ซ้ำอีก"
                    )
                elif entry["entity"] == "SERVICE_AREA":
                    message = (
                        _apply_area_upsert(conn, code, payload)
                        if entry["action"] == "UPSERT"
                        else _apply_area_delete(conn, code)
                    )
                else:
                    message = (
                        _apply_dma_upsert(conn, code, payload)
                        if entry["action"] == "UPSERT"
                        else _apply_dma_delete(conn, code)
                    )
                conn.execute(
                    """
                    INSERT INTO ops.manual_master_result (entry_id, status, message)
                    VALUES (%s, 'APPLIED', %s)
                    ON CONFLICT (entry_id) DO UPDATE
                       SET status = 'APPLIED', message = EXCLUDED.message, applied_at = now()
                    """,
                    (entry["entry_id"], message),
                )
            applied += 1
            log.info("manual master #%s: %s", entry["entry_id"], message)
        except ManualRejected as exc:
            db.execute(
                """
                INSERT INTO ops.manual_master_result (entry_id, status, message)
                VALUES (%s, 'REJECTED', %s)
                ON CONFLICT (entry_id) DO UPDATE
                   SET status = 'REJECTED', message = EXCLUDED.message, applied_at = now()
                """,
                (entry["entry_id"], str(exc)),
            )
            rejected += 1
            log.warning("manual master #%s ถูกปฏิเสธ: %s", entry["entry_id"], exc)
        except Exception as exc:  # noqa: BLE001 - ต้องไม่ให้รายการเดียวล้มทั้ง job
            db.execute(
                """
                INSERT INTO ops.manual_master_result (entry_id, status, message)
                VALUES (%s, 'REJECTED', %s)
                ON CONFLICT (entry_id) DO UPDATE
                   SET status = 'REJECTED', message = EXCLUDED.message, applied_at = now()
                """,
                (entry["entry_id"], f"ผิดพลาดที่ฐานข้อมูล: {type(exc).__name__}: {exc}"[:500]),
            )
            rejected += 1
            log.exception("manual master #%s ผิดพลาด", entry["entry_id"])

    ctx.add_metric("manual_applied", applied)
    if rejected:
        ctx.add_metric("manual_rejected", rejected)


OVERRIDE_SQL = "SELECT entity, entity_code, payload FROM mart.v_manual_master_override"


def reapply_manual_overrides(ctx) -> None:
    """นำค่าที่ผู้กรอกมือไปใช้ซ้ำทุกรอบ ทับค่าที่ feed asset/master ส่งมา

    จำเป็นต้องทำซ้ำ ไม่ใช่ทำครั้งเดียว เพราะ feed ส่งมาใหม่ทุกนาที
    ถ้านำไปใช้แค่ครั้งแรก ค่าที่คนแก้จะถูก feed เขียนทับคืนภายในไม่ถึงนาที
    ซึ่งผู้กรอกจะเห็นว่า "แก้แล้วแต่ค่าเด้งกลับ" โดยไม่มีคำอธิบาย

    เรกคอร์ดที่ feed ไม่ได้ส่งมา (เช่นเขตที่เปิดใหม่) การทำซ้ำไม่มีผลข้างเคียง
    ส่วนเรกคอร์ดที่อยากคืนให้ feed เป็นเจ้าของ ให้ส่ง action RELEASE
    """
    overrides = db.fetch_all(OVERRIDE_SQL)
    if not overrides:
        return

    reapplied = skipped = 0
    for row in overrides:
        code = row["entity_code"]
        payload = row["payload"] or {}
        try:
            with db.transaction() as conn:
                if row["entity"] == "SERVICE_AREA":
                    _apply_area_upsert(conn, code, payload)
                else:
                    _apply_dma_upsert(conn, code, payload)
            reapplied += 1
        except ManualRejected as exc:
            # เคยนำไปใช้สำเร็จแล้วแต่รอบนี้ไม่ผ่าน เช่นเขตแม่ถูกลบไปทีหลัง
            # ข้ามไปเฉย ๆ ไม่ต้องล้ม job และไม่ต้องเขียนผลซ้ำทุก 30 วินาที
            skipped += 1
            log.warning("ข้ามการยึดค่า %s %s: %s", row["entity"], code, exc)

    ctx.add_metric("manual_overrides_reapplied", reapplied)
    if skipped:
        ctx.add_metric("manual_overrides_skipped", skipped)
