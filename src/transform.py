"""Transform and clean raw Open-Meteo JSON payloads using Pandas.

Outputs:
  1. raw_merged_df — raw joined dataset (for accurate pre-clean quality auditing)
  2. clean_df      — deduplicated, type-cast, bounds-validated dataset ready for MySQL
  3. quarantine_df — rows excluded due to impossible readings, with explicit reasons
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from config.settings import (
    PROCESSED_DATA_DIR,
    UNHEALTHY_PM25_NAAQS_THRESHOLD,
    UNHEALTHY_US_AQI_THRESHOLD,
    VALUE_BOUNDS,
    classify_us_aqi,
    get_indian_season,
)

logger = logging.getLogger(__name__)

# Rename Open-Meteo field names to clean star-schema column names
AQ_COLUMN_MAP: Dict[str, str] = {
    "time": "reading_timestamp",
    "pm2_5": "pm2_5",
    "pm10": "pm10",
    "carbon_monoxide": "co",
    "nitrogen_dioxide": "no2",
    "sulphur_dioxide": "so2",
    "ozone": "o3",
    "us_aqi": "us_aqi",
    "european_aqi": "european_aqi",
}

WEATHER_COLUMN_MAP: Dict[str, str] = {
    "time": "reading_timestamp",
    "temperature_2m": "temperature_c",
    "relative_humidity_2m": "humidity_pct",
    "wind_speed_10m": "wind_speed_kmh",
    "wind_direction_10m": "wind_direction_deg",
    "precipitation": "precipitation_mm",
    "surface_pressure": "pressure_hpa",
}

NUMERIC_COLUMNS: List[str] = list(VALUE_BOUNDS.keys())
AQ_VALUE_COLUMNS: List[str] = ["pm2_5", "pm10", "no2", "so2", "o3", "co", "us_aqi", "european_aqi"]
WEATHER_VALUE_COLUMNS: List[str] = [
    "temperature_c",
    "humidity_pct",
    "wind_speed_kmh",
    "wind_direction_deg",
    "precipitation_mm",
    "pressure_hpa",
]


@dataclass
class TransformResult:
    raw_merged_df: pd.DataFrame
    clean_df: pd.DataFrame
    quarantine_df: pd.DataFrame
    duplicates_removed: int
    all_null_aq_dropped: int
    future_rows_dropped: int
    processed_csv_path: Optional[Path] = None


def _load_hourly_dataframe(json_path: Path, column_map: Dict[str, str]) -> pd.DataFrame:
    with json_path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    hourly = payload.get("hourly", {})
    if not hourly or "time" not in hourly:
        return pd.DataFrame(columns=list(column_map.values()))
    df = pd.DataFrame(hourly)
    keep_cols = [c for c in column_map if c in df.columns]
    df = df[keep_cols].rename(columns=column_map)
    for target_col in column_map.values():
        if target_col not in df.columns:
            df[target_col] = np.nan
    return df[list(column_map.values())]


def find_impossible_reading_reasons(df: pd.DataFrame) -> pd.Series:
    """Return a semicolon-joined string of rule violations per row (empty if valid)."""
    if df.empty:
        return pd.Series(dtype="object")

    reasons = pd.Series("", index=df.index, dtype="object")

    def _append_reason(mask: pd.Series, label: str) -> None:
        hit = mask.fillna(False)
        if hit.any():
            reasons.loc[hit] = reasons.loc[hit].apply(
                lambda s: f"{s}; {label}" if s else label
            )

    for col, (low, high) in VALUE_BOUNDS.items():
        if col in df.columns:
            numeric_vals = pd.to_numeric(df[col], errors="coerce")
            _append_reason(numeric_vals < low, f"{col} < {low}")
            _append_reason(numeric_vals > high, f"{col} > {high}")

    # Physical cross-check: PM2.5 should not materially exceed PM10 (10% rounding tolerance)
    if {"pm2_5", "pm10"}.issubset(df.columns):
        pm25 = pd.to_numeric(df["pm2_5"], errors="coerce")
        pm10 = pd.to_numeric(df["pm10"], errors="coerce")
        cross_bad = pm25.notna() & pm10.notna() & (pm10 > 0) & (pm25 > pm10 * 1.15 + 2.0)
        _append_reason(cross_bad, "pm2_5 exceeds pm10")

    return reasons


def build_raw_merged_from_manifest(manifest: Dict[str, Any]) -> pd.DataFrame:
    """Read raw JSON files listed in an extraction manifest and join AQ + weather."""
    city_frames: List[pd.DataFrame] = []

    for city_entry in manifest.get("cities", []):
        city_name = city_entry["city_name"]
        aq_file = city_entry.get("air_quality_file")
        if not aq_file or not Path(aq_file).exists():
            logger.warning("Missing AQ raw file for %s", city_name)
            continue

        aq_df = _load_hourly_dataframe(Path(aq_file), AQ_COLUMN_MAP)

        weather_parts: List[pd.DataFrame] = []
        for wf in city_entry.get("weather_files", []):
            wf_path = Path(wf["path"])
            if wf_path.exists():
                weather_parts.append(_load_hourly_dataframe(wf_path, WEATHER_COLUMN_MAP))

        if weather_parts:
            weather_df = pd.concat(weather_parts, ignore_index=True)
            # Collapse overlapping timestamps across archive/forecast chunks
            weather_df = weather_df.groupby("reading_timestamp", as_index=False).first()
            merged = aq_df.merge(weather_df, on="reading_timestamp", how="left")
        else:
            merged = aq_df.copy()
            for col in WEATHER_VALUE_COLUMNS:
                merged[col] = np.nan

        merged.insert(0, "city_name", city_name)
        city_frames.append(merged)

    if not city_frames:
        return pd.DataFrame(
            columns=["city_name", "reading_timestamp"] + AQ_VALUE_COLUMNS + WEATHER_VALUE_COLUMNS
        )

    return pd.concat(city_frames, ignore_index=True)


def clean_dataframe(
    raw_df: pd.DataFrame,
    drop_future_hours: bool = True,
    max_timestamp: Optional[pd.Timestamp] = None,
) -> TransformResult:
    """Clean, validate, enrich, and split a raw merged DataFrame into clean + quarantine."""
    if raw_df.empty:
        empty = raw_df.copy()
        return TransformResult(
            raw_merged_df=raw_df,
            clean_df=empty,
            quarantine_df=empty,
            duplicates_removed=0,
            all_null_aq_dropped=0,
            future_rows_dropped=0,
        )

    df = raw_df.copy()
    df["city_name"] = df["city_name"].astype(str).str.strip()
    df["reading_timestamp"] = pd.to_datetime(df["reading_timestamp"], errors="coerce")

    # Convert numeric columns safely
    for col in NUMERIC_COLUMNS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # Drop invalid timestamps before dedup
    invalid_ts_mask = df["reading_timestamp"].isna()
    bad_ts_df = df.loc[invalid_ts_mask].copy()
    if not bad_ts_df.empty:
        bad_ts_df["quarantine_reason"] = "invalid reading_timestamp"
    df = df.loc[~invalid_ts_mask].copy()

    # Drop future forecast hours (Open-Meteo returns full day up to 23:00)
    future_rows_dropped = 0
    if drop_future_hours:
        cutoff = (
            max_timestamp
            if max_timestamp is not None
            else pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).floor("h")
        )
        future_mask = df["reading_timestamp"] > cutoff
        future_rows_dropped = int(future_mask.sum())
        df = df.loc[~future_mask].copy()

    # Deduplicate on (city_name, reading_timestamp), preferring rows with fewer nulls
    before_dedup = len(df)
    df["_non_null_score"] = df[AQ_VALUE_COLUMNS].notna().sum(axis=1)
    df = (
        df.sort_values(["city_name", "reading_timestamp", "_non_null_score"], ascending=[True, True, False])
        .drop_duplicates(subset=["city_name", "reading_timestamp"], keep="first")
        .drop(columns=["_non_null_score"])
        .reset_index(drop=True)
    )
    duplicates_removed = before_dedup - len(df)

    # Drop rows where ALL air quality measurements are missing (e.g. unpopulated trailing hours)
    all_null_aq_mask = df[AQ_VALUE_COLUMNS].isna().all(axis=1)
    all_null_aq_dropped = int(all_null_aq_mask.sum())
    df = df.loc[~all_null_aq_mask].copy()

    # Detect impossible readings and quarantine them instead of loading corrupted values
    reasons = find_impossible_reading_reasons(df)
    impossible_mask = reasons != ""
    quarantine_rows = df.loc[impossible_mask].copy()
    quarantine_rows["quarantine_reason"] = reasons.loc[impossible_mask]
    quarantine_df = (
        pd.concat([bad_ts_df, quarantine_rows], ignore_index=True)
        if not bad_ts_df.empty
        else quarantine_rows.reset_index(drop=True)
    )

    clean_df = df.loc[~impossible_mask].copy().reset_index(drop=True)

    # Light rounding for consistent storage and precision
    for col in ["pm2_5", "pm10", "no2", "so2", "o3", "co", "temperature_c", "humidity_pct", "wind_speed_kmh", "precipitation_mm", "pressure_hpa"]:
        if col in clean_df.columns:
            clean_df[col] = clean_df[col].round(2)
    if "wind_direction_deg" in clean_df.columns:
        clean_df["wind_direction_deg"] = clean_df["wind_direction_deg"].round(1)
    for col in ["us_aqi", "european_aqi"]:
        if col in clean_df.columns:
            clean_df[col] = clean_df[col].round(0)

    # Enrich with star-schema derived columns
    clean_df["date_id"] = clean_df["reading_timestamp"].dt.strftime("%Y%m%d").astype(int)
    clean_df["full_date"] = clean_df["reading_timestamp"].dt.date
    clean_df["hour_of_day"] = clean_df["reading_timestamp"].dt.hour.astype(int)
    clean_df["season"] = clean_df["reading_timestamp"].dt.month.map(get_indian_season)
    clean_df["aqi_category"] = clean_df["us_aqi"].apply(
        lambda v: classify_us_aqi(None if pd.isna(v) else float(v))
    )
    clean_df["is_unhealthy"] = (
        (clean_df["us_aqi"].fillna(0) >= UNHEALTHY_US_AQI_THRESHOLD)
        | (clean_df["pm2_5"].fillna(0) > UNHEALTHY_PM25_NAAQS_THRESHOLD)
    ).astype(int)

    # Sort deterministically
    clean_df = clean_df.sort_values(["city_name", "reading_timestamp"]).reset_index(drop=True)

    return TransformResult(
        raw_merged_df=raw_df,
        clean_df=clean_df,
        quarantine_df=quarantine_df,
        duplicates_removed=duplicates_removed,
        all_null_aq_dropped=all_null_aq_dropped,
        future_rows_dropped=future_rows_dropped,
    )


def transform_from_manifest(
    manifest: Dict[str, Any],
    save_processed: bool = True,
    processed_dir: Optional[Path] = None,
    drop_future_hours: bool = True,
) -> TransformResult:
    """End-to-end transform from an extraction manifest dict."""
    raw_merged = build_raw_merged_from_manifest(manifest)
    result = clean_dataframe(raw_merged, drop_future_hours=drop_future_hours)

    if save_processed:
        out_dir = processed_dir or PROCESSED_DATA_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        run_stamp = manifest.get("run_stamp", "latest")
        csv_path = out_dir / f"air_quality_clean_{run_stamp}.csv"
        result.clean_df.to_csv(csv_path, index=False)
        result.processed_csv_path = csv_path
        if not result.quarantine_df.empty:
            q_path = out_dir / f"air_quality_quarantine_{run_stamp}.csv"
            result.quarantine_df.to_csv(q_path, index=False)
            logger.warning("Saved %d quarantined rows to %s", len(result.quarantine_df), q_path)

    logger.info(
        "Transform complete: %d raw -> %d clean (%d dupes removed, %d all-null dropped, %d future dropped, %d quarantined)",
        len(result.raw_merged_df),
        len(result.clean_df),
        result.duplicates_removed,
        result.all_null_aq_dropped,
        result.future_rows_dropped,
        len(result.quarantine_df),
    )
    return result
