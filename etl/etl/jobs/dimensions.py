"""raw -> dw: dimension มาตรฐานของระบบประปา

`dim_service_area`, `dim_dma`, `dim_station`, `dim_customer_meter` และ `dim_sample_point`
เป็น SCD Type 1 (เขียนทับ) เพราะคุณสมบัติของ DMA และมาตรเปลี่ยนไม่บ่อย
และเมื่อเปลี่ยนก็ถือว่าค่าใหม่ถูกต้องย้อนหลังด้วย

`dim_device` (เครื่องสูบ) เป็น Type 2: เมื่อคุณสมบัติที่เราติดตามเปลี่ยน เช่น เปลี่ยนพิกัดเครื่อง
โอเวอร์ฮอล หรือแก้เกณฑ์ alarm ระบบจะปิดแถวปัจจุบันแล้วเปิดเวอร์ชันใหม่
fact ในอดีตจึงยังชี้ไปที่คุณสมบัติที่เป็นจริงในตอนที่วัดค่านั้น
"""

from __future__ import annotations

import hashlib
import json

from .. import db, runlog
from ..logging_setup import get_logger

log = get_logger(__name__)

# คุณสมบัติที่ถ้าเปลี่ยนแล้วต้องสร้างเวอร์ชันใหม่แบบ SCD2
TRACKED_ATTRS = (
    "device_name", "station_code", "manufacturer", "model", "criticality",
    "rated_power_kw", "rated_flow_m3h", "rated_head_bar", "install_date",
    "overhaul_date", "temp_warn_c", "temp_alarm_c", "vib_warn_mms",
    "vib_alarm_mms", "current_warn_a", "suction_min_bar",
)


def _row_hash(payload: dict) -> str:
    material = json.dumps({k: payload.get(k) for k in TRACKED_ATTRS}, sort_keys=True, default=str)
    return hashlib.sha256(material.encode()).hexdigest()[:32]


AREA_SQL = """
INSERT INTO dw.dim_service_area
    (area_code, area_name, province, region, timezone,
     energy_tariff_thb_kwh, production_cost_thb_m3, tariff_thb_m3)
VALUES (%(area_code)s, %(area_name)s, %(province)s, %(region)s,
        COALESCE(%(timezone)s, 'Asia/Bangkok'),
        COALESCE(%(energy_tariff_thb_kwh)s, 4.20),
        COALESCE(%(production_cost_thb_m3)s, 9.50),
        COALESCE(%(tariff_thb_m3)s, 14.00))
ON CONFLICT (area_code) DO UPDATE SET
    area_name              = EXCLUDED.area_name,
    province               = EXCLUDED.province,
    region                 = EXCLUDED.region,
    timezone               = EXCLUDED.timezone,
    energy_tariff_thb_kwh  = EXCLUDED.energy_tariff_thb_kwh,
    production_cost_thb_m3 = EXCLUDED.production_cost_thb_m3,
    tariff_thb_m3          = EXCLUDED.tariff_thb_m3,
    updated_at             = now()
"""

DMA_SQL = """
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
    dma_name                 = EXCLUDED.dma_name,
    area_sk                  = EXCLUDED.area_sk,
    customer_profile         = EXCLUDED.customer_profile,
    connection_count         = EXCLUDED.connection_count,
    population_served        = EXCLUDED.population_served,
    mains_length_km          = EXCLUDED.mains_length_km,
    service_line_length_km   = EXCLUDED.service_line_length_km,
    avg_pipe_age_years       = EXCLUDED.avg_pipe_age_years,
    ground_elevation_m       = EXCLUDED.ground_elevation_m,
    service_min_pressure_bar = EXCLUDED.service_min_pressure_bar,
    service_max_pressure_bar = EXCLUDED.service_max_pressure_bar,
    legit_night_use_l_conn_h = EXCLUDED.legit_night_use_l_conn_h,
    nrw_target_pct           = EXCLUDED.nrw_target_pct,
    updated_at               = now()
"""

STATION_SQL = """
INSERT INTO dw.dim_station (
    station_code, station_name, dma_sk, area_sk, station_type,
    reservoir_code, reservoir_capacity_m3, reservoir_height_m)
SELECT %(station_code)s, %(station_name)s, d.dma_sk, a.area_sk,
       COALESCE(%(station_type)s, 'BOOSTER'), %(reservoir_code)s,
       %(reservoir_capacity_m3)s, %(reservoir_height_m)s
  FROM dw.dim_service_area a
  LEFT JOIN dw.dim_dma d ON d.dma_code = %(dma_code)s
 WHERE a.area_code = %(area_code)s
ON CONFLICT (station_code) DO UPDATE SET
    station_name          = EXCLUDED.station_name,
    dma_sk                = EXCLUDED.dma_sk,
    area_sk               = EXCLUDED.area_sk,
    station_type          = EXCLUDED.station_type,
    reservoir_code        = EXCLUDED.reservoir_code,
    reservoir_capacity_m3 = EXCLUDED.reservoir_capacity_m3,
    reservoir_height_m    = EXCLUDED.reservoir_height_m,
    updated_at            = now()
"""

