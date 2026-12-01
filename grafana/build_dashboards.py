#!/usr/bin/env python3
"""สร้างไฟล์ dashboard JSON ของ Grafana สำหรับระบบประปา

เขียนเป็น generator แทนการแก้ JSON ด้วยมือ เพราะ panel JSON ของ Grafana ยาวและซ้ำมาก
แก้ที่นี่แล้วรัน `make dashboards` เพื่อ regenerate ทั้งชุด

ทุก panel อ่านจาก schema `mart` เท่านั้น ไม่มี business logic อยู่ใน panel
"""

from __future__ import annotations

import json
import pathlib

DS = {"type": "grafana-postgresql-datasource", "uid": "timescaledb"}
OUT = pathlib.Path(__file__).parent / "dashboards"


# --------------------------------------------------------------- ตัวช่วย panel

def target(sql: str, fmt: str = "table", ref: str = "A") -> dict:
    return {
        "refId": ref,
        "datasource": DS,
        "format": fmt,
        "rawQuery": True,
        "rawSql": sql.strip(),
        "editorMode": "code",
        "sql": {"columns": [], "groupBy": [], "limit": 50},
    }


def grid(x: int, y: int, w: int, h: int) -> dict:
    return {"x": x, "y": y, "w": w, "h": h}


def stat(title, sql, gp, unit=None, thresholds=None, decimals=0,
         color_mode="background", text_mode="auto"):
    steps = thresholds or [{"color": "blue", "value": None}]
    return {
        "type": "stat", "title": title, "datasource": DS, "gridPos": gp,
        "targets": [target(sql)],
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": color_mode, "graphMode": "none", "justifyMode": "auto",
            "textMode": text_mode, "orientation": "auto",
            "showPercentChange": False, "wideLayout": True,
        },
        "fieldConfig": {
            "defaults": {
                "unit": unit, "decimals": decimals, "mappings": [],
                "thresholds": {"mode": "absolute", "steps": steps},
            },
            "overrides": [],
        },
    }


def timeseries(title, sql, gp, unit=None, fill=8, stack=False,
               legend_calcs=("mean", "max", "lastNotNull"), thresholds=None):
    field_defaults = {
        "unit": unit,
        "custom": {
            "drawStyle": "line", "lineInterpolation": "smooth", "lineWidth": 2,
            "fillOpacity": fill, "showPoints": "never", "spanNulls": 120000,
            "stacking": {"mode": "normal" if stack else "none", "group": "A"},
            "axisPlacement": "auto", "gradientMode": "opacity",
        },
        "mappings": [],
        "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}]},
    }
    if thresholds:
        field_defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
        field_defaults["custom"]["thresholdsStyle"] = {"mode": "dashed"}
    return {
        "type": "timeseries", "title": title, "datasource": DS, "gridPos": gp,
        "targets": [target(sql, fmt="time_series")],
        "options": {
            "legend": {"displayMode": "table", "placement": "bottom",
                       "showLegend": True, "calcs": list(legend_calcs)},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "fieldConfig": {"defaults": field_defaults, "overrides": []},
    }


def table(title, sql, gp, overrides=None, paginate=False):
    return {
        "type": "table", "title": title, "datasource": DS, "gridPos": gp,
        "targets": [target(sql)],
        "options": {
            "showHeader": True, "cellHeight": "sm",
            "footer": {"show": False, "reducer": ["sum"], "countRows": False, "fields": ""},
            "sortBy": [],
            **({"enablePagination": True} if paginate else {}),
        },
        "fieldConfig": {
            "defaults": {
                "custom": {"align": "auto", "cellOptions": {"type": "auto"}, "filterable": True},
                "mappings": [],
                "thresholds": {"mode": "absolute", "steps": [{"color": "text", "value": None}]},
            },
            "overrides": overrides or [],
        },
    }


def barchart(title, sql, gp, unit=None, stack=False):
    return {
        "type": "barchart", "title": title, "datasource": DS, "gridPos": gp,
        "targets": [target(sql)],
        "options": {
            "orientation": "auto", "xTickLabelRotation": -30,
            "stacking": "normal" if stack else "none",
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "fieldConfig": {
            "defaults": {"unit": unit, "custom": {"lineWidth": 1, "fillOpacity": 80},
                         "mappings": [],
                         "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}]}},
            "overrides": [],
        },
    }


def gauge(title, sql, gp, unit="percent", steps=None, maximum=100, minimum=0, decimals=1):
    return {
        "type": "gauge", "title": title, "datasource": DS, "gridPos": gp,
        "targets": [target(sql)],
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "showThresholdLabels": False, "showThresholdMarkers": True},
        "fieldConfig": {
            "defaults": {
                "unit": unit, "min": minimum, "max": maximum, "decimals": decimals, "mappings": [],
                "thresholds": {"mode": "absolute", "steps": steps or [
                    {"color": "red", "value": None},
                    {"color": "orange", "value": 50},
                    {"color": "yellow", "value": 70},
                    {"color": "green", "value": 85},
                ]},
            },
            "overrides": [],
        },
    }


def piechart(title, sql, gp):
    return {
        "type": "piechart", "title": title, "datasource": DS, "gridPos": gp,
        "targets": [target(sql)],
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": True},
            "pieType": "donut", "displayLabels": ["name", "percent"],
            "legend": {"displayMode": "list", "placement": "right", "showLegend": True},
            "tooltip": {"mode": "single", "sort": "none"},
        },
        "fieldConfig": {"defaults": {"mappings": [],
                                     "thresholds": {"mode": "absolute",
                                                    "steps": [{"color": "green", "value": None}]}},
                        "overrides": []},
    }


def color_override(field: str, steps: list[dict], unit=None, decimals=None):
    props = [{"id": "thresholds", "value": {"mode": "absolute", "steps": steps}},
             {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "gradient"}}]
    if unit:
        props.append({"id": "unit", "value": unit})
    if decimals is not None:
        props.append({"id": "decimals", "value": decimals})
    return {"matcher": {"id": "byName", "options": field}, "properties": props}


def mapping_override(field: str, mappings: list[dict]):
    return {
        "matcher": {"id": "byName", "options": field},
        "properties": [
            {"id": "mappings", "value": mappings},
            {"id": "custom.cellOptions", "value": {"type": "color-text"}},
        ],
    }


def dashboard(uid, title, description, panels, refresh="5s", time_from="now-1h",
              tags=None, templating=None):
    return {
        "uid": uid, "title": title, "description": description,
        "tags": tags or ["water", "etl"],
        "timezone": "Asia/Bangkok", "editable": True, "graphTooltip": 1,
        "refresh": refresh, "schemaVersion": 39, "version": 1, "weekStart": "monday",
        "time": {"from": time_from, "to": "now"},
        "timepicker": {"refresh_intervals": ["2s", "5s", "10s", "30s", "1m", "5m", "15m"]},
        "templating": {"list": templating or []},
        "annotations": {"list": []},
        "panels": panels,
    }


# ------------------------------------------------------------------ ตัวแปร

