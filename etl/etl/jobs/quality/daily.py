"""สรุปคุณภาพข้อมูลรายวันลง ops.dq_daily
"""

from __future__ import annotations

def _date_sk(col: str) -> str:
    return f"to_char(({col} AT TIME ZONE %(tz)s)::date, 'YYYYMMDD')::int"


DQ_DAILY_SQL = f"""
INSERT INTO mart.dq_daily (
    date_sk, full_date, rows_landed, rows_staged, rows_warehoused, rows_rejected,
    duplicate_rows, late_rows, invalid_rows, null_measure_rows, out_of_range_rows,
    avg_dq_score, avg_lag_seconds, max_lag_seconds, completeness_pct, built_at)
WITH landed AS MATERIALIZED (
    SELECT {_date_sk('bucket')} AS date_sk, sum(rows_landed) AS n
      FROM raw.cagg_pump_landed_5m
     WHERE bucket >= current_date
     GROUP BY 1
), staged AS MATERIALIZED (
    SELECT {_date_sk('bucket')} AS date_sk,
           sum(rows_staged)                              AS n,
           sum(invalid_rows)                             AS invalid,
           sum(late_rows)                                AS late,
           sum(null_measure_rows)                        AS null_measures,
           sum(out_of_range_rows)                        AS out_of_range,
           sum(dq_score_sum) / NULLIF(sum(dq_score_n), 0) AS avg_score,
           sum(lag_sum) / NULLIF(sum(lag_n), 0)           AS avg_lag,
           max(lag_max)                                   AS max_lag
      FROM stg.cagg_pump_dq_5m
     WHERE bucket >= current_date
     GROUP BY 1
), warehoused AS MATERIALIZED (
    SELECT {_date_sk('bucket')} AS date_sk, sum(rows_warehoused) AS n
      FROM dw.cagg_pump_rows_5m
     WHERE bucket >= current_date
     GROUP BY 1
), rejected AS MATERIALIZED (
    SELECT {_date_sk('created_at')} AS date_sk, count(*) AS n
      FROM ops.dead_letter
     WHERE created_at >= current_date
     GROUP BY 1
)
SELECT dd.date_sk,
       dd.full_date,
       COALESCE(l.n, 0),
       COALESCE(s.n, 0),
       COALESCE(w.n, 0),
       COALESCE(r.n, 0),
       GREATEST(0, COALESCE(l.n, 0) - COALESCE(s.n, 0) - COALESCE(r.n, 0)),
       COALESCE(s.late, 0),
       COALESCE(s.invalid, 0),
       COALESCE(s.null_measures, 0),
       COALESCE(s.out_of_range, 0),
       round(s.avg_score::numeric, 4),
       round(s.avg_lag::numeric, 2),
       round(s.max_lag::numeric, 2),
       round((100.0 * COALESCE(w.n, 0) / NULLIF(COALESCE(l.n, 0), 0))::numeric, 2),
       now()
  FROM dw.dim_date dd
  LEFT JOIN landed l     ON l.date_sk = dd.date_sk
  LEFT JOIN staged s     ON s.date_sk = dd.date_sk
  LEFT JOIN warehoused w ON w.date_sk = dd.date_sk
  LEFT JOIN rejected r   ON r.date_sk = dd.date_sk
 WHERE dd.full_date = current_date
ON CONFLICT (date_sk) DO UPDATE SET
    rows_landed       = EXCLUDED.rows_landed,
    rows_staged       = EXCLUDED.rows_staged,
    rows_warehoused   = EXCLUDED.rows_warehoused,
    rows_rejected     = EXCLUDED.rows_rejected,
    duplicate_rows    = EXCLUDED.duplicate_rows,
    late_rows         = EXCLUDED.late_rows,
    invalid_rows      = EXCLUDED.invalid_rows,
    null_measure_rows = EXCLUDED.null_measure_rows,
    out_of_range_rows = EXCLUDED.out_of_range_rows,
    avg_dq_score      = EXCLUDED.avg_dq_score,
    avg_lag_seconds   = EXCLUDED.avg_lag_seconds,
    max_lag_seconds   = EXCLUDED.max_lag_seconds,
    completeness_pct  = EXCLUDED.completeness_pct,
    built_at          = now()
"""