SAMPLE_POINT_SQL = """
INSERT INTO dw.dim_sample_point
    (point_code, point_name, dma_sk, area_sk, point_type, distance_from_station_km)
SELECT %(point_code)s, %(point_name)s, d.dma_sk, a.area_sk,
       COALESCE(%(point_type)s, 'NETWORK'), %(distance_from_station_km)s
  FROM dw.dim_service_area a
  LEFT JOIN dw.dim_dma d ON d.dma_code = %(dma_code)s
 WHERE a.area_code = %(area_code)s
ON CONFLICT (point_code) DO UPDATE SET
    point_name               = EXCLUDED.point_name,
    dma_sk                   = EXCLUDED.dma_sk,
    area_sk                  = EXCLUDED.area_sk,
    point_type               = EXCLUDED.point_type,
    distance_from_station_km = EXCLUDED.distance_from_station_km,
    updated_at               = now()
"""

METER_SQL = """
INSERT INTO dw.dim_customer_meter
    (meter_code, dma_sk, area_sk, customer_type, meter_size_mm, meter_brand,
     install_date, accuracy_error_pct, is_active)
SELECT %(meter_code)s, d.dma_sk, a.area_sk, %(customer_type)s,
       %(meter_size_mm)s, %(meter_brand)s,
       NULLIF(%(install_date)s, '')::date,
       COALESCE(%(accuracy_error_pct)s, 0),
       COALESCE(%(is_active)s, TRUE)
  FROM dw.dim_service_area a
  LEFT JOIN dw.dim_dma d ON d.dma_code = %(dma_code)s
 WHERE a.area_code = %(area_code)s
ON CONFLICT (meter_code) DO UPDATE SET
    dma_sk             = EXCLUDED.dma_sk,
    area_sk            = EXCLUDED.area_sk,
    customer_type      = EXCLUDED.customer_type,
    meter_size_mm      = EXCLUDED.meter_size_mm,
    meter_brand        = EXCLUDED.meter_brand,
    install_date       = EXCLUDED.install_date,
    accuracy_error_pct = EXCLUDED.accuracy_error_pct,
    is_active          = EXCLUDED.is_active,
    updated_at         = now()
"""

DEVICE_INSERT_SQL = """
INSERT INTO dw.dim_device (
    device_code, device_name, station_sk, dma_sk, area_sk, manufacturer, model,
    criticality, rated_power_kw, rated_flow_m3h, rated_head_bar,
    install_date, overhaul_date, temp_warn_c, temp_alarm_c,
    vib_warn_mms, vib_alarm_mms, current_warn_a, suction_min_bar,
    valid_from, valid_to, is_current, row_hash)
SELECT %(device_code)s, %(device_name)s, s.station_sk, d.dma_sk, a.area_sk,
       %(manufacturer)s, %(model)s, %(criticality)s,
       %(rated_power_kw)s, %(rated_flow_m3h)s, %(rated_head_bar)s,
       NULLIF(%(install_date)s, '')::date,
       NULLIF(%(overhaul_date)s, '')::date,
       COALESCE(%(temp_warn_c)s, 75), COALESCE(%(temp_alarm_c)s, 90),
       -- ถ้า asset master ไม่ได้ส่งเกณฑ์มา ให้คำนวณจาก ISO 10816-7:2009
       -- ตาม category (จาก criticality) และกำลังพิกัด ไม่ใช่ค่าเดียวทุกเครื่อง
       COALESCE(%(vib_warn_mms)s,
                dw.iso10816_7_vib_warn_mms(%(criticality)s, %(rated_power_kw)s)),
       COALESCE(%(vib_alarm_mms)s,
                dw.iso10816_7_vib_alarm_mms(%(criticality)s, %(rated_power_kw)s)),
       COALESCE(%(current_warn_a)s, 18), COALESCE(%(suction_min_bar)s, 0.25),
       now(), 'infinity', TRUE, %(row_hash)s
  FROM dw.dim_service_area a
  LEFT JOIN dw.dim_station s ON s.station_code = %(station_code)s
  LEFT JOIN dw.dim_dma d     ON d.dma_code = %(dma_code)s
 WHERE a.area_code = %(area_code)s
"""