AREA_VAR = {
    "name": "area", "label": "เขตจ่ายน้ำ", "type": "query", "datasource": DS,
    "query": "SELECT area_code FROM dw.dim_service_area ORDER BY 1",
    "refresh": 1, "includeAll": True, "multi": True,
    "current": {"text": "All", "value": "$__all"}, "options": [], "sort": 1,
}

DMA_VAR = {
    "name": "dma", "label": "DMA", "type": "query", "datasource": DS,
    "query": ("SELECT d.dma_code FROM dw.dim_dma d "
              "JOIN dw.dim_service_area a ON a.area_sk = d.area_sk "
              "WHERE a.area_code IN ($area) ORDER BY 1"),
    "refresh": 1, "includeAll": True, "multi": True,
    "current": {"text": "All", "value": "$__all"}, "options": [], "sort": 1,
}

DEVICE_VAR = {
    "name": "device", "label": "เครื่องสูบ", "type": "query", "datasource": DS,
    "query": ("SELECT d.device_code FROM dw.dim_device d "
              "JOIN dw.dim_service_area a ON a.area_sk = d.area_sk "
              "WHERE d.is_current AND a.area_code IN ($area) ORDER BY 1"),
    "refresh": 1, "includeAll": True, "multi": True,
    "current": {"text": "All", "value": "$__all"}, "options": [], "sort": 1,
}

# ------------------------------------------------------------------ แถบสี

HEALTH_STEPS = [
    {"color": "red", "value": None}, {"color": "orange", "value": 40},
    {"color": "yellow", "value": 60}, {"color": "green", "value": 80},
]
COMPLIANCE_STEPS = [
    {"color": "red", "value": None}, {"color": "orange", "value": 80},
    {"color": "yellow", "value": 95}, {"color": "green", "value": 99},
]
# NRW ยิ่งน้อยยิ่งดี จึงไล่สีกลับทาง
NRW_STEPS = [
    {"color": "green", "value": None}, {"color": "yellow", "value": 15},
    {"color": "orange", "value": 25}, {"color": "red", "value": 35},
]
# ILI ตามแนวทาง World Bank: ต่ำกว่า 2 ดีมาก เกิน 8 แย่
ILI_STEPS = [
    {"color": "green", "value": None}, {"color": "yellow", "value": 2},
    {"color": "orange", "value": 4}, {"color": "red", "value": 8},
]
ZERO_IS_GOOD = [
    {"color": "green", "value": None}, {"color": "orange", "value": 1},
    {"color": "red", "value": 3},
]

SEVERITY_MAP = [{
    "type": "value",
    "options": {
        "CRITICAL": {"color": "red", "index": 0, "text": "วิกฤต"},
        "WARNING": {"color": "orange", "index": 1, "text": "เตือน"},
        "INFO": {"color": "blue", "index": 2, "text": "แจ้งทราบ"},
        "NONE": {"color": "green", "index": 3, "text": "ปกติ"},
    },
}]
COMM_MAP = [{
    "type": "value",
    "options": {
        "LIVE": {"color": "green", "index": 0, "text": "LIVE"},
        "STALE": {"color": "orange", "index": 1, "text": "ข้อมูลเก่า"},
        "OFFLINE": {"color": "red", "index": 2, "text": "ขาดการสื่อสาร"},
    },
}]
BAND_MAP = [{
    "type": "value",
    "options": {
        "CRITICAL": {"color": "red", "index": 0, "text": "วิกฤต"},
        "HIGH": {"color": "orange", "index": 1, "text": "สูง"},
        "MEDIUM": {"color": "yellow", "index": 2, "text": "กลาง"},
        "LOW": {"color": "green", "index": 3, "text": "ต่ำ"},
        "POOR": {"color": "orange", "index": 4, "text": "ต้องปรับปรุง"},
        "ACCEPTABLE": {"color": "yellow", "index": 5, "text": "พอใช้"},
        "GOOD": {"color": "green", "index": 6, "text": "ดี"},
        "EXCELLENT": {"color": "green", "index": 7, "text": "ดีมาก"},
        "MARGINAL": {"color": "orange", "index": 8, "text": "เริ่มมีปัญหา"},
        "COMPLIANT": {"color": "green", "index": 9, "text": "ผ่านเกณฑ์"},
        "MINOR_DEVIATION": {"color": "yellow", "index": 10, "text": "เบี่ยงเบนเล็กน้อย"},
        "NON_COMPLIANT": {"color": "orange", "index": 11, "text": "ไม่ผ่านเกณฑ์"},
        "NO_DATA": {"color": "text", "index": 12, "text": "ไม่มีข้อมูล"},
        "NONE": {"color": "green", "index": 13, "text": "ปกติ"},
    },
}]


# ========================================================= dashboard 01

