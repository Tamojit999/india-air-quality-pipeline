"""SQL analytics queries powering the Streamlit dashboard and AI daily summary.

All queries use ANSI SQL compatible with both MySQL 8.0+ and SQLite (for local demo mode),
while sql/analytics.sql contains the standalone MySQL 8.0+ SQL reference script.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine


def _build_filters(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
    alias_date: str = "d",
    alias_city: str = "c",
) -> Tuple[str, Dict[str, Any]]:
    clauses: List[str] = []
    params: Dict[str, Any] = {}

    if start_date is not None:
        clauses.append(f"{alias_date}.full_date >= :start_date")
        params["start_date"] = start_date.isoformat()
    if end_date is not None:
        clauses.append(f"{alias_date}.full_date <= :end_date")
        params["end_date"] = end_date.isoformat()
    if cities:
        placeholders = []
        for idx, city in enumerate(cities):
            key = f"city_{idx}"
            placeholders.append(f":{key}")
            params[key] = city
        clauses.append(f"{alias_city}.city_name IN ({', '.join(placeholders)})")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def get_date_bounds(engine: Engine) -> Tuple[Optional[date], Optional[date]]:
    sql = text(
        """
        SELECT MIN(d.full_date) AS min_date, MAX(d.full_date) AS max_date
        FROM fact_air_quality_readings f
        JOIN dim_date d ON f.date_id = d.date_id
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql).mappings().first()
    if not row or row["min_date"] is None:
        return None, None
    min_d = date.fromisoformat(str(row["min_date"])[:10])
    max_d = date.fromisoformat(str(row["max_date"])[:10])
    return min_d, max_d


def get_cities(engine: Engine) -> List[str]:
    sql = text("SELECT city_name FROM dim_city WHERE is_active = 1 ORDER BY city_name")
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(sql).all()]


