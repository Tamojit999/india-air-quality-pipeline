"""Load cleaned air quality data into the MySQL star schema (or SQLite demo mirror)."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd
from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.engine import Engine

from config.settings import INDIAN_CITIES, SQL_DIR, CityConfig, get_indian_season
from src.db import is_mysql

logger = logging.getLogger(__name__)

# SQLAlchemy MetaData mirror of sql/schema.sql (used for SQLite demo/testing and typed upserts)
metadata = MetaData()

dim_city_table = Table(
    "dim_city",
    metadata,
    Column("city_id", Integer, primary_key=True, autoincrement=True),
    Column("city_name", String(80), nullable=False, unique=True),
    Column("state", String(80), nullable=False),
    Column("region", String(40), nullable=False),
    Column("latitude", Float, nullable=False),
    Column("longitude", Float, nullable=False),
    Column("timezone", String(50), nullable=False, default="Asia/Kolkata"),
    Column("population_millions", Float, nullable=True),
    Column("is_active", Integer, nullable=False, default=1),
)

dim_date_table = Table(
    "dim_date",
    metadata,
    Column("date_id", Integer, primary_key=True),
    Column("full_date", Date, nullable=False, unique=True),
    Column("year", SmallInteger, nullable=False),
    Column("quarter", SmallInteger, nullable=False),
    Column("month", SmallInteger, nullable=False),
    Column("month_name", String(15), nullable=False),
    Column("day", SmallInteger, nullable=False),
    Column("day_of_week", SmallInteger, nullable=False),
    Column("day_name", String(15), nullable=False),
    Column("is_weekend", SmallInteger, nullable=False),
    Column("season", String(20), nullable=False),
)

fact_readings_table = Table(
    "fact_air_quality_readings",
    metadata,
    Column("reading_id", Integer().with_variant(BigInteger, "mysql"), primary_key=True, autoincrement=True),
    Column("city_id", Integer, ForeignKey("dim_city.city_id"), nullable=False),
    Column("date_id", Integer, ForeignKey("dim_date.date_id"), nullable=False),
    Column("reading_timestamp", DateTime, nullable=False),
    Column("hour_of_day", SmallInteger, nullable=False),
    Column("pm2_5", Float, nullable=True),
    Column("pm10", Float, nullable=True),
    Column("no2", Float, nullable=True),
    Column("so2", Float, nullable=True),
    Column("o3", Float, nullable=True),
    Column("co", Float, nullable=True),
    Column("us_aqi", SmallInteger, nullable=True),
    Column("european_aqi", SmallInteger, nullable=True),
    Column("aqi_category", String(35), nullable=False, default="Unknown"),
    Column("temperature_c", Float, nullable=True),
    Column("humidity_pct", Float, nullable=True),
    Column("wind_speed_kmh", Float, nullable=True),
    Column("wind_direction_deg", Float, nullable=True),
    Column("precipitation_mm", Float, nullable=True),
    Column("pressure_hpa", Float, nullable=True),
    Column("is_unhealthy", SmallInteger, nullable=False, default=0),
    UniqueConstraint("city_id", "reading_timestamp", name="uq_city_timestamp"),
    Index("idx_fact_date_city", "date_id", "city_id"),
    Index("idx_fact_timestamp", "reading_timestamp"),
)

pipeline_runs_table = Table(
    "pipeline_runs",
    metadata,
    Column("run_id", Integer().with_variant(BigInteger, "mysql"), primary_key=True, autoincrement=True),
    Column("run_mode", String(30), nullable=False),
    Column("started_at", DateTime, nullable=False),
    Column("finished_at", DateTime, nullable=True),
    Column("status", String(20), nullable=False),
    Column("rows_extracted", Integer, nullable=False, default=0),
    Column("rows_cleaned", Integer, nullable=False, default=0),
    Column("rows_quarantined", Integer, nullable=False, default=0),
    Column("rows_loaded", Integer, nullable=False, default=0),
    Column("quality_passed", SmallInteger, nullable=False, default=0),
    Column("quality_report_json", Text, nullable=True),
    Column("error_message", Text, nullable=True),
)

daily_summaries_table = Table(
    "daily_summaries",
    metadata,
    Column("summary_id", Integer().with_variant(BigInteger, "mysql"), primary_key=True, autoincrement=True),
    Column("summary_date", Date, nullable=False, unique=True),
    Column("provider", String(40), nullable=False),
    Column("summary_text", Text, nullable=False),
    Column("highlights_json", Text, nullable=True),
    Column("created_at", DateTime, nullable=False),
)


def _clean_none(val: Any) -> Any:
    """Convert pandas/numpy NA/NaN values to plain Python None for SQL binding."""
    if val is None or pd.isna(val):
        return None
    if hasattr(val, "item"):
        return val.item()
    return val


def initialize_schema(engine: Engine) -> None:
    """Create the star schema tables if they do not exist."""
    if is_mysql(engine):
        schema_path = SQL_DIR / "schema.sql"
        raw_sql = schema_path.read_text(encoding="utf-8")
        # Strip line comments and split statements safely
        lines = [line for line in raw_sql.splitlines() if not line.strip().startswith("--")]
        statements = [stmt.strip() for stmt in "\n".join(lines).split(";") if stmt.strip()]
        with engine.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))
        logger.info("Initialized MySQL star schema from %s (%d statements)", schema_path.name, len(statements))
    else:
        metadata.create_all(engine)
        logger.info("Initialized %s star schema via SQLAlchemy metadata", engine.dialect.name)


def seed_dim_city(engine: Engine, cities: Optional[List[CityConfig]] = None) -> Dict[str, int]:
    """Upsert all cities into dim_city and return a mapping of {city_name: city_id}."""
    target_cities = cities if cities is not None else INDIAN_CITIES

    with engine.begin() as conn:
        for c in target_cities:
            if is_mysql(engine):
                conn.execute(
                    text(
                        """
                        INSERT INTO dim_city
                            (city_name, state, region, latitude, longitude, timezone, population_millions, is_active)
                        VALUES
                            (:city_name, :state, :region, :latitude, :longitude, :timezone, :population_millions, 1)
                        ON DUPLICATE KEY UPDATE
                            state = VALUES(state),
                            region = VALUES(region),
                            latitude = VALUES(latitude),
                            longitude = VALUES(longitude),
                            timezone = VALUES(timezone),
                            population_millions = VALUES(population_millions)
                        """
                    ),
                    {
                        "city_name": c.city_name,
                        "state": c.state,
                        "region": c.region,
                        "latitude": c.latitude,
                        "longitude": c.longitude,
                        "timezone": c.timezone,
                        "population_millions": c.population_millions,
                    },
                )
            else:
                conn.execute(
                    text(
                        """
                        INSERT INTO dim_city
                            (city_name, state, region, latitude, longitude, timezone, population_millions, is_active)
                        VALUES
                            (:city_name, :state, :region, :latitude, :longitude, :timezone, :population_millions, 1)
                        ON CONFLICT(city_name) DO UPDATE SET
                            state = excluded.state,
                            region = excluded.region,
                            latitude = excluded.latitude,
                            longitude = excluded.longitude,
                            timezone = excluded.timezone,
                            population_millions = excluded.population_millions
                        """
                    ),
                    {
                        "city_name": c.city_name,
                        "state": c.state,
                        "region": c.region,
                        "latitude": c.latitude,
                        "longitude": c.longitude,
                        "timezone": c.timezone,
                        "population_millions": c.population_millions,
                    },
                )

        rows = conn.execute(select(dim_city_table.c.city_name, dim_city_table.c.city_id)).all()
    return {row[0]: int(row[1]) for row in rows}


def upsert_dim_date(engine: Engine, dates: Iterable[date]) -> int:
    """Insert any missing calendar dates into dim_date."""
    unique_dates = sorted({d if isinstance(d, date) else pd.to_datetime(d).date() for d in dates})
    if not unique_dates:
        return 0

    use_mysql = is_mysql(engine)
    records = [
        {
            "date_id": int(d.strftime("%Y%m%d")),
            "full_date": d if use_mysql else d.isoformat(),
            "year": d.year,
            "quarter": (d.month - 1) // 3 + 1,
            "month": d.month,
            "month_name": d.strftime("%B"),
            "day": d.day,
            "day_of_week": d.isoweekday(),
            "day_name": d.strftime("%A"),
            "is_weekend": 1 if d.isoweekday() >= 6 else 0,
            "season": get_indian_season(d.month),
        }
        for d in unique_dates
    ]

    with engine.begin() as conn:
        if is_mysql(engine):
            stmt = text(
                """
                INSERT IGNORE INTO dim_date
                    (date_id, full_date, year, quarter, month, month_name, day,
                     day_of_week, day_name, is_weekend, season)
                VALUES
                    (:date_id, :full_date, :year, :quarter, :month, :month_name, :day,
                     :day_of_week, :day_name, :is_weekend, :season)
                """
            )
        else:
            stmt = text(
                """
                INSERT OR IGNORE INTO dim_date
                    (date_id, full_date, year, quarter, month, month_name, day,
                     day_of_week, day_name, is_weekend, season)
                VALUES
                    (:date_id, :full_date, :year, :quarter, :month, :month_name, :day,
                     :day_of_week, :day_name, :is_weekend, :season)
                """
            )
        conn.execute(stmt, records)

    return len(records)


def get_incremental_start_dates(
    engine: Engine,
    fallback_start: date,
    overlap_days: int = 1,
    cities: Optional[List[CityConfig]] = None,
) -> Tuple[Dict[str, date], Dict[str, Optional[datetime]]]:
    """Return per-city start dates and current MAX(reading_timestamp) watermarks.

    Subtrahend `overlap_days` provides a small safety overlap so recently revised
    Open-Meteo hours are cleanly updated via idempotent upsert.
    """
    target_cities = cities if cities is not None else INDIAN_CITIES
    watermarks: Dict[str, Optional[datetime]] = {c.city_name: None for c in target_cities}

    with engine.connect() as conn:
        stmt = (
            select(
                dim_city_table.c.city_name,
                func.max(fact_readings_table.c.reading_timestamp),
            )
            .select_from(dim_city_table.outerjoin(fact_readings_table, dim_city_table.c.city_id == fact_readings_table.c.city_id))
            .group_by(dim_city_table.c.city_name)
        )
        for city_name, max_ts in conn.execute(stmt).all():
            if max_ts is not None:
                if isinstance(max_ts, str):
                    max_ts = datetime.fromisoformat(max_ts)
                watermarks[city_name] = max_ts

    start_dates: Dict[str, date] = {}
    for city in target_cities:
        wm = watermarks.get(city.city_name)
        if wm is None:
            start_dates[city.city_name] = fallback_start
        else:
            start_dates[city.city_name] = wm.date() - timedelta(days=overlap_days)

    return start_dates, watermarks


def load_readings(
    engine: Engine,
    clean_df: pd.DataFrame,
    watermarks: Optional[Dict[str, Optional[datetime]]] = None,
    batch_size: int = 500,
) -> Dict[str, int]:
    """Idempotently upsert cleaned readings into fact_air_quality_readings.

    Returns counts of total prepared rows, estimated new rows (strictly after watermark),
    and existing rows refreshed.
    """
    if clean_df.empty:
        return {"rows_prepared": 0, "rows_new": 0, "rows_updated": 0, "dates_ensured": 0}

    city_map = seed_dim_city(engine)
    dates_ensured = upsert_dim_date(engine, clean_df["full_date"].tolist())

    use_mysql = is_mysql(engine)
    rows_new = 0
    records: List[Dict[str, Any]] = []
    for row in clean_df.to_dict(orient="records"):
        city_name = row["city_name"]
        if city_name not in city_map:
            logger.warning("Skipping unknown city %s", city_name)
            continue
        ts = row["reading_timestamp"]
        if isinstance(ts, pd.Timestamp):
            ts_py = ts.to_pydatetime()
        else:
            ts_py = pd.to_datetime(ts).to_pydatetime()

        wm = watermarks.get(city_name) if watermarks else None
        if wm is None or ts_py > wm:
            rows_new += 1

        records.append(
            {
                "city_id": city_map[city_name],
                "date_id": int(row["date_id"]),
                "reading_timestamp": ts_py if use_mysql else ts_py.strftime("%Y-%m-%d %H:%M:%S"),
                "hour_of_day": int(row["hour_of_day"]),
                "pm2_5": _clean_none(row.get("pm2_5")),
                "pm10": _clean_none(row.get("pm10")),
                "no2": _clean_none(row.get("no2")),
                "so2": _clean_none(row.get("so2")),
                "o3": _clean_none(row.get("o3")),
                "co": _clean_none(row.get("co")),
                "us_aqi": int(row["us_aqi"]) if _clean_none(row.get("us_aqi")) is not None else None,
                "european_aqi": (
                    int(row["european_aqi"]) if _clean_none(row.get("european_aqi")) is not None else None
                ),
                "aqi_category": str(row.get("aqi_category", "Unknown")),
                "temperature_c": _clean_none(row.get("temperature_c")),
                "humidity_pct": _clean_none(row.get("humidity_pct")),
                "wind_speed_kmh": _clean_none(row.get("wind_speed_kmh")),
                "wind_direction_deg": _clean_none(row.get("wind_direction_deg")),
                "precipitation_mm": _clean_none(row.get("precipitation_mm")),
                "pressure_hpa": _clean_none(row.get("pressure_hpa")),
                "is_unhealthy": int(row.get("is_unhealthy", 0)),
            }
        )

    if is_mysql(engine):
        upsert_sql = text(
            """
            INSERT INTO fact_air_quality_readings (
                city_id, date_id, reading_timestamp, hour_of_day,
                pm2_5, pm10, no2, so2, o3, co, us_aqi, european_aqi, aqi_category,
                temperature_c, humidity_pct, wind_speed_kmh, wind_direction_deg,
                precipitation_mm, pressure_hpa, is_unhealthy
            ) VALUES (
                :city_id, :date_id, :reading_timestamp, :hour_of_day,
                :pm2_5, :pm10, :no2, :so2, :o3, :co, :us_aqi, :european_aqi, :aqi_category,
                :temperature_c, :humidity_pct, :wind_speed_kmh, :wind_direction_deg,
                :precipitation_mm, :pressure_hpa, :is_unhealthy
            )
            ON DUPLICATE KEY UPDATE
                date_id = VALUES(date_id),
                hour_of_day = VALUES(hour_of_day),
                pm2_5 = VALUES(pm2_5),
                pm10 = VALUES(pm10),
                no2 = VALUES(no2),
                so2 = VALUES(so2),
                o3 = VALUES(o3),
                co = VALUES(co),
                us_aqi = VALUES(us_aqi),
                european_aqi = VALUES(european_aqi),
                aqi_category = VALUES(aqi_category),
                temperature_c = VALUES(temperature_c),
                humidity_pct = VALUES(humidity_pct),
                wind_speed_kmh = VALUES(wind_speed_kmh),
                wind_direction_deg = VALUES(wind_direction_deg),
                precipitation_mm = VALUES(precipitation_mm),
                pressure_hpa = VALUES(pressure_hpa),
                is_unhealthy = VALUES(is_unhealthy)
            """
        )
    else:
        upsert_sql = text(
            """
            INSERT INTO fact_air_quality_readings (
                city_id, date_id, reading_timestamp, hour_of_day,
                pm2_5, pm10, no2, so2, o3, co, us_aqi, european_aqi, aqi_category,
                temperature_c, humidity_pct, wind_speed_kmh, wind_direction_deg,
                precipitation_mm, pressure_hpa, is_unhealthy
            ) VALUES (
                :city_id, :date_id, :reading_timestamp, :hour_of_day,
                :pm2_5, :pm10, :no2, :so2, :o3, :co, :us_aqi, :european_aqi, :aqi_category,
                :temperature_c, :humidity_pct, :wind_speed_kmh, :wind_direction_deg,
                :precipitation_mm, :pressure_hpa, :is_unhealthy
            )
            ON CONFLICT(city_id, reading_timestamp) DO UPDATE SET
                date_id = excluded.date_id,
                hour_of_day = excluded.hour_of_day,
                pm2_5 = excluded.pm2_5,
                pm10 = excluded.pm10,
                no2 = excluded.no2,
                so2 = excluded.so2,
                o3 = excluded.o3,
                co = excluded.co,
                us_aqi = excluded.us_aqi,
                european_aqi = excluded.european_aqi,
                aqi_category = excluded.aqi_category,
                temperature_c = excluded.temperature_c,
                humidity_pct = excluded.humidity_pct,
                wind_speed_kmh = excluded.wind_speed_kmh,
                wind_direction_deg = excluded.wind_direction_deg,
                precipitation_mm = excluded.precipitation_mm,
                pressure_hpa = excluded.pressure_hpa,
                is_unhealthy = excluded.is_unhealthy
            """
        )

    with engine.begin() as conn:
        for i in range(0, len(records), batch_size):
            conn.execute(upsert_sql, records[i : i + batch_size])

    rows_updated = len(records) - rows_new
    logger.info(
        "Loaded %d records into fact_air_quality_readings (new=%d, refreshed=%d, dates_ensured=%d)",
        len(records),
        rows_new,
        rows_updated,
        dates_ensured,
    )
    return {
        "rows_prepared": len(records),
        "rows_new": rows_new,
        "rows_updated": rows_updated,
        "dates_ensured": dates_ensured,
    }


def start_pipeline_run(engine: Engine, run_mode: str) -> int:
    with engine.begin() as conn:
        res = conn.execute(
            pipeline_runs_table.insert().values(
                run_mode=run_mode,
                started_at=datetime.now(timezone.utc).replace(tzinfo=None),
                status="RUNNING",
                rows_extracted=0,
                rows_cleaned=0,
                rows_quarantined=0,
                rows_loaded=0,
                quality_passed=0,
            )
        )
        return int(res.inserted_primary_key[0])


def finish_pipeline_run(
    engine: Engine,
    run_id: int,
    status: str,
    rows_extracted: int = 0,
    rows_cleaned: int = 0,
    rows_quarantined: int = 0,
    rows_loaded: int = 0,
    quality_passed: bool = False,
    quality_report: Optional[Dict[str, Any]] = None,
    error_message: Optional[str] = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            pipeline_runs_table.update()
            .where(pipeline_runs_table.c.run_id == run_id)
            .values(
                finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
                status=status,
                rows_extracted=rows_extracted,
                rows_cleaned=rows_cleaned,
                rows_quarantined=rows_quarantined,
                rows_loaded=rows_loaded,
                quality_passed=1 if quality_passed else 0,
                quality_report_json=json.dumps(quality_report) if quality_report else None,
                error_message=error_message,
            )
        )


def save_daily_summary(
    engine: Engine,
    summary_date: date,
    provider: str,
    summary_text: str,
    highlights: Optional[Dict[str, Any]] = None,
) -> None:
    highlights_json = json.dumps(highlights) if highlights else None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with engine.begin() as conn:
        if is_mysql(engine):
            conn.execute(
                text(
                    """
                    INSERT INTO daily_summaries (summary_date, provider, summary_text, highlights_json, created_at)
                    VALUES (:summary_date, :provider, :summary_text, :highlights_json, :created_at)
                    ON DUPLICATE KEY UPDATE
                        provider = VALUES(provider),
                        summary_text = VALUES(summary_text),
                        highlights_json = VALUES(highlights_json),
                        created_at = VALUES(created_at)
                    """
                ),
                {
                    "summary_date": summary_date.isoformat(),
                    "provider": provider,
                    "summary_text": summary_text,
                    "highlights_json": highlights_json,
                    "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
        else:
            conn.execute(
                text(
                    """
                    INSERT INTO daily_summaries (summary_date, provider, summary_text, highlights_json, created_at)
                    VALUES (:summary_date, :provider, :summary_text, :highlights_json, :created_at)
                    ON CONFLICT(summary_date) DO UPDATE SET
                        provider = excluded.provider,
                        summary_text = excluded.summary_text,
                        highlights_json = excluded.highlights_json,
                        created_at = excluded.created_at
                    """
                ),
                {
                    "summary_date": summary_date.isoformat(),
                    "provider": provider,
                    "summary_text": summary_text,
                    "highlights_json": highlights_json,
                    "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