def network_ops():
    panels = [
        stat("DMA ที่ส่งข้อมูลอยู่", """
SELECT sum(dma_live) AS n FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(0, 0, 3, 4), thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}]),
        stat("DMA แรงดันต่ำกว่าเกณฑ์", """
SELECT sum(dma_low_pressure) AS n FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(3, 0, 3, 4), thresholds=ZERO_IS_GOOD),
        stat("DMA คุณภาพน้ำไม่ผ่าน", """
SELECT sum(dma_quality_issue) AS n FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(6, 0, 3, 4), thresholds=ZERO_IS_GOOD),
        stat("ถังน้ำระดับต่ำ", """
SELECT sum(dma_reservoir_low) AS n FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(9, 0, 3, 4), thresholds=ZERO_IS_GOOD),
        stat("น้ำเข้าระบบรวม", """
SELECT sum(total_inflow_m3h) AS v FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(12, 0, 3, 4), decimals=0, color_mode="value"),
        stat("เครื่องสูบที่เดินอยู่", """
SELECT sum(pumps_running) || ' / ' || sum(pumps_total) AS v
  FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(15, 0, 3, 4), color_mode="value"),
        stat("กำลังไฟรวม", """
SELECT sum(total_power_kw) AS v FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(18, 0, 3, 4), unit="kwatt", decimals=1, color_mode="value"),
        stat("ผู้ใช้น้ำในพื้นที่", """
SELECT sum(connections) AS v FROM mart.v_area_live_kpi WHERE area_code IN ($area)
""", grid(21, 0, 3, 4), color_mode="value"),

        table("สถานะ DMAแบบเรียลไทม์", """
SELECT dma_code                              AS "DMA",
       dma_name                               AS "ชื่อ DMA",
       comm_state                             AS "การสื่อสาร",
       connection_count                       AS "ผู้ใช้น้ำ (ราย)",
       round(inlet_flow_m3h::numeric, 1)      AS "น้ำเข้า DMA m³/h",
       round(zone_pressure_bar::numeric, 2)   AS "แรงดัน bar",
       service_min_pressure_bar               AS "เกณฑ์ขั้นต่ำ bar",
       round(pressure_margin_bar::numeric, 2) AS "ส่วนเหลือ bar",
       round(reservoir_pct_full::numeric, 0)  AS "ถังน้ำ %",
       round(reservoir_hours_of_storage::numeric, 1) AS "สำรองได้ (ชม.)",
       round(chlorine_mg_l::numeric, 2)       AS "คลอรีน mg/L",
       round(turbidity_ntu::numeric, 2)       AS "ความขุ่น NTU",
       round(ph::numeric, 2)                  AS "pH",
       pumps_running || '/' || pumps_total    AS "เครื่องสูบ",
       round(last_nrw_pct::numeric, 1)        AS "NRW % (ล่าสุด)",
       round(last_ili::numeric, 2)            AS "ILI"
  FROM mart.v_dma_live
 WHERE area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY COALESCE(pressure_margin_bar, 99)
""", grid(0, 4, 24, 7), overrides=[
            mapping_override("การสื่อสาร", COMM_MAP),
            color_override("ส่วนเหลือ bar", [{"color": "red", "value": None},
                                              {"color": "orange", "value": 0},
                                              {"color": "yellow", "value": 0.3},
                                              {"color": "green", "value": 0.8}], decimals=2),
            color_override("ถังน้ำ %", [{"color": "red", "value": None},
                                        {"color": "orange", "value": 20},
                                        {"color": "yellow", "value": 40},
                                        {"color": "green", "value": 60}], unit="percent"),
            color_override("คลอรีน mg/L", [{"color": "red", "value": None},
                                            {"color": "green", "value": 0.2},
                                            {"color": "orange", "value": 1.0}], decimals=2),
            color_override("ความขุ่น NTU", [{"color": "green", "value": None},
                                             {"color": "yellow", "value": 1},
                                             {"color": "red", "value": 4}], decimals=2),
            color_override("NRW % (ล่าสุด)", NRW_STEPS, unit="percent", decimals=1),
            color_override("ILI", ILI_STEPS, decimals=2),
        ]),

        timeseries("น้ำเข้า DMA รายนาที", """
SELECT event_ts AS time, dma_code AS metric, avg_flow_m3h AS value
  FROM mart.v_dma_trend_1m
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY 1
""", grid(0, 11, 12, 8)),
        timeseries("แรงดันใน DMA รายนาที", """
SELECT event_ts AS time, dma_code AS metric, avg_pressure_bar AS value
  FROM mart.v_dma_trend_1m
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY 1
""", grid(12, 11, 12, 8), fill=0,
            thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1.0}]),

        timeseries("ระดับน้ำในถังเก็บน้ำใส", """
SELECT r.event_ts AS time, s.station_code AS metric, r.pct_full AS value
  FROM dw.fact_reservoir r
  JOIN dw.dim_station s      ON s.station_sk = r.station_sk
  JOIN dw.dim_service_area a ON a.area_sk    = r.area_sk
  LEFT JOIN dw.dim_dma d     ON d.dma_sk     = r.dma_sk
 WHERE $__timeFilter(r.event_ts) AND a.area_code IN ($area)
   AND (d.dma_code IN ($dma) OR d.dma_code IS NULL)
 ORDER BY 1
""", grid(0, 19, 12, 7), unit="percent"),
        timeseries("แรงดันผ่านเกณฑ์บริการ (%) รายนาที", """
SELECT event_ts AS time, dma_code AS metric, pressure_ok_pct AS value
  FROM mart.v_dma_trend_1m
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY 1
""", grid(12, 19, 12, 7), unit="percent"),

        table("alarm ที่ยังไม่เคลียร์", """
SELECT started_at                       AS "เริ่มเมื่อ",
       asset_kind                       AS "ชนิดสินทรัพย์",
       asset_code                       AS "รหัส",
       dma_code                         AS "DMA",
       severity                         AS "ระดับ",
       alarm_name                       AS "alarm",
       category                         AS "หมวด",
       round(open_minutes::numeric, 1)  AS "ค้างมา (นาที)",
       connections_affected             AS "ผู้ใช้ที่กระทบ",
       recommended_action               AS "สิ่งที่ควรทำ"
  FROM mart.v_alarm_active
 WHERE area_code IN ($area)
 ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 ELSE 2 END, started_at
""", grid(0, 26, 14, 9), overrides=[
            mapping_override("ระดับ", SEVERITY_MAP),
            color_override("ค้างมา (นาที)", [{"color": "green", "value": None},
                                              {"color": "yellow", "value": 5},
                                              {"color": "red", "value": 20}], decimals=1),
            color_override("ผู้ใช้ที่กระทบ", [{"color": "green", "value": None},
                                               {"color": "yellow", "value": 1},
                                               {"color": "red", "value": 1000}]),
        ]),
        table("ความผิดปกติที่ตรวจพบล่าสุด", """
SELECT event_ts                                  AS "เวลา",
       asset_kind                                 AS "ชนิด",
       asset_code                                 AS "รหัส",
       array_to_string(anomaly_reasons, ', ')     AS "สาเหตุที่ตรวจพบ",
       round(metric_1::numeric, 2)                AS "ค่า 1",
       round(metric_2::numeric, 2)                AS "ค่า 2",
       round(health_index::numeric, 1)            AS "health"
  FROM mart.v_anomaly_recent
 WHERE area_code IN ($area)
 LIMIT 300
""", grid(14, 26, 10, 9), overrides=[color_override("health", HEALTH_STEPS, decimals=1)]),
    ]
    return dashboard(
        "water-network-ops",
        "01 · ศูนย์ควบคุมเครือข่ายน้ำ (เรียลไทม์)",
        "สถานะ DMA แรงดันบริการ ระดับน้ำในถัง และคุณภาพน้ำแบบสด "
        "อ่านจาก mart.v_dma_live และ continuous aggregate รายนาที",
        panels, refresh="5s", time_from="now-30m",
        templating=[AREA_VAR, DMA_VAR],
    )


# ========================================================= dashboard 02

def nrw_dashboard():
    panels = [
        gauge("NRW วันนี้ (เฉลี่ยทุก DMA)", """
SELECT avg(nrw_pct) AS v FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(0, 0, 4, 5), steps=NRW_STEPS, maximum=50),
        gauge("ILI เฉลี่ย", """
SELECT avg(ili) AS v FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(4, 0, 4, 5), unit="none", steps=ILI_STEPS, maximum=12, decimals=2),
        stat("น้ำสูญเสียทางกายภาพวันนี้", """
SELECT sum(real_loss_m3) AS v FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(8, 0, 4, 5), decimals=0, color_mode="value"),
        stat("มูลค่ารายได้ที่หายไปวันนี้ (บาท)", """
SELECT sum(water_value_lost_thb) AS v FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(12, 0, 4, 5), decimals=0,
             thresholds=[{"color": "green", "value": None},
                         {"color": "yellow", "value": 1000},
                         {"color": "red", "value": 5000}]),
        stat("ต้นทุนที่จ่ายไปกับน้ำสูญเสีย (บาท)", """
SELECT sum(total_loss_cost_thb) AS v FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(16, 0, 4, 5), decimals=0,
             thresholds=[{"color": "green", "value": None},
                         {"color": "yellow", "value": 1000},
                         {"color": "red", "value": 5000}]),
        stat("ค่าไฟที่ใช้สูบน้ำที่รั่วทิ้ง (kWh)", """
SELECT sum(energy_lost_kwh) AS v FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(20, 0, 4, 5), unit="kwatth", decimals=1, color_mode="value"),

        table("water balance รายวันต่อ DMA (ตามโครงสร้าง IWA)", """
SELECT full_date                                AS "วันที่",
       dma_code                                  AS "DMA",
       customer_profile                          AS "ประเภทผู้ใช้น้ำ",
       connection_count                          AS "ผู้ใช้ (ราย)",
       round(system_input_m3::numeric, 1)        AS "น้ำเข้า DMA m³",
       round(billed_m3::numeric, 1)              AS "น้ำจำหน่าย m³",
       round(unbilled_authorized_m3::numeric, 1) AS "ใช้ถูกต้องแต่ไม่เก็บเงิน m³",
       round(apparent_loss_m3::numeric, 1)       AS "น้ำสูญเสียทางธุรกิจ m³",
       round(real_loss_m3::numeric, 1)           AS "น้ำสูญเสียทางกายภาพ m³",
       round(nrw_pct::numeric, 1)                AS "NRW %",
       nrw_target_pct                            AS "เป้า %",
       round(vs_target_pp::numeric, 1)           AS "ห่างเป้า (pp)",
       round(ili::numeric, 2)                    AS "ILI",
       round(real_loss_l_conn_day::numeric, 1)   AS "ลิตร/ราย/วัน",
       round(real_loss_m3_km_day::numeric, 2)    AS "m³/กม./วัน",
       round(mnf_m3h::numeric, 2)                AS "MNF m³/h",
       round(net_night_flow_m3h::numeric, 2)     AS "น้ำรั่วกลางคืน m³/h",
       round(specific_energy_kwh_m3::numeric, 3) AS "kWh/m³",
       performance_band                          AS "ระดับ"
  FROM mart.nrw_daily
 WHERE area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY full_date DESC, nrw_pct DESC
""", grid(0, 5, 24, 9), overrides=[
            mapping_override("ระดับ", BAND_MAP),
            color_override("NRW %", NRW_STEPS, unit="percent", decimals=1),
            color_override("ILI", ILI_STEPS, decimals=2),
            color_override("ห่างเป้า (pp)", [{"color": "green", "value": None},
                                              {"color": "yellow", "value": 0},
                                              {"color": "red", "value": 5}], decimals=1),
        ]),

        barchart("องค์ประกอบ water balance ของแต่ละ DMA (วันนี้)", """
SELECT dma_code                        AS "DMA",
       billed_m3                        AS "น้ำจำหน่าย",
       unbilled_authorized_m3           AS "ใช้ถูกต้องแต่ไม่เก็บเงิน",
       apparent_loss_m3                 AS "น้ำสูญเสียทางธุรกิจ",
       real_loss_m3                     AS "น้ำสูญเสียทางกายภาพ"
  FROM mart.nrw_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY dma_code
""", grid(0, 14, 12, 8), stack=True),
        timeseries("แนวโน้ม NRW รายวันต่อ DMA", """
SELECT full_date::timestamptz AS time, dma_code AS metric, nrw_pct AS value
  FROM mart.nrw_daily
 WHERE $__timeFilter(full_date::timestamptz) AND area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY 1
""", grid(12, 14, 12, 8), unit="percent"),

        timeseries("น้ำไหลกลางคืนสุทธิ (ตัวชี้น้ำรั่วในเส้นท่อ)", """
SELECT event_ts AS time, dma_code AS metric, net_night_flow_m3h AS value
  FROM mart.v_dma_trend_1h
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY 1
""", grid(0, 22, 12, 8)),
        table("DMA ที่ควรส่งทีมสำรวจหาท่อรั่วก่อน", """
SELECT dma_code                                AS "DMA",
       dma_name                                 AS "ชื่อ DMA",
       priority_band                            AS "ความเร่งด่วน",
       round(priority_score::numeric, 1)        AS "คะแนน",
       round(nrw_pct::numeric, 1)               AS "NRW %",
       round(ili::numeric, 2)                   AS "ILI",
       round(real_loss_m3_day::numeric, 1)      AS "น้ำรั่ว m³/วัน",
       round(real_loss_l_conn_day::numeric, 1)  AS "ลิตร/ราย/วัน",
       round(net_night_flow_m3h::numeric, 2)    AS "น้ำรั่วกลางคืน m³/h",
       round(mnf_slope_m3h_day::numeric, 3)     AS "แนวโน้ม/วัน",
       burst_suspected                          AS "สงสัยท่อแตก",
       open_leak_wo_count                       AS "ใบสั่งงานเปิด",
       days_since_last_repair                   AS "วันจากการซ่อมล่าสุด",
       round(recoverable_m3_day::numeric, 1)    AS "กู้คืนได้ m³/วัน",
       round(recoverable_thb_year::numeric, 0)  AS "คุ้มค่า บาท/ปี",
       recommended_action                       AS "ข้อเสนอแนะ"
  FROM mart.leakage_candidates
 WHERE area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY priority_score DESC
""", grid(12, 22, 12, 8), overrides=[
            mapping_override("ความเร่งด่วน", BAND_MAP),
            color_override("คะแนน", [{"color": "green", "value": None},
                                      {"color": "yellow", "value": 30},
                                      {"color": "orange", "value": 50},
                                      {"color": "red", "value": 70}], decimals=1),
            color_override("ILI", ILI_STEPS, decimals=2),
            color_override("คุ้มค่า บาท/ปี", [{"color": "text", "value": None},
                                               {"color": "yellow", "value": 100000},
                                               {"color": "green", "value": 500000}]),
        ]),

        table("ผู้ใช้น้ำที่น่าจะมีท่อรั่วในบ้าน (จากมาตร AMI)", """
SELECT meter_code                                      AS "มาตร",
       dma_code                                         AS "DMA",
       customer_type                                    AS "ประเภท",
       meter_size_mm                                    AS "ขนาด mm",
       issue_band                                       AS "ระดับ",
       issue_code                                        AS "ปัญหา",
       round(min_night_flow_lph::numeric, 1)            AS "น้ำไหลกลางคืน L/h",
       round(estimated_leak_m3_day::numeric, 3)         AS "รั่วประมาณ m³/วัน",
       round(estimated_bill_impact_thb_month::numeric, 0) AS "ค่าน้ำที่เพิ่ม บาท/เดือน",
       continuous_flow_hours                            AS "ชม.ไหลต่อเนื่อง",
       zero_hours                                       AS "ชม.ไม่ไหล",
       reverse_flow_hours                               AS "ชม.ไหลย้อน",
       round(avg_m3_day::numeric, 2)                    AS "ใช้เฉลี่ย m³/วัน",
       round(battery_pct::numeric, 0)                   AS "แบต %",
       recommended_action                               AS "สิ่งที่ควรทำ"
  FROM mart.customer_meter_insight
 WHERE area_code IN ($area) AND dma_code IN ($dma) AND issue_code <> 'OK'
 ORDER BY CASE issue_band WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 ELSE 2 END,
          estimated_leak_m3_day DESC NULLS LAST
""", grid(0, 30, 24, 9), paginate=True, overrides=[
            mapping_override("ระดับ", BAND_MAP),
            color_override("น้ำไหลกลางคืน L/h", [{"color": "green", "value": None},
                                                  {"color": "yellow", "value": 2},
                                                  {"color": "red", "value": 8}], decimals=1),
        ]),
    ]
    return dashboard(
        "water-nrw",
        "02 · น้ำสูญเสียและ water balance (NRW)",
        "mart.nrw_daily คำนวณตามโครงสร้าง water balance ของ IWA รวมถึง UARL, ILI "
        "และ Minimum Night Flow ส่วนการจัดอันดับ DMA ที่ควรสำรวจคำนวณด้วย Python "
        "(etl/etl/jobs/mart/insights/)",
        panels, refresh="1m", time_from="now-14d",
        tags=["water", "etl", "nrw"],
        templating=[AREA_VAR, DMA_VAR],
    )


# ========================================================= dashboard 03

def quality_service():
    panels = [
        gauge("คุณภาพน้ำผ่านเกณฑ์วันนี้", """
SELECT avg(overall_compliance_pct) AS v FROM mart.water_quality_daily
 WHERE full_date = current_date AND area_code IN ($area) AND (dma_code IN ($dma) OR dma_code IS NULL)
""", grid(0, 0, 4, 5), steps=COMPLIANCE_STEPS),
        gauge("แรงดันผ่านเกณฑ์วันนี้", """
SELECT avg(pressure_compliance_pct) AS v FROM mart.service_level_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(4, 0, 4, 5), steps=COMPLIANCE_STEPS),
        gauge("ความต่อเนื่องของการจ่ายน้ำวันนี้", """
SELECT avg(continuity_pct) AS v FROM mart.service_level_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(8, 0, 4, 5), steps=COMPLIANCE_STEPS),
        stat("คลอรีนต่ำสุดในเครือข่าย", """
SELECT min(min_chlorine_mg_l) AS v FROM mart.water_quality_daily
 WHERE full_date = current_date AND area_code IN ($area)
""", grid(12, 0, 4, 5), decimals=2,
             thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 0.2}]),
        stat("ความขุ่นสูงสุดในเครือข่าย", """
SELECT max(max_turbidity_ntu) AS v FROM mart.water_quality_daily
 WHERE full_date = current_date AND area_code IN ($area)
""", grid(16, 0, 4, 5), decimals=2,
             thresholds=[{"color": "green", "value": None},
                         {"color": "yellow", "value": 1},
                         {"color": "red", "value": 4}]),
        stat("ชั่วโมง-ราย ที่น้ำไม่ไหลตามเกณฑ์", """
SELECT sum(connection_hours_lost) AS v FROM mart.service_level_daily
 WHERE full_date = current_date AND area_code IN ($area) AND dma_code IN ($dma)
""", grid(20, 0, 4, 5), decimals=0,
             thresholds=[{"color": "green", "value": None},
                         {"color": "yellow", "value": 100},
                         {"color": "red", "value": 1000}]),

        timeseries("คลอรีนคงเหลือตามจุดเก็บตัวอย่าง", """
SELECT event_ts AS time,
       point_code || ' (' || round(COALESCE(distance_from_station_km, 0)::numeric, 1) || ' กม.)' AS metric,
       avg_chlorine AS value
  FROM mart.v_quality_trend_1h
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND (dma_code IN ($dma) OR dma_code IS NULL)
 ORDER BY 1
""", grid(0, 5, 12, 8), fill=0,
            thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 0.2}]),
        timeseries("ความขุ่นตามจุดเก็บตัวอย่าง", """
SELECT event_ts AS time, point_code AS metric, max_turbidity AS value
  FROM mart.v_quality_trend_1h
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND (dma_code IN ($dma) OR dma_code IS NULL)
 ORDER BY 1
""", grid(12, 5, 12, 8), fill=0,
            thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 4}]),

        table("คุณภาพน้ำรายวันตามจุดเก็บตัวอย่าง", """
SELECT full_date                                 AS "วันที่",
       point_code                                 AS "จุดเก็บตัวอย่าง",
       point_type                                 AS "ตำแหน่ง",
       dma_code                                   AS "DMA",
       round(distance_from_station_km::numeric, 1) AS "ระยะจากสถานี กม.",
       sample_count                               AS "จำนวนตัวอย่าง",
       round(avg_chlorine_mg_l::numeric, 2)       AS "คลอรีนเฉลี่ย",
       round(min_chlorine_mg_l::numeric, 2)       AS "คลอรีนต่ำสุด",
       round(avg_turbidity_ntu::numeric, 2)       AS "ความขุ่นเฉลี่ย",
       round(max_turbidity_ntu::numeric, 2)       AS "ความขุ่นสูงสุด",
       round(avg_ph::numeric, 2)                  AS "pH เฉลี่ย",
       round(avg_conductivity_us_cm::numeric, 0)  AS "conductivity",
       round(chlorine_compliance_pct::numeric, 1) AS "คลอรีนผ่าน %",
       round(turbidity_compliance_pct::numeric, 1) AS "ความขุ่นผ่าน %",
       round(overall_compliance_pct::numeric, 1)  AS "ผ่านรวม %",
       violation_count                            AS "ครั้งที่ไม่ผ่าน",
       worst_violation                            AS "ปัญหาหลัก",
       compliance_band                            AS "ระดับ"
  FROM mart.water_quality_daily
 WHERE area_code IN ($area) AND (dma_code IN ($dma) OR dma_code IS NULL)
 ORDER BY full_date DESC, overall_compliance_pct
""", grid(0, 13, 24, 9), overrides=[
            mapping_override("ระดับ", BAND_MAP),
            color_override("คลอรีนต่ำสุด", [{"color": "red", "value": None},
                                             {"color": "green", "value": 0.2}], decimals=2),
            color_override("ความขุ่นสูงสุด", [{"color": "green", "value": None},
                                               {"color": "yellow", "value": 1},
                                               {"color": "red", "value": 4}], decimals=2),
            color_override("ผ่านรวม %", COMPLIANCE_STEPS, unit="percent", decimals=1),
        ]),

        table("ระดับบริการรายวันต่อ DMA", """
SELECT full_date                                      AS "วันที่",
       dma_code                                        AS "DMA",
       connection_count                                AS "ผู้ใช้ (ราย)",
       round(pressure_compliance_pct::numeric, 1)     AS "แรงดันผ่าน %",
       round(avg_pressure_bar::numeric, 2)            AS "แรงดันเฉลี่ย bar",
       round(min_pressure_bar::numeric, 2)            AS "แรงดันต่ำสุด bar",
       service_min_pressure_bar                        AS "เกณฑ์ bar",
       round(low_pressure_minutes::numeric, 0)        AS "นาทีที่แรงดันต่ำ",
       supply_hours                                    AS "ชม.จ่ายน้ำได้",
       round(continuity_pct::numeric, 1)              AS "ต่อเนื่อง %",
       interruption_count                              AS "ครั้งที่กระทบบริการ",
       round(connection_hours_lost::numeric, 0)       AS "ชม.-ราย ที่เสียไป",
       round(reservoir_min_pct_full::numeric, 0)      AS "ถังน้ำต่ำสุด %",
       round(reservoir_min_hours_storage::numeric, 1) AS "สำรองต่ำสุด ชม.",
       service_band                                    AS "ระดับ"
  FROM mart.service_level_daily
 WHERE area_code IN ($area) AND dma_code IN ($dma)
 ORDER BY full_date DESC, pressure_compliance_pct
""", grid(0, 22, 24, 9), overrides=[
            mapping_override("ระดับ", BAND_MAP),
            color_override("แรงดันผ่าน %", COMPLIANCE_STEPS, unit="percent", decimals=1),
            color_override("ต่อเนื่อง %", COMPLIANCE_STEPS, unit="percent", decimals=1),
            color_override("ถังน้ำต่ำสุด %", [{"color": "red", "value": None},
                                               {"color": "orange", "value": 20},
                                               {"color": "green", "value": 40}], unit="percent"),
        ]),
    ]
    return dashboard(
        "water-quality-service",
        "03 · คุณภาพน้ำและระดับบริการ",
        "เทียบเกณฑ์น้ำประปาดื่มได้จาก dw.ref_quality_limit และวัดระดับบริการ "
        "ทั้งแรงดัน ความต่อเนื่อง และชั่วโมง-รายที่ผู้ใช้น้ำเดือดร้อน",
        panels, refresh="1m", time_from="now-2d",
        tags=["water", "etl", "quality"],
        templating=[AREA_VAR, DMA_VAR],
    )


# ========================================================= dashboard 04

def asset_energy():
    panels = [
        stat("เครื่องสูบความเสี่ยงวิกฤต", """
SELECT count(*) AS n FROM mart.maintenance_priority
 WHERE risk_band = 'CRITICAL' AND area_code IN ($area)
""", grid(0, 0, 4, 4), thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}]),
        stat("ความเสี่ยงสูง", """
SELECT count(*) AS n FROM mart.maintenance_priority
 WHERE risk_band = 'HIGH' AND area_code IN ($area)
""", grid(4, 0, 4, 4), thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
        stat("ถึงเกณฑ์ซ่อมภายใน 7 วัน", """
SELECT count(*) AS n FROM mart.maintenance_priority
 WHERE days_to_threshold IS NOT NULL AND days_to_threshold <= 7 AND area_code IN ($area)
""", grid(8, 0, 4, 4), thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
        stat("พลังงานวันนี้ (kWh)", """
SELECT sum(energy_kwh) AS v FROM mart.energy_performance_daily
 WHERE full_date = current_date AND area_code IN ($area)
""", grid(12, 0, 4, 4), unit="kwatth", decimals=0, color_mode="value"),
        stat("ค่าไฟวันนี้ (บาท)", """
SELECT sum(energy_cost_thb) AS v FROM mart.energy_performance_daily
 WHERE full_date = current_date AND area_code IN ($area)
""", grid(16, 0, 4, 4), decimals=0, color_mode="value"),
        stat("พลังงานที่ใช้เกินเกณฑ์ (บาท)", """
SELECT sum(excess_cost_thb) AS v FROM mart.energy_performance_daily
 WHERE full_date = current_date AND area_code IN ($area)
""", grid(20, 0, 4, 4), decimals=0,
             thresholds=[{"color": "green", "value": None},
                         {"color": "yellow", "value": 200},
                         {"color": "red", "value": 1000}]),

        table("ลำดับความสำคัญในการบำรุงรักษาเครื่องสูบ", """
SELECT device_code                              AS "เครื่องสูบ",
       station_code                              AS "สถานี",
       dma_code                                  AS "DMA",
       criticality                               AS "ความสำคัญ",
       risk_band                                 AS "ความเสี่ยง",
       round(risk_score::numeric, 1)             AS "คะแนนเสี่ยง",
       round(health_index::numeric, 1)           AS "health",
       round(health_slope_per_day::numeric, 2)   AS "health/วัน",
       days_to_threshold                         AS "วันถึงเกณฑ์",
       round(vib_slope_per_day::numeric, 3)      AS "สั่น/วัน",
       round(specific_energy_slope::numeric, 5)  AS "kWh/m³ ต่อวัน",
       alarms_7d                                 AS "alarm 7 วัน",
       round(downtime_minutes_7d::numeric, 0)    AS "หยุด 7 วัน (นาที)",
       round(runtime_hours::numeric, 0)          AS "ชม.เดินเครื่อง",
       connections_at_risk                       AS "ผู้ใช้ที่พึ่งพา",
       open_wo_count                             AS "WO เปิด",
       recommended_action                        AS "ข้อเสนอแนะ"
  FROM mart.maintenance_priority
 WHERE area_code IN ($area) AND device_code IN ($device)
 ORDER BY risk_score DESC
""", grid(0, 4, 24, 9), overrides=[
            mapping_override("ความเสี่ยง", BAND_MAP),
            color_override("คะแนนเสี่ยง", [{"color": "green", "value": None},
                                            {"color": "yellow", "value": 30},
                                            {"color": "orange", "value": 50},
                                            {"color": "red", "value": 70}], decimals=1),
            color_override("health", HEALTH_STEPS, decimals=1),
            color_override("วันถึงเกณฑ์", [{"color": "red", "value": None},
                                            {"color": "orange", "value": 3},
                                            {"color": "yellow", "value": 7},
                                            {"color": "green", "value": 21}], decimals=1),
        ]),

        table("สถานะเครื่องสูบแบบเรียลไทม์", """
SELECT device_code                              AS "เครื่องสูบ",
       station_code                              AS "สถานี",
       dma_code                                  AS "DMA",
       comm_state                                AS "การสื่อสาร",
       status                                    AS "สถานะ",
       severity                                  AS "ระดับ",
       alarm_name                                AS "alarm",
       round(health_index::numeric, 1)           AS "health",
       round(suction_bar::numeric, 2)            AS "ด้านดูด bar",
       round(discharge_bar::numeric, 2)          AS "ด้านจ่าย bar",
       round(flow_m3h::numeric, 1)               AS "flow m³/h",
       round(motor_temp_c::numeric, 1)           AS "อุณหภูมิ °C",
       round(vibration_mms::numeric, 2)          AS "สั่น mm/s",
       round(current_amp::numeric, 1)            AS "กระแส A",
       round(power_kw::numeric, 2)               AS "kW",
       round(efficiency_pct::numeric, 1)         AS "eff %",
       round(specific_energy_kwh_m3::numeric, 3) AS "kWh/m³"
  FROM mart.v_pump_live
 WHERE area_code IN ($area) AND device_code IN ($device)
 ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 ELSE 2 END,
          health_index NULLS FIRST
""", grid(0, 13, 24, 8), overrides=[
            mapping_override("การสื่อสาร", COMM_MAP),
            mapping_override("ระดับ", SEVERITY_MAP),
            color_override("health", HEALTH_STEPS, decimals=1),
            color_override("ด้านดูด bar", [{"color": "red", "value": None},
                                            {"color": "yellow", "value": 0.25},
                                            {"color": "green", "value": 0.4}], decimals=2),
            color_override("อุณหภูมิ °C", [{"color": "green", "value": None},
                                            {"color": "yellow", "value": 75},
                                            {"color": "red", "value": 90}], unit="celsius", decimals=1),
            color_override("สั่น mm/s", [{"color": "green", "value": None},
                                          {"color": "yellow", "value": 4.5},
                                          {"color": "red", "value": 7.1}], decimals=2),
        ]),

        timeseries("พลังงานจำเพาะต่อเครื่องสูบ (kWh/m³)", """
SELECT event_ts AS time, device_code AS metric, avg_specific_energy AS value
  FROM mart.v_pump_trend_1h
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND device_code IN ($device)
   AND avg_specific_energy IS NOT NULL
 ORDER BY 1
""", grid(0, 21, 8, 7)),
        timeseries("ความสั่นสะเทือนรายชั่วโมง", """
SELECT event_ts AS time, device_code AS metric, max_vib_mms AS value
  FROM mart.v_pump_trend_1h
 WHERE $__timeFilter(event_ts) AND area_code IN ($area) AND device_code IN ($device)
 ORDER BY 1
""", grid(8, 21, 8, 7), fill=0,
            thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 7.1}]),
        timeseries("แนวโน้มสุขภาพรายวัน", """
SELECT full_date::timestamptz AS time, device_code AS metric, avg_health_index AS value
  FROM mart.device_health_daily
 WHERE $__timeFilter(full_date::timestamptz) AND area_code IN ($area) AND device_code IN ($device)
 ORDER BY 1
""", grid(16, 21, 8, 7)),

        table("พลังงานและต้นทุนการสูบจ่ายรายวัน", """
SELECT full_date                                 AS "วันที่",
       device_code                                AS "เครื่องสูบ",
       dma_code                                   AS "DMA",
       round(energy_kwh::numeric, 1)              AS "kWh",
       round(energy_cost_thb::numeric, 0)         AS "ค่าไฟ บาท",
       round(volume_m3::numeric, 1)               AS "ปริมาณน้ำ m³",
       round(specific_energy_kwh_m3::numeric, 3)  AS "kWh/m³",
       benchmark_kwh_m3                           AS "เกณฑ์ kWh/m³",
       round(kwh_per_billed_m3::numeric, 3)       AS "kWh ต่อน้ำจำหน่าย 1 m³",
       round(excess_kwh::numeric, 1)              AS "kWh เกินเกณฑ์",
       round(excess_cost_thb::numeric, 0)         AS "ค่าไฟที่เสียเปล่า บาท",
       round(avg_efficiency_pct::numeric, 1)      AS "eff %",
       round(running_hours::numeric, 1)           AS "ชม.เดินเครื่อง"
  FROM mart.energy_performance_daily
 WHERE area_code IN ($area) AND device_code IN ($device)
 ORDER BY excess_cost_thb DESC NULLS LAST, full_date DESC
""", grid(0, 28, 13, 9), overrides=[
            color_override("kWh/m³", [{"color": "green", "value": None},
                                      {"color": "yellow", "value": 0.36},
                                      {"color": "red", "value": 0.45}], decimals=3),
            color_override("kWh ต่อน้ำจำหน่าย 1 m³", [{"color": "green", "value": None},
                                                         {"color": "yellow", "value": 0.42},
                                                         {"color": "red", "value": 0.55}], decimals=3),
        ]),
        barchart("Pareto ของ alarm ย้อนหลัง 30 วัน (นาทีรวม)", """
SELECT alarm_name AS "alarm", total_minutes AS "นาทีรวม", cum_pct AS "สะสม %"
  FROM mart.alarm_pareto
 WHERE window_days = 30 AND area_code IN ($area)
 ORDER BY pareto_rank
 LIMIT 12
""", grid(13, 28, 11, 9)),

        table("ความน่าเชื่อถือรายเดือน (MTBF / MTTR)", """
SELECT year_month                          AS "เดือน",
       device_code                          AS "เครื่องสูบ",
       criticality                          AS "ความสำคัญ",
       failure_count                        AS "จำนวนเสีย",
       round(mtbf_hours::numeric, 1)        AS "MTBF (ชม.)",
       round(mttr_hours::numeric, 2)        AS "MTTR (ชม.)",
       round(availability_pct::numeric, 2)  AS "ความพร้อมใช้ %",
       wo_count                             AS "WO",
       round(maintenance_cost_thb::numeric, 0) AS "ค่าซ่อม บาท"
  FROM mart.reliability_monthly
 WHERE area_code IN ($area) AND device_code IN ($device)
 ORDER BY year_month DESC, availability_pct
""", grid(0, 37, 12, 8), overrides=[
            color_override("ความพร้อมใช้ %", [{"color": "red", "value": None},
                                               {"color": "orange", "value": 90},
                                               {"color": "yellow", "value": 95},
                                               {"color": "green", "value": 98}], unit="percent", decimals=2),
        ]),
        piechart("การกระจายระดับความเสี่ยงของเครื่องสูบ", """
SELECT risk_band AS metric, count(*) AS value
  FROM mart.maintenance_priority
 WHERE area_code IN ($area)
 GROUP BY 1
""", grid(12, 37, 12, 8)),
    ]
    return dashboard(
        "water-asset-energy",
        "04 · เครื่องสูบและพลังงาน",
        "สุขภาพเครื่องสูบ การบำรุงรักษาเชิงพยากรณ์ และพลังงานที่ใช้สูบจ่ายน้ำ "
        "ความชันของแนวโน้มคำนวณด้วย least squares ใน Python (etl/etl/jobs/mart/insights/)",
        panels, refresh="1m", time_from="now-14d",
        tags=["water", "etl", "maintenance", "energy"],
        templating=[AREA_VAR, DEVICE_VAR],
    )


# ========================================================= dashboard 05

def pipeline_dq():
    panels = [
        stat("rows เข้า raw (5 นาที)", "SELECT rows_landed_5m AS n FROM mart.v_pipeline_health",
             grid(0, 0, 3, 4), color_mode="value"),
        stat("rows ขึ้น stg (5 นาที)", "SELECT rows_staged_5m AS n FROM mart.v_pipeline_health",
             grid(3, 0, 3, 4), color_mode="value"),
        stat("rows เข้า dw (5 นาที)", "SELECT rows_warehoused_5m AS n FROM mart.v_pipeline_health",
             grid(6, 0, 3, 4), color_mode="value"),
        stat("rows ของ DMA (5 นาที)", "SELECT dma_rows_5m AS n FROM mart.v_pipeline_health",
             grid(9, 0, 3, 4), color_mode="value"),
        stat("raw ที่ยังรอประมวลผล", "SELECT raw_backlog_rows AS n FROM mart.v_pipeline_health",
             grid(12, 0, 3, 4), thresholds=[{"color": "green", "value": None},
                                            {"color": "yellow", "value": 2000},
                                            {"color": "red", "value": 20000}]),
        stat("ความหน่วงเฉลี่ย", "SELECT avg_lag_seconds AS s FROM mart.v_pipeline_health",
             grid(15, 0, 3, 4), unit="s", decimals=2,
             thresholds=[{"color": "green", "value": None},
                         {"color": "yellow", "value": 10},
                         {"color": "red", "value": 60}]),
        stat("rows ที่ validator ปฏิเสธ", "SELECT invalid_rows_5m AS n FROM mart.v_pipeline_health",
             grid(18, 0, 3, 4), thresholds=[{"color": "green", "value": None},
                                            {"color": "yellow", "value": 1},
                                            {"color": "red", "value": 50}]),
        stat("dead letter (1 ชม.)", "SELECT dead_letter_1h AS n FROM mart.v_pipeline_health",
             grid(21, 0, 3, 4), thresholds=[{"color": "green", "value": None},
                                            {"color": "orange", "value": 1},
                                            {"color": "red", "value": 20}]),

        timeseries("ปริมาณงานและข้อบกพร่องของ pipeline", """
SELECT bucket AS time, 'rows staged' AS metric, rows_staged AS value
  FROM stg.cagg_ingest_lag_1m WHERE $__timeFilter(bucket)
UNION ALL
SELECT bucket, 'late rows', late_rows FROM stg.cagg_ingest_lag_1m WHERE $__timeFilter(bucket)
UNION ALL
SELECT bucket, 'invalid rows', invalid_rows FROM stg.cagg_ingest_lag_1m WHERE $__timeFilter(bucket)
 ORDER BY 1
""", grid(0, 4, 12, 8)),
        timeseries("ความหน่วงจากเวลาเกิดเหตุถึงเวลารับ (วินาที)", """
SELECT bucket AS time, 'avg lag' AS metric, avg_lag_seconds AS value
  FROM stg.cagg_ingest_lag_1m WHERE $__timeFilter(bucket)
UNION ALL
SELECT bucket, 'max lag', max_lag_seconds FROM stg.cagg_ingest_lag_1m WHERE $__timeFilter(bucket)
 ORDER BY 1
""", grid(12, 4, 12, 8), unit="s"),

        table("สถานะ job ล่าสุด", """
SELECT job_name                                AS "job",
       status                                   AS "สถานะ",
       started_at                               AS "เริ่ม",
       duration_ms                              AS "ใช้เวลา (ms)",
       rows_read                                AS "อ่าน",
       rows_written                             AS "เขียน",
       rows_rejected                            AS "ปฏิเสธ",
       round(seconds_since_start::numeric, 0)   AS "ผ่านมาแล้ว (s)",
       COALESCE(error_message, '-')             AS "ข้อผิดพลาด",
       metrics::text                            AS "metrics"
  FROM mart.v_etl_job_status
 ORDER BY job_name
""", grid(0, 12, 14, 12), overrides=[
            mapping_override("สถานะ", [{"type": "value", "options": {
                "SUCCESS": {"color": "green", "index": 0, "text": "สำเร็จ"},
                "RUNNING": {"color": "blue", "index": 1, "text": "กำลังรัน"},
                "FAILED": {"color": "red", "index": 2, "text": "ล้มเหลว"},
                "SKIPPED": {"color": "text", "index": 3, "text": "ข้าม"},
            }}]),
            color_override("ผ่านมาแล้ว (s)", [{"color": "green", "value": None},
                                               {"color": "yellow", "value": 300},
                                               {"color": "red", "value": 900}]),
        ]),
        table("ผลตรวจคุณภาพข้อมูลล่าสุด", """
SELECT DISTINCT ON (check_name)
       check_name                            AS "check",
       dimension                              AS "มิติ",
       table_name                             AS "ตาราง",
       severity                               AS "ระดับ",
       rows_total                             AS "แถวทั้งหมด",
       rows_failed                            AS "แถวที่ไม่ผ่าน",
       round((100 * fail_ratio)::numeric, 2)  AS "ไม่ผ่าน %",
       round((100 * threshold)::numeric, 2)   AS "เกณฑ์ %",
       details::text                          AS "รายละเอียด",
       checked_at                             AS "ตรวจเมื่อ"
  FROM ops.dq_result
 ORDER BY check_name, checked_at DESC
""", grid(14, 12, 10, 12), overrides=[
            mapping_override("ระดับ", [{"type": "value", "options": {
                "info": {"color": "green", "index": 0, "text": "ผ่าน"},
                "warning": {"color": "orange", "index": 1, "text": "เตือน"},
                "critical": {"color": "red", "index": 2, "text": "วิกฤต"},
            }}]),
            color_override("ไม่ผ่าน %", [{"color": "green", "value": None},
                                          {"color": "yellow", "value": 2},
                                          {"color": "red", "value": 10}], unit="percent", decimals=2),
        ]),

        barchart("ปริมาณข้อมูลและข้อบกพร่องรายวัน", """
SELECT full_date AS "วันที่",
       rows_landed      AS "เข้า raw",
       rows_staged      AS "ขึ้น stg",
       rows_warehoused  AS "เข้า dw",
       invalid_rows     AS "ไม่ผ่าน",
       late_rows        AS "มาช้า",
       rows_rejected    AS "ปฏิเสธ"
  FROM mart.dq_daily
 ORDER BY full_date
""", grid(0, 24, 12, 8)),
        table("dead letter — ข้อมูลที่ส่งต่อไปชั้นถัดไปไม่ได้", """
SELECT created_at    AS "เวลา",
       source_layer  AS "ชั้นต้นทาง",
       topic         AS "topic",
       reason        AS "เหตุผล",
       payload::text AS "payload"
  FROM ops.dead_letter
 ORDER BY created_at DESC
 LIMIT 200
""", grid(12, 24, 12, 8), paginate=True),
    ]
    return dashboard(
        "water-pipeline-dq",
        "05 · สุขภาพ pipeline และคุณภาพข้อมูล",
        "ชั้น observability ของ ETL: ops.etl_run, ops.dq_result, ops.dead_letter และ mart.dq_daily "
        "check ที่สำคัญที่สุดคือ water_balance_closure ซึ่งจับได้ว่าน้ำจำหน่ายมากกว่าน้ำที่เข้า DMA",
        panels, refresh="10s", time_from="now-3h",
        tags=["water", "etl", "observability"],
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for stale in OUT.glob("*.json"):
        stale.unlink()
    built = {
        "01-network-ops.json": network_ops(),
        "02-nrw-water-balance.json": nrw_dashboard(),
        "03-quality-service.json": quality_service(),
        "04-asset-energy.json": asset_energy(),
        "05-pipeline-dq.json": pipeline_dq(),
    }
    for name, dash in built.items():
        path = OUT / name
        path.write_text(json.dumps(dash, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{path.name}: {len(dash['panels'])} panels")


if __name__ == "__main__":
    main()
