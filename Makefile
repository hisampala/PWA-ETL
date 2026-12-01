# คำสั่งที่ใช้บ่อย — รัน `make` เปล่า ๆ เพื่อดูรายการทั้งหมด
.DEFAULT_GOAL := help
SHELL := /bin/bash
COMPOSE := docker compose
PSQL := $(COMPOSE) exec -T timescaledb psql -U scada_user -d scada_db

.PHONY: help up down restart build logs logs-etl logs-sim ps psql db migrate etl-once etl-job jobs \
        dq status nrw leaks marts quality schema tables chunks reset-watermarks rebuild-marts \
        nuke dashboards clean-dirty-data prefect prefect-down parity

help: ## แสดงคำสั่งทั้งหมด
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	 | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2}'

up: ## เริ่มทุก service (ครั้งแรกจะ build simulator + etl)
	$(COMPOSE) up -d --build
	@echo ""
	@echo "  Grafana   http://localhost:$${GRAFANA_PORT:-3000}  (admin / admin)"
	@echo "  Node-RED  http://localhost:$${NODE_RED_PORT:-1880}"
	@echo "  pgweb     http://localhost:$${PGWEB_PORT:-8081}  (ดู database, read-only)"
	@echo ""
	@echo "  ดู log ของ ETL ด้วย: make logs-etl"

down: ## หยุดทุก service (ข้อมูลยังอยู่)
	$(COMPOSE) down

restart: ## restart service เดียว เช่น make restart s=etl
	$(COMPOSE) restart $(s)

build: ## build image ของ simulator และ etl ใหม่
	$(COMPOSE) build simulator etl

ps: ## สถานะ container
	$(COMPOSE) ps

logs: ## log รวมทุก service
	$(COMPOSE) logs -f --tail=80

logs-etl: ## log ของ Python ETL
	$(COMPOSE) logs -f --tail=120 etl

logs-sim: ## log ของ simulator
	$(COMPOSE) logs -f --tail=60 simulator

psql: ## เปิด psql เข้า TimescaleDB
	$(COMPOSE) exec timescaledb psql -U scada_user -d scada_db

db: ## เปิด pgweb บน browser เพื่อดู database
	@echo "pgweb: http://localhost:$${PGWEB_PORT:-8081}"
	@command -v open >/dev/null && open "http://localhost:$${PGWEB_PORT:-8081}" || true

schema: ## แสดงจำนวนตารางและ view แยกตาม schema
	@$(PSQL) -c "SELECT n.nspname AS schema, \
	count(*) FILTER (WHERE c.relkind IN ('r','p')) AS tables, \
	count(*) FILTER (WHERE c.relkind = 'v')        AS views, \
	count(*) FILTER (WHERE c.relkind = 'm')        AS matviews \
	FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace \
	WHERE n.nspname IN ('raw','stg','dw','mart','ops') GROUP BY 1 ORDER BY 1;"

tables: ## แสดงทุกตารางพร้อมจำนวนแถวและขนาดบนดิสก์
	@$(PSQL) -c "SELECT schemaname || '.' || relname AS table_name, \
	to_char(n_live_tup, 'FM999,999,999') AS est_rows, \
	pg_size_pretty(pg_total_relation_size(relid)) AS total_size \
	FROM pg_stat_user_tables \
	WHERE schemaname IN ('raw','stg','dw','mart','ops') \
	ORDER BY pg_total_relation_size(relid) DESC;"

chunks: ## แสดง hypertable, chunk, การบีบอัด และ continuous aggregate
	@echo "── hypertable ───────────────────────────────────────────"
	@$(PSQL) -c "SELECT hypertable_schema || '.' || hypertable_name AS hypertable, \
	num_chunks, compression_enabled, \
	pg_size_pretty(hypertable_size(format('%I.%I', hypertable_schema, hypertable_name)::regclass)) AS size \
	FROM timescaledb_information.hypertables ORDER BY 1;"
	@echo "── continuous aggregate ─────────────────────────────────"
	@$(PSQL) -c "SELECT c.view_schema || '.' || c.view_name AS cagg, \
	c.materialization_hypertable_name AS backing_table, c.compression_enabled, \
	j.schedule_interval AS refresh_every \
	FROM timescaledb_information.continuous_aggregates c \
	LEFT JOIN timescaledb_information.jobs j \
	       ON j.hypertable_schema = c.view_schema AND j.hypertable_name = c.view_name \
	      AND j.proc_name = 'policy_refresh_continuous_aggregate' \
	ORDER BY 1;"
	@echo "── อัตราบีบอัดที่ทำได้จริง ────────────────────────────────"
	@$(PSQL) -c "SELECT h.hypertable_schema || '.' || h.hypertable_name AS hypertable, \
	pg_size_pretty(s.before_compression_total_bytes) AS before_size, \
	pg_size_pretty(s.after_compression_total_bytes)  AS after_size, \
	round(s.before_compression_total_bytes::numeric \
	      / NULLIF(s.after_compression_total_bytes, 0), 1) AS ratio \
	FROM timescaledb_information.hypertables h, \
	LATERAL hypertable_compression_stats(format('%I.%I', h.hypertable_schema, h.hypertable_name)::regclass) s \
	WHERE h.compression_enabled AND s.after_compression_total_bytes > 0 \
	ORDER BY 1;"

