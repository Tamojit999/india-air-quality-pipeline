"""Unit and integration tests for the Indian Cities Air Quality Monitoring Pipeline."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import func, select

from config.settings import INDIAN_CITIES, classify_us_aqi, get_indian_season
from src.ai_summary import generate_and_store_daily_summary
from src.analytics import (
    get_exceedance_days,
    get_hourly_profile,
    get_rolling_averages,
    get_trend_comparison,
    get_wind_impact,
    get_worst_cities,
)
from src.db import get_engine
from src.extract import _split_weather_date_ranges
from src.load import (
    dim_city_table,
    fact_readings_table,
    get_incremental_start_dates,
    initialize_schema,
    load_readings,
    seed_dim_city,
)
from src.quality import run_quality_checks
from src.transform import clean_dataframe


def _make_sample_raw_df() -> pd.DataFrame:
    base = pd.Timestamp("2026-12-01 00:00:00")
    rows = []
    for day in range(16):
        for hour in (0, 6, 12, 18):
            ts = base + timedelta(days=day, hours=hour)
            # Delhi gets worse in the second half; Bengaluru stays cleaner
            delhi_pm = 110.0 + (40.0 if day >= 8 else 0.0) + (15.0 if hour in (0, 6) else -10.0)
            blr_pm = 22.0 + (2.0 if hour == 18 else 0.0)
            rows.append(
                {
                    "city_name": "Delhi",
                    "reading_timestamp": ts.isoformat(),
                    "pm2_5": delhi_pm,
                    "pm10": delhi_pm * 1.6,
                    "no2": 45.0,
                    "so2": 12.0,
                    "o3": 30.0,
                    "co": 900.0,
                    "us_aqi": 180 if delhi_pm > 120 else 160,
                    "european_aqi": 90,
                    "temperature_c": 16.0,
                    "humidity_pct": 68.0,
                    "wind_speed_kmh": 4.2 if hour == 0 else 12.5,
                    "wind_direction_deg": 280.0,
                    "precipitation_mm": 0.0,
                    "pressure_hpa": 1014.0,
                }
            )
            rows.append(
                {
                    "city_name": "Bengaluru",
                    "reading_timestamp": ts.isoformat(),
                    "pm2_5": blr_pm,
                    "pm10": blr_pm * 1.7,
                    "no2": 18.0,
                    "so2": 5.0,
                    "o3": 42.0,
                    "co": 300.0,
                    "us_aqi": 72,
                    "european_aqi": 35,
                    "temperature_c": 23.0,
                    "humidity_pct": 62.0,
                    "wind_speed_kmh": 14.0,
                    "wind_direction_deg": 95.0,
                    "precipitation_mm": 0.0,
                    "pressure_hpa": 1012.0,
                }
            )
    return pd.DataFrame(rows)


def test_season_and_aqi_classification():
    assert get_indian_season(1) == "Winter"
    assert get_indian_season(4) == "Summer"
    assert get_indian_season(7) == "Monsoon"
    assert get_indian_season(10) == "Post-Monsoon"
    assert classify_us_aqi(35) == "Good"
    assert classify_us_aqi(85) == "Moderate"
    assert classify_us_aqi(175) == "Unhealthy"
    assert classify_us_aqi(350) == "Hazardous"


def test_weather_date_splitting():
    today = date.today()
    old_start = today - timedelta(days=30)
    chunks = _split_weather_date_ranges(old_start, today, lag_days=7)
    assert len(chunks) == 2
    assert "archive" in chunks[0][0]
    assert "forecast" in chunks[1][0]
    assert chunks[0][2] < chunks[1][1]


def test_clean_deduplicates_and_quarantines_impossible_readings():
    raw_df = _make_sample_raw_df().head(10).copy()

    # Duplicate row with sparser values should be dropped in favor of richer row
    sparse_dup = raw_df.iloc[0].copy()
    sparse_dup["pm10"] = np.nan
    sparse_dup["no2"] = np.nan

    # Impossible negative PM2.5
    neg_row = raw_df.iloc[1].copy()
    neg_row["reading_timestamp"] = "2026-12-05 01:00:00"
    neg_row["pm2_5"] = -12.0

    # Impossible humidity > 100
    hum_row = raw_df.iloc[2].copy()
    hum_row["reading_timestamp"] = "2026-12-05 02:00:00"
    hum_row["humidity_pct"] = 140.0

    # Cross-column violation: PM2.5 >> PM10
    cross_row = raw_df.iloc[3].copy()
    cross_row["reading_timestamp"] = "2026-12-05 03:00:00"
    cross_row["pm2_5"] = 200.0
    cross_row["pm10"] = 40.0

    augmented = pd.concat(
        [raw_df, pd.DataFrame([sparse_dup, neg_row, hum_row, cross_row])],
        ignore_index=True,
    )

    result = clean_dataframe(augmented, drop_future_hours=False)
    assert result.duplicates_removed == 1
    assert len(result.quarantine_df) == 3
    assert len(result.clean_df) == 10

    report = run_quality_checks(
        result,
        expected_cities=["Delhi", "Bengaluru"],
        save_report=False,
    )
    assert report["overall_passed"] is True
    assert report["checks"]["duplicates"]["raw_duplicates_found"] == 1
    assert report["checks"]["duplicates"]["clean_duplicates_remaining"] == 0
    assert report["checks"]["impossible_readings"]["raw_impossible_rows"] == 3
    assert report["checks"]["impossible_readings"]["clean_impossible_remaining"] == 0


def test_star_schema_load_incremental_and_analytics():
    engine = get_engine("sqlite:///:memory:")
    initialize_schema(engine)
    city_map = seed_dim_city(engine)
    assert len(city_map) == len(INDIAN_CITIES)

    raw_df = _make_sample_raw_df()
    result = clean_dataframe(raw_df, drop_future_hours=False)

    # First load (empty DB)
    stats_1 = load_readings(engine, result.clean_df)
    assert stats_1["rows_prepared"] == len(result.clean_df)
    assert stats_1["rows_new"] == len(result.clean_df)

    # Re-load identical data using watermarks -> 0 new rows, no duplicate rows stored
    start_dates, watermarks = get_incremental_start_dates(
        engine, fallback_start=date(2026, 12, 1), overlap_days=1
    )
    assert start_dates["Delhi"] == date(2026, 12, 15)
    assert start_dates["Bengaluru"] == date(2026, 12, 15)
    assert start_dates["Mumbai"] == date(2026, 12, 1)  # fallback for city with no data yet

    stats_2 = load_readings(engine, result.clean_df, watermarks=watermarks)
    assert stats_2["rows_new"] == 0

    with engine.connect() as conn:
        fact_count = conn.execute(select(func.count()).select_from(fact_readings_table)).scalar_one()
        dim_city_count = conn.execute(select(func.count()).select_from(dim_city_table)).scalar_one()
    assert fact_count == len(result.clean_df)
    assert dim_city_count == 10

    # Analytics assertions
    worst = get_worst_cities(engine)
    assert list(worst["city_name"]) == ["Delhi", "Bengaluru"]
    assert worst.iloc[0]["avg_pm2_5"] > worst.iloc[1]["avg_pm2_5"]

    exc = get_exceedance_days(engine)
    delhi_exc = exc[exc["city_name"] == "Delhi"].iloc[0]
    assert delhi_exc["days_above_naaqs_60"] == 16

    rolling = get_rolling_averages(engine)
    assert "pm2_5_rolling_7d" in rolling.columns
    assert "pm2_5_rolling_14d" in rolling.columns

    trend = get_trend_comparison(engine, window_days=7)
    delhi_trend = trend[trend["city_name"] == "Delhi"].iloc[0]
    assert delhi_trend["trend_status"] == "Worsening"

    hourly = get_hourly_profile(engine)
    assert not hourly.empty

    wind = get_wind_impact(engine)
    assert len(wind) >= 2

    # Rule-based summary (no API keys required)
    summary = generate_and_store_daily_summary(engine)
    assert summary["provider"] in ("rule_based",) or summary["provider"].startswith(("gemini:", "openai:"))
    assert "Delhi" in summary["summary_text"]
