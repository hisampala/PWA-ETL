"""mart alarm: Pareto ของชนิด alarm ที่เกิดบ่อย
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# mart.alarm_pareto และ mart.reliability_monthly
# ---------------------------------------------------------------------------
ALARM_PARETO_SQL = """
WITH base AS (
    SELECT a.area_code,
           al.alarm_code, al.alarm_name, al.severity, al.category, al.asset_kind,
           count(*)                                   AS episode_count,
           sum(COALESCE(ep.duration_seconds,
               EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0) AS total_minutes,
           count(DISTINCT ep.asset_code)              AS affected_assets,
           sum(CASE WHEN ep.is_downtime
                    THEN COALESCE(ep.duration_seconds,
                         EXTRACT(EPOCH FROM (now() - ep.started_at))) / 60.0
                    ELSE 0 END)                       AS downtime_minutes,
           sum(COALESCE(ep.duration_seconds,
               EXTRACT(EPOCH FROM (now() - ep.started_at))) / 3600.0
               * ep.connections_affected)             AS connection_hours_affected
      FROM dw.fact_alarm_episode ep
      JOIN dw.dim_alarm al        ON al.alarm_sk = ep.alarm_sk
      JOIN dw.dim_service_area a  ON a.area_sk   = ep.area_sk
     WHERE ep.started_at >= now() - make_interval(days => %(window_days)s)
       AND al.alarm_code <> 'NONE'
     GROUP BY 1, 2, 3, 4, 5, 6
), ranked AS (
    SELECT base.*,
           100.0 * total_minutes / NULLIF(sum(total_minutes) OVER (PARTITION BY area_code), 0) AS pct_of_total,
           100.0 * sum(total_minutes) OVER (PARTITION BY area_code ORDER BY total_minutes DESC
                                            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
                 / NULLIF(sum(total_minutes) OVER (PARTITION BY area_code), 0) AS cum_pct,
           row_number() OVER (PARTITION BY area_code ORDER BY total_minutes DESC) AS pareto_rank
      FROM base
)
INSERT INTO mart.alarm_pareto (
    window_days, area_code, alarm_code, alarm_name, severity, category, asset_kind,
    episode_count, total_minutes, avg_minutes, affected_assets, downtime_minutes,
    connection_hours_affected, pct_of_total, cum_pct, pareto_rank, built_at)
SELECT %(window_days)s, area_code, alarm_code, alarm_name, severity, category, asset_kind,
       episode_count,
       round(total_minutes::numeric, 2),
       round((total_minutes / NULLIF(episode_count, 0))::numeric, 2),
       affected_assets,
       round(downtime_minutes::numeric, 2),
       round(connection_hours_affected::numeric, 1),
       round(pct_of_total::numeric, 2),
       round(cum_pct::numeric, 2),
       pareto_rank,
       now()
  FROM ranked
ON CONFLICT (window_days, area_code, alarm_code) DO UPDATE SET
    episode_count             = EXCLUDED.episode_count,
    total_minutes             = EXCLUDED.total_minutes,
    avg_minutes               = EXCLUDED.avg_minutes,
    affected_assets           = EXCLUDED.affected_assets,
    downtime_minutes          = EXCLUDED.downtime_minutes,
    connection_hours_affected = EXCLUDED.connection_hours_affected,
    pct_of_total              = EXCLUDED.pct_of_total,
    cum_pct                   = EXCLUDED.cum_pct,
    pareto_rank               = EXCLUDED.pareto_rank,
    built_at                  = now()
"""