migrate: ## รัน SQL migration เท่านั้น (idempotent รันซ้ำได้)
	$(COMPOSE) exec etl python -m etl.cli --migrate

etl-once: ## รัน job ทุกตัวหนึ่งรอบตามลำดับ pipeline
	$(COMPOSE) exec etl python -m etl.cli --all

etl-job: ## รัน job เดียว เช่น make etl-job j=build_core_marts
	$(COMPOSE) exec etl python -m etl.cli $(j)

parity: ## เทียบ pipeline แบบ pandas กับ quality.clean ว่าให้ผลตรงกัน
	$(COMPOSE) exec etl python -m etl.transform.parity $(args)

prefect: ## เปิด Prefect UI แล้วสลับ ETL ไปใช้ Prefect เป็นตัวจัดตารางงาน
	ORCHESTRATOR=prefect $(COMPOSE) --profile prefect up -d prefect-server etl
	@echo "Prefect UI: http://localhost:4200 (เปลี่ยนพอร์ตด้วย PREFECT_PORT)"

prefect-down: ## กลับไปใช้ APScheduler และปิด Prefect UI
	$(COMPOSE) --profile prefect stop prefect-server
	ORCHESTRATOR=apscheduler $(COMPOSE) up -d etl

jobs: ## รายชื่อ job ทั้งหมด
	$(COMPOSE) exec etl python -m etl.cli --list

dq: ## สรุปผลตรวจคุณภาพข้อมูลล่าสุด
	@$(PSQL) -c "SELECT DISTINCT ON (check_name) check_name, dimension, severity, \
	rows_failed, rows_total, round((100*fail_ratio)::numeric,2) AS fail_pct, checked_at \
	FROM ops.dq_result ORDER BY check_name, checked_at DESC;"

status: ## สรุปสุขภาพ pipeline + สถานะ job
	@echo "── pipeline ─────────────────────────────────────────────"
	@$(PSQL) -x -c "SELECT * FROM mart.v_pipeline_health;"
	@echo "── jobs ─────────────────────────────────────────────────"
	@$(PSQL) -c "SELECT job_name, status, duration_ms, rows_read, rows_written, rows_rejected, started_at \
	FROM mart.v_etl_job_status ORDER BY job_name;"
	@echo "── cursor ของแต่ละ job (flag = รันสำเร็จแต่ไม่เดินหน้า) ──"
	@$(PSQL) -c "WITH recent AS ( \
	  SELECT job_name, watermark_to, \
	         row_number() OVER (PARTITION BY job_name ORDER BY started_at DESC) AS rn \
	    FROM ops.etl_run \
	   WHERE finished_at IS NOT NULL AND watermark_to IS NOT NULL), \
	frozen AS ( \
	  SELECT job_name FROM recent WHERE rn <= 3 \
	   GROUP BY job_name HAVING count(*) = 3 AND count(DISTINCT watermark_to) = 1) \
	SELECT w.job_name, w.last_value, \
	round(extract(epoch FROM now()-w.last_value)) AS behind_sec, \
	round(extract(epoch FROM now()-w.updated_at)) AS updated_sec_ago, \
	CASE WHEN f.job_name IS NOT NULL \
	      AND extract(epoch FROM now()-w.last_value) > 600 \
	     THEN 'ค้าง' END AS flag \
	FROM ops.watermark w LEFT JOIN frozen f USING (job_name) \
	WHERE w.job_name NOT LIKE 'migrate_%' \
	ORDER BY behind_sec DESC LIMIT 8;"
	@echo "── จำนวนแถวแต่ละชั้น ───────────────────────────────────"
	@$(PSQL) -c "SELECT 'raw.pump_telemetry' AS layer, count(*) FROM raw.pump_telemetry \
	UNION ALL SELECT 'raw.dma_flow', count(*) FROM raw.dma_flow \
	UNION ALL SELECT 'raw.water_quality', count(*) FROM raw.water_quality \
	UNION ALL SELECT 'raw.ami_reading', count(*) FROM raw.ami_reading \
	UNION ALL SELECT 'stg.pump_telemetry', count(*) FROM stg.pump_telemetry \
	UNION ALL SELECT 'dw.fact_pump_telemetry', count(*) FROM dw.fact_pump_telemetry \
	UNION ALL SELECT 'dw.fact_dma_flow', count(*) FROM dw.fact_dma_flow \
	UNION ALL SELECT 'dw.fact_water_quality', count(*) FROM dw.fact_water_quality \
	UNION ALL SELECT 'dw.fact_dma_hourly', count(*) FROM dw.fact_dma_hourly \
	UNION ALL SELECT 'dw.fact_alarm_episode', count(*) FROM dw.fact_alarm_episode \
	UNION ALL SELECT 'mart.nrw_daily', count(*) FROM mart.nrw_daily \
	UNION ALL SELECT 'mart.leakage_candidates', count(*) FROM mart.leakage_candidates \
	UNION ALL SELECT 'mart.maintenance_priority', count(*) FROM mart.maintenance_priority;"