CURRENT_DEVICE_HASH_SQL = """
SELECT device_code, device_sk, row_hash FROM dw.dim_device WHERE is_current
"""

CLOSE_DEVICE_VERSIONS_SQL = """
UPDATE dw.dim_device
   SET valid_to = now(), is_current = FALSE, updated_at = now()
 WHERE device_sk = ANY(%s)
"""


def load_dimensions() -> None:
    """โหลด dimension ทั้งหมดจาก feed asset master

    ใช้ `executemany` ไม่ใช่ลูป `execute` ทีละแถว
    ที่ 100 DMA feed มี 6 เขต + 100 DMA + 100 สถานี + 200 จุดเก็บตัวอย่าง
    + 4,000 มาตร + 300 เครื่องสูบ รวมกว่า 4,700 แถว
    ถ้ายิงทีละคำสั่งจะเป็น 4,700 round trip ซึ่งใช้เวลาเป็นนาที
    psycopg จะ pipeline คำสั่งใน executemany ให้ เหลือการรอ network รอบเดียวต่อหนึ่งกลุ่ม
    """
    job = "load_dimensions"
    with runlog.job_run(job) as ctx:
        master = db.fetch_one(
            "SELECT ingest_ts, payload FROM raw.asset_master ORDER BY ingest_ts DESC LIMIT 1"
        )
        if not master:
            log.debug("ยังไม่ได้รับ feed asset master")
            apply_manual_master(ctx)
            reapply_manual_overrides(ctx)
            return

        # ข้ามการ upsert ทั้งก้อนถ้า feed ไม่ได้เปลี่ยนตั้งแต่รอบก่อน
        #
        # simulator ส่ง asset master เฉพาะเมื่อข้อมูลเปลี่ยน ปกติจึงมีแถวเดียวค้างอยู่
        # ถ้าไม่เช็กก่อน job นี้จะ upsert 4,706 แถวซ้ำทุก 30 วินาทีโดยไม่ได้อะไรเลย
        # ซึ่งที่ 100 DMA กินเวลาหลายสิบวินาทีต่อรอบและแย่ง CPU กับงานที่จำเป็น
        feed_job = "load_dimensions_asset_feed"
        processed_until = runlog.get_watermark(feed_job)
        if master["ingest_ts"] <= processed_until:
            ctx.add_metric("asset_feed", "unchanged")
            apply_manual_master(ctx)
            reapply_manual_overrides(ctx)
            return

        payload = master["payload"]
        areas = payload.get("service_areas") or []
        dmas = payload.get("dmas") or []
        stations = payload.get("stations") or []
        points = payload.get("sample_points") or []
        meters = payload.get("customer_meters") or []
        devices = payload.get("devices") or []
        ctx.rows_read = len(areas) + len(dmas) + len(stations) + len(points) + len(meters) + len(devices)

        written = 0
        with db.transaction() as conn, conn.cursor() as cur:
            # ลำดับสำคัญ: dimension ที่เป็นแม่ต้องมีก่อน ไม่อย่างนั้น join หา surrogate key ไม่เจอ
            for sql, rows in (
                (AREA_SQL, areas),
                (DMA_SQL, dmas),
                (STATION_SQL, stations),
                (SAMPLE_POINT_SQL, points),
                (METER_SQL, meters),
            ):
                if rows:
                    cur.executemany(sql, rows)
                    written += len(rows)

            # --- dim_device: SCD Type 2 ---
            # อ่าน hash ปัจจุบันของทุกเครื่องมาครั้งเดียว แล้วตัดสินใจใน Python
            # ดีกว่าถาม DB ทีละเครื่อง ซึ่งที่ 300 เครื่องคือ 300 round trip
            current = {
                r["device_code"]: r
                for r in cur.execute(CURRENT_DEVICE_HASH_SQL).fetchall()
            }

            to_close: list[int] = []
            to_insert: list[dict] = []
            for device in devices:
                device = dict(device)
                device["device_code"] = str(device["device_code"]).upper()
                device["row_hash"] = _row_hash(device)

                existing = current.get(device["device_code"])
                if existing and existing["row_hash"] == device["row_hash"]:
                    continue
                if existing:
                    # ปิดเวอร์ชันเดิม โดยให้ valid_to ของแถวเก่าเท่ากับ valid_from
                    # ของแถวใหม่ ช่วงเวลาจึงต่อเนื่องไม่มีรอยขาด
                    to_close.append(existing["device_sk"])
                to_insert.append(device)

            if to_close:
                cur.execute(CLOSE_DEVICE_VERSIONS_SQL, (to_close,))
            if to_insert:
                cur.executemany(DEVICE_INSERT_SQL, to_insert)
                written += len(to_insert)

            ctx.add_metric("scd2_new_versions", len(to_close))
            if to_insert:
                ctx.add_metric("device_versions_written", len(to_insert))

        ctx.rows_written = written
        ctx.watermark_to = master["ingest_ts"]
        runlog.set_watermark(feed_job, master["ingest_ts"])

        # ต้องรันหลัง feed เสมอ ค่าที่ผู้กรอกจึงทับค่าที่ feed ส่งมา
        apply_manual_master(ctx)
        reapply_manual_overrides(ctx)


