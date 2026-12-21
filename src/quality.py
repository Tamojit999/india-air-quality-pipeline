"""Data quality validation suite for the Air Quality Monitoring Pipeline.

Checks:
  1. Missing values per column (flags critical columns exceeding threshold)
  2. Duplicate (city_name, reading_timestamp) rows in raw and cleaned data
  3. Impossible readings (range violations & PM2.5 > PM10 cross-column sanity check)
  4. City coverage & minimum freshness check
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from config.settings import (
    CRITICAL_COLUMNS,
    INDIAN_CITIES,
    MAX_CRITICAL_MISSING_PCT,
    QUALITY_REPORT_DIR,
    VALUE_BOUNDS,
)
from src.transform import TransformResult, find_impossible_reading_reasons

logger = logging.getLogger(__name__)


def _check_missing_values(df: pd.DataFrame) -> Dict[str, Any]:
    total = len(df)
    columns_report: Dict[str, Dict[str, Any]] = {}
    failing_critical: List[str] = []

    for col in VALUE_BOUNDS.keys():
        if col not in df.columns:
            columns_report[col] = {"null_count": total, "null_pct": 100.0 if total else 0.0, "critical": col in CRITICAL_COLUMNS}
            if col in CRITICAL_COLUMNS and total > 0:
                failing_critical.append(col)
            continue

        null_count = int(df[col].isna().sum())
        null_pct = round(100.0 * null_count / total, 2) if total else 0.0
        is_critical = col in CRITICAL_COLUMNS
        columns_report[col] = {
            "null_count": null_count,
            "null_pct": null_pct,
            "critical": is_critical,
        }
        if is_critical and null_pct > MAX_CRITICAL_MISSING_PCT:
            failing_critical.append(f"{col} ({null_pct}% > {MAX_CRITICAL_MISSING_PCT}%)")

    return {
        "passed": len(failing_critical) == 0,
        "threshold_pct": MAX_CRITICAL_MISSING_PCT,
        "failing_critical_columns": failing_critical,
        "columns": columns_report,
    }


def _check_duplicates(raw_df: pd.DataFrame, clean_df: pd.DataFrame) -> Dict[str, Any]:
    raw_dupes = (
        int(raw_df.duplicated(subset=["city_name", "reading_timestamp"]).sum())
        if not raw_df.empty and {"city_name", "reading_timestamp"}.issubset(raw_df.columns)
        else 0
    )
    clean_dupes = (
        int(clean_df.duplicated(subset=["city_name", "reading_timestamp"]).sum())
        if not clean_df.empty and {"city_name", "reading_timestamp"}.issubset(clean_df.columns)
        else 0
    )
    return {
        "passed": clean_dupes == 0,
        "raw_duplicates_found": raw_dupes,
        "clean_duplicates_remaining": clean_dupes,
    }


def _check_impossible_readings(
    raw_df: pd.DataFrame,
    clean_df: pd.DataFrame,
    quarantine_df: pd.DataFrame,
) -> Dict[str, Any]:
    # Audit violations inside raw data
    violation_counts: Dict[str, int] = {}
    if not raw_df.empty:
        raw_reasons = find_impossible_reading_reasons(raw_df)
        for reason_str in raw_reasons[raw_reasons != ""]:
            for item in reason_str.split("; "):
                violation_counts[item] = violation_counts.get(item, 0) + 1

    # Post-clean guarantee: 0 impossible readings remain in clean_df
    clean_remaining = 0
    if not clean_df.empty:
        clean_reasons = find_impossible_reading_reasons(clean_df)
        clean_remaining = int((clean_reasons != "").sum())

    return {
        "passed": clean_remaining == 0,
        "raw_impossible_rows": int(len(quarantine_df)),
        "clean_impossible_remaining": clean_remaining,
        "violation_breakdown": violation_counts,
    }


def _check_coverage(
    clean_df: pd.DataFrame,
    expected_cities: Optional[List[str]] = None,
) -> Dict[str, Any]:
    expected = set(expected_cities or [c.city_name for c in INDIAN_CITIES])
    present = set(clean_df["city_name"].unique()) if not clean_df.empty and "city_name" in clean_df.columns else set()
    missing_cities = sorted(expected - present)

    min_ts = None
    max_ts = None
    city_counts: Dict[str, int] = {}
    if not clean_df.empty:
        min_ts = str(clean_df["reading_timestamp"].min())
        max_ts = str(clean_df["reading_timestamp"].max())
        city_counts = {k: int(v) for k, v in clean_df["city_name"].value_counts().sort_index().items()}

    return {
        "passed": len(clean_df) > 0 and len(missing_cities) == 0,
        "expected_city_count": len(expected),
        "present_city_count": len(present),
        "missing_cities": missing_cities,
        "min_timestamp": min_ts,
        "max_timestamp": max_ts,
        "rows_per_city": city_counts,
    }


def run_quality_checks(
    result: TransformResult,
    expected_cities: Optional[List[str]] = None,
    save_report: bool = True,
    report_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute all data quality checks and optionally persist the JSON report."""
    missing_check = _check_missing_values(result.clean_df)
    duplicate_check = _check_duplicates(result.raw_merged_df, result.clean_df)
    impossible_check = _check_impossible_readings(
        result.raw_merged_df, result.clean_df, result.quarantine_df
    )
    coverage_check = _check_coverage(result.clean_df, expected_cities=expected_cities)

    overall_passed = all(
        [
            missing_check["passed"],
            duplicate_check["passed"],
            impossible_check["passed"],
            coverage_check["passed"],
        ]
    )

    report: Dict[str, Any] = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "overall_passed": overall_passed,
        "row_counts": {
            "raw_merged": int(len(result.raw_merged_df)),
            "clean": int(len(result.clean_df)),
            "quarantined": int(len(result.quarantine_df)),
            "duplicates_removed": int(result.duplicates_removed),
            "all_null_aq_dropped": int(result.all_null_aq_dropped),
            "future_rows_dropped": int(result.future_rows_dropped),
        },
        "checks": {
            "missing_values": missing_check,
            "duplicates": duplicate_check,
            "impossible_readings": impossible_check,
            "coverage": coverage_check,
        },
    }

    if save_report:
        out_dir = report_dir or QUALITY_REPORT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")
        report_path = out_dir / f"quality_report_{stamp}.json"
        with report_path.open("w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
        report["report_path"] = str(report_path)

    status_label = "PASSED" if overall_passed else "FAILED"
    logger.info(
        "Quality checks %s | clean=%d, quarantined=%d, raw_dupes=%d, missing_passed=%s, coverage=%d/%d",
        status_label,
        len(result.clean_df),
        len(result.quarantine_df),
        duplicate_check["raw_duplicates_found"],
        missing_check["passed"],
        coverage_check["present_city_count"],
        coverage_check["expected_city_count"],
    )
    return report