nrw: ## สรุปน้ำสูญเสียราย DMA (NRW / ILI / MNF)
	@$(PSQL) -c "SELECT full_date, dma_code, round(system_input_m3::numeric,1) AS input_m3, \
	round(billed_m3::numeric,1) AS billed_m3, round(nrw_pct::numeric,1) AS nrw_pct, nrw_target_pct, \
	round(ili::numeric,2) AS ili, round(net_night_flow_m3h::numeric,2) AS night_leak_m3h, \
	round(total_loss_cost_thb::numeric,0) AS loss_thb, performance_band \
	FROM mart.nrw_daily ORDER BY full_date DESC, nrw_pct DESC LIMIT 12;"

leaks: ## DMA ที่ควรส่งทีมสำรวจหาท่อรั่วก่อน
	@$(PSQL) -c "SELECT dma_code, priority_band, priority_score, round(nrw_pct::numeric,1) AS nrw_pct, \
	round(ili::numeric,2) AS ili, round(recoverable_m3_day::numeric,1) AS recoverable_m3_day, \
	round(recoverable_thb_year::numeric,0) AS recoverable_thb_year, recommended_action \
	FROM mart.leakage_candidates ORDER BY priority_score DESC;"

marts: ## แสดง 10 อันดับเครื่องสูบที่ควรเข้าซ่อมก่อน
	@$(PSQL) -c "SELECT device_code, dma_code, risk_band, risk_score, round(health_index::numeric,1) AS health, \
	health_slope_per_day AS slope, days_to_threshold, alarms_7d, connections_at_risk, recommended_action \
	FROM mart.maintenance_priority ORDER BY risk_score DESC LIMIT 10;"

quality: ## สรุปคุณภาพน้ำรายจุดเก็บตัวอย่าง
	@$(PSQL) -c "SELECT full_date, point_code, point_type, round(avg_chlorine_mg_l::numeric,2) AS cl_avg, \
	round(min_chlorine_mg_l::numeric,2) AS cl_min, round(max_turbidity_ntu::numeric,2) AS turb_max, \
	round(overall_compliance_pct::numeric,1) AS compliance_pct, compliance_band \
	FROM mart.water_quality_daily ORDER BY full_date DESC, overall_compliance_pct LIMIT 12;"

rebuild-marts: ## คำนวณ data mart ใหม่ทั้งหมด
	$(COMPOSE) exec etl python -m etl.cli load_hourly_facts build_core_marts \
		build_leakage_candidates build_maintenance_priority

reset-watermarks: ## ล้าง watermark ทุก job เพื่อประมวลผล raw ที่ยังเหลือใหม่ทั้งหมด
	@$(PSQL) -c "TRUNCATE ops.watermark;"
	@echo "ล้าง watermark แล้ว — job รอบถัดไปจะอ่านย้อนหลังทั้งหมด"

dashboards: ## regenerate ไฟล์ dashboard ของ Grafana
	python3 grafana/build_dashboards.py

clean-dirty-data: ## ปิดการใส่ข้อมูลสกปรกใน simulator (ข้อมูลสะอาด 100%)
	SIM_CHAOS=0 $(COMPOSE) up -d simulator

nuke: ## ลบทุกอย่างรวมถึงข้อมูลใน TimescaleDB (ต้องยืนยัน)
	@read -p "ลบข้อมูลทั้งหมดถาวร พิมพ์ yes เพื่อยืนยัน: " ans; [ "$$ans" = "yes" ] || exit 1
	$(COMPOSE) down -v
	rm -rf timescaledb_data
	@echo "ลบแล้ว รัน make up เพื่อเริ่มใหม่"