def get_overview_kpis(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> Dict[str, Any]:
    where_sql, params = _build_filters(start_date, end_date, cities)
    sql = text(
        f"""
        SELECT
            COUNT(*)                              AS total_readings,
            COUNT(DISTINCT f.city_id)             AS cities_tracked,
            COUNT(DISTINCT d.full_date)           AS days_covered,
            ROUND(AVG(f.pm2_5), 1)                AS avg_pm2_5,
            ROUND(MAX(f.pm2_5), 1)                AS max_pm2_5,
            ROUND(AVG(f.us_aqi), 0)               AS avg_us_aqi,
            ROUND(100.0 * AVG(f.is_unhealthy), 1) AS unhealthy_pct
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql}
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql, params).mappings().first()
    return dict(row) if row else {}


def get_worst_cities(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    sql = text(
        f"""
        SELECT
            c.city_name,
            c.state,
            c.region,
            c.latitude,
            c.longitude,
            ROUND(AVG(f.pm2_5), 1)                 AS avg_pm2_5,
            ROUND(MAX(f.pm2_5), 1)                 AS max_pm2_5,
            ROUND(AVG(f.pm10), 1)                  AS avg_pm10,
            ROUND(AVG(f.no2), 1)                   AS avg_no2,
            ROUND(AVG(f.us_aqi), 0)                AS avg_us_aqi,
            ROUND(100.0 * AVG(f.is_unhealthy), 1)  AS unhealthy_hours_pct,
            COUNT(*)                               AS total_readings
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql}
        GROUP BY c.city_id, c.city_name, c.state, c.region, c.latitude, c.longitude
        ORDER BY avg_pm2_5 DESC
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_exceedance_days(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    sql = text(
        f"""
        WITH daily_city AS (
            SELECT
                c.city_name,
                d.full_date,
                AVG(f.pm2_5) AS daily_avg_pm2_5
            FROM fact_air_quality_readings f
            JOIN dim_city c ON f.city_id = c.city_id
            JOIN dim_date d ON f.date_id = d.date_id
            {where_sql}
            GROUP BY c.city_name, d.full_date
        )
        SELECT
            city_name,
            COUNT(*)                                                        AS total_days,
            SUM(CASE WHEN daily_avg_pm2_5 > 15 THEN 1 ELSE 0 END)           AS days_above_who_15,
            SUM(CASE WHEN daily_avg_pm2_5 > 60 THEN 1 ELSE 0 END)           AS days_above_naaqs_60,
            ROUND(100.0 * AVG(CASE WHEN daily_avg_pm2_5 > 60 THEN 1 ELSE 0 END), 1)
                                                                            AS pct_days_above_naaqs
        FROM daily_city
        GROUP BY city_name
        ORDER BY days_above_naaqs_60 DESC, days_above_who_15 DESC
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_rolling_averages(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    sql = text(
        f"""
        WITH daily_city AS (
            SELECT
                c.city_name,
                d.full_date,
                ROUND(AVG(f.pm2_5), 2)   AS daily_pm2_5,
                ROUND(AVG(f.pm10), 2)    AS daily_pm10,
                ROUND(AVG(f.us_aqi), 1)  AS daily_us_aqi,
                ROUND(AVG(f.wind_speed_kmh), 1) AS daily_wind_kmh
            FROM fact_air_quality_readings f
            JOIN dim_city c ON f.city_id = c.city_id
            JOIN dim_date d ON f.date_id = d.date_id
            {where_sql}
            GROUP BY c.city_name, d.full_date
        )
        SELECT
            city_name,
            full_date,
            daily_pm2_5,
            daily_pm10,
            daily_us_aqi,
            daily_wind_kmh,
            ROUND(AVG(daily_pm2_5) OVER (
                PARTITION BY city_name
                ORDER BY full_date
                ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
            ), 2) AS pm2_5_rolling_7d,
            ROUND(AVG(daily_pm2_5) OVER (
                PARTITION BY city_name
                ORDER BY full_date
                ROWS BETWEEN 13 PRECEDING AND CURRENT ROW
            ), 2) AS pm2_5_rolling_14d,
            ROUND(AVG(daily_us_aqi) OVER (
                PARTITION BY city_name
                ORDER BY full_date
                ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
            ), 1) AS us_aqi_rolling_7d
        FROM daily_city
        ORDER BY city_name, full_date
        """
    )
    with engine.connect() as conn:
        df = pd.read_sql(sql, conn, params=params)
    if not df.empty:
        df["full_date"] = pd.to_datetime(df["full_date"])
    return df


def get_trend_comparison(
    engine: Engine,
    window_days: int = 7,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    """Compare the most recent N days against the immediately preceding N days per city."""
    _, max_date = get_date_bounds(engine)
    if max_date is None:
        return pd.DataFrame()

    recent_start = max_date - timedelta(days=window_days - 1)
    prev_end = recent_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=window_days - 1)

    where_sql, params = _build_filters(cities=cities)
    params.update(
        {
            "recent_start": recent_start.isoformat(),
            "max_date": max_date.isoformat(),
            "prev_start": prev_start.isoformat(),
            "prev_end": prev_end.isoformat(),
        }
    )

    sql = text(
        f"""
        WITH windowed AS (
            SELECT
                c.city_name,
                AVG(CASE WHEN d.full_date BETWEEN :recent_start AND :max_date THEN f.pm2_5 END) AS recent_pm2_5,
                AVG(CASE WHEN d.full_date BETWEEN :prev_start AND :prev_end THEN f.pm2_5 END)     AS prev_pm2_5,
                AVG(CASE WHEN d.full_date BETWEEN :recent_start AND :max_date THEN f.us_aqi END) AS recent_aqi,
                AVG(CASE WHEN d.full_date BETWEEN :prev_start AND :prev_end THEN f.us_aqi END)     AS prev_aqi
            FROM fact_air_quality_readings f
            JOIN dim_city c ON f.city_id = c.city_id
            JOIN dim_date d ON f.date_id = d.date_id
            {where_sql}
            GROUP BY c.city_name
        )
        SELECT
            city_name,
            ROUND(recent_pm2_5, 1) AS recent_pm2_5,
            ROUND(prev_pm2_5, 1)   AS prev_pm2_5,
            ROUND(recent_pm2_5 - prev_pm2_5, 1) AS pm2_5_delta,
            ROUND(100.0 * (recent_pm2_5 - prev_pm2_5) / NULLIF(prev_pm2_5, 0), 1) AS pm2_5_pct_change,
            ROUND(recent_aqi, 0)   AS recent_aqi,
            ROUND(prev_aqi, 0)     AS prev_aqi,
            CASE
                WHEN prev_pm2_5 IS NULL OR prev_pm2_5 = 0 THEN 'Insufficient data'
                WHEN (recent_pm2_5 - prev_pm2_5) / prev_pm2_5 >= 0.10 THEN 'Worsening'
                WHEN (recent_pm2_5 - prev_pm2_5) / prev_pm2_5 <= -0.10 THEN 'Improving'
                ELSE 'Stable'
            END AS trend_status
        FROM windowed
        WHERE recent_pm2_5 IS NOT NULL
        ORDER BY pm2_5_pct_change DESC
        """
    )
    with engine.connect() as conn:
        df = pd.read_sql(sql, conn, params=params)
    df["window_days"] = window_days
    df["recent_period"] = f"{recent_start} to {max_date}"
    df["prev_period"] = f"{prev_start} to {prev_end}"
    return df


def get_hourly_profile(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    sql = text(
        f"""
        SELECT
            c.city_name,
            f.hour_of_day,
            ROUND(AVG(f.pm2_5), 1)                AS avg_pm2_5,
            ROUND(AVG(f.us_aqi), 0)               AS avg_us_aqi,
            ROUND(100.0 * AVG(f.is_unhealthy), 1) AS unhealthy_pct
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql}
        GROUP BY c.city_name, f.hour_of_day
        ORDER BY c.city_name, f.hour_of_day
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_wind_impact(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    extra = "AND f.wind_speed_kmh IS NOT NULL" if where_sql else "WHERE f.wind_speed_kmh IS NOT NULL"
    sql = text(
        f"""
        SELECT
            CASE
                WHEN f.wind_speed_kmh < 5  THEN '1. Calm (<5 km/h)'
                WHEN f.wind_speed_kmh < 10 THEN '2. Light (5-10 km/h)'
                WHEN f.wind_speed_kmh < 20 THEN '3. Moderate (10-20 km/h)'
                ELSE                            '4. Windy (20+ km/h)'
            END                                   AS wind_bucket,
            COUNT(*)                              AS readings,
            ROUND(AVG(f.pm2_5), 1)                AS avg_pm2_5,
            ROUND(AVG(f.us_aqi), 0)               AS avg_us_aqi,
            ROUND(100.0 * AVG(f.is_unhealthy), 1) AS unhealthy_pct
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql} {extra}
        GROUP BY wind_bucket
        ORDER BY wind_bucket
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_weather_scatter_sample(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
    limit: int = 3000,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    params["limit"] = limit
    extra = "AND f.pm2_5 IS NOT NULL" if where_sql else "WHERE f.pm2_5 IS NOT NULL"
    sql = text(
        f"""
        SELECT
            c.city_name,
            f.reading_timestamp,
            f.pm2_5,
            f.pm10,
            f.us_aqi,
            f.temperature_c,
            f.humidity_pct,
            f.wind_speed_kmh,
            f.precipitation_mm,
            f.pressure_hpa
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql} {extra}
        ORDER BY f.reading_timestamp DESC
        LIMIT :limit
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_weekday_vs_weekend(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    sql = text(
        f"""
        SELECT
            c.city_name,
            CASE WHEN d.is_weekend = 1 THEN 'Weekend' ELSE 'Weekday' END AS day_type,
            ROUND(AVG(f.pm2_5), 1)  AS avg_pm2_5,
            ROUND(AVG(f.no2), 1)    AS avg_no2,
            ROUND(AVG(f.us_aqi), 0) AS avg_us_aqi
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql}
        GROUP BY c.city_name, day_type
        ORDER BY c.city_name, day_type
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_worst_episodes(
    engine: Engine,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    cities: Optional[List[str]] = None,
    limit: int = 15,
) -> pd.DataFrame:
    where_sql, params = _build_filters(start_date, end_date, cities)
    params["limit"] = limit
    sql = text(
        f"""
        SELECT
            d.full_date,
            c.city_name,
            ROUND(AVG(f.pm2_5), 1)          AS daily_avg_pm2_5,
            ROUND(MAX(f.pm2_5), 1)          AS peak_pm2_5,
            ROUND(AVG(f.us_aqi), 0)         AS daily_avg_aqi,
            ROUND(AVG(f.wind_speed_kmh), 1) AS avg_wind_kmh,
            ROUND(AVG(f.humidity_pct), 1)   AS avg_humidity_pct
        FROM fact_air_quality_readings f
        JOIN dim_city c ON f.city_id = c.city_id
        JOIN dim_date d ON f.date_id = d.date_id
        {where_sql}
        GROUP BY d.full_date, c.city_name
        ORDER BY daily_avg_pm2_5 DESC
        LIMIT :limit
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params=params)


def get_recent_pipeline_runs(engine: Engine, limit: int = 20) -> pd.DataFrame:
    sql = text(
        """
        SELECT
            run_id, run_mode, started_at, finished_at, status,
            rows_extracted, rows_cleaned, rows_quarantined, rows_loaded,
            quality_passed, quality_report_json, error_message
        FROM pipeline_runs
        ORDER BY run_id DESC
        LIMIT :limit
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params={"limit": limit})


def get_daily_summaries(engine: Engine, limit: int = 14) -> pd.DataFrame:
    sql = text(
        """
        SELECT summary_date, provider, summary_text, highlights_json, created_at
        FROM daily_summaries
        ORDER BY summary_date DESC
        LIMIT :limit
        """
    )
    with engine.connect() as conn:
        return pd.read_sql(sql, conn, params={"limit": limit})