def register_unknown_devices() -> None:
    """ลงทะเบียนเครื่องสูบที่เห็นใน stg แต่ยังไม่มีใน asset master

    แยกเป็น job ของตัวเองและรันห่างกว่า เพราะ query นี้สแกน stg.pump_telemetry
    ย้อนหลัง 10 นาที ซึ่งที่ 150 แถวต่อวินาทีคือเกือบแสนแถว
    การรันทุก 30 วินาทีคู่กับ load_dimensions เป็นการจ่าย CPU ซ้ำโดยไม่จำเป็น
    เครื่องที่เพิ่งติดตั้งรอ 5 นาทีได้
    """
    with runlog.job_run("register_unknown_devices") as ctx:
        _register_unknown_devices(ctx)


def _register_unknown_devices(ctx) -> None:
    """เครื่องสูบที่เห็นใน stg แต่ยังไม่มีใน asset master ก็ต้องมี surrogate key

    ถ้าไม่ทำขั้นนี้ ข้อมูลจากเครื่องที่เพิ่งติดตั้งจะ join กับ dimension ไม่ติด
    แล้วหายไปจาก warehouse แบบเงียบ ๆ
    """
    created = db.execute(
        """
        INSERT INTO dw.dim_device (
            device_code, device_name, station_sk, dma_sk, area_sk, criticality,
            vib_warn_mms, vib_alarm_mms,
            valid_from, valid_to, is_current, row_hash)
        SELECT DISTINCT ON (s.device_code)
               s.device_code,
               s.device_code || ' (ลงทะเบียนอัตโนมัติ)',
               st.station_sk,
               d.dma_sk,
               COALESCE(a.area_sk, (SELECT min(area_sk) FROM dw.dim_service_area)),
               'C',
               -- ยังไม่รู้กำลังพิกัดของเครื่องที่เพิ่งเห็น จึงได้เกณฑ์ของ
               -- Category 2 ≤ 200 kW ไปก่อน แก้ได้เมื่อ asset master ส่งข้อมูลมา
               dw.iso10816_7_vib_warn_mms('C', NULL),
               dw.iso10816_7_vib_alarm_mms('C', NULL),
               now(), 'infinity', TRUE,
               'auto-' || s.device_code
          FROM stg.pump_telemetry s
          LEFT JOIN dw.dim_station st      ON st.station_code = s.station_code
          LEFT JOIN dw.dim_dma d           ON d.dma_code      = s.dma_code
          LEFT JOIN dw.dim_service_area a  ON a.area_code     = s.area_code
         WHERE s.event_ts > now() - INTERVAL '10 minutes'
           AND NOT EXISTS (
                 SELECT 1 FROM dw.dim_device dd
                  WHERE dd.device_code = s.device_code AND dd.is_current)
           AND EXISTS (SELECT 1 FROM dw.dim_service_area)
         ORDER BY s.device_code, s.event_ts DESC
        """
    )
    if created:
        ctx.add_metric("auto_registered_devices", created)
        log.warning("ลงทะเบียนเครื่องสูบอัตโนมัติ %d เครื่อง เพราะไม่พบใน asset master", created)


# ===========================================================================
# ข้อมูลหลักที่ผู้กรอกเองผ่าน form ใน Node-RED
# ===========================================================================
#
# form เขียนคำขอลง raw.manual_master แล้วจบหน้าที่
# การตรวจกฎทั้งหมดอยู่ที่นี่ เพราะเป็นกฎของ warehouse ไม่ใช่กฎของหน้าจอ
# ผลการนำไปใช้เขียนกลับไปที่ ops.manual_master_result ให้ form แสดงให้ผู้กรอกเห็น
#
# ลำดับสำคัญ: ต้องรันหลัง feed `asset/master` เสมอ
# ค่าที่ผู้กรอกจึงทับค่าที่ feed ส่งมา ซึ่งเป็นพฤติกรรมที่ถูก
# เพราะผู้กรอกมือมักกรอกเพื่อ "แก้" สิ่งที่ feed ส่งมาผิด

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
