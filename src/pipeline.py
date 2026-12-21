"""Main CLI orchestrator for the Indian Cities Air Quality Monitoring Pipeline.

Usage:
  python -m src.pipeline                           # Incremental daily run (default)
  python -m src.pipeline --mode backfill --days 30 # Initial historical backfill
  python -m src.pipeline --mode incremental --days 7
  python -m src.pipeline --offline-manifest data/raw/2026-12-21/manifest.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from config.settings import (
    INDIAN_CITIES,
    LOG_LEVEL,
    PIPELINE_BACKFILL_DAYS,
    PIPELINE_OVERLAP_DAYS,
    QUALITY_STRICT,
)
from src.ai_summary import generate_and_store_daily_summary
from src.db import check_connection, get_engine
from src.extract import extract_all_cities
from src.load import (
    finish_pipeline_run,
    get_incremental_start_dates,
    initialize_schema,
    load_readings,
    seed_dim_city,
    start_pipeline_run,
)
from src.quality import run_quality_checks
from src.transform import transform_from_manifest


def _configure_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, LOG_LEVEL, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def run_pipeline(
    mode: str = "incremental",
    days: int = PIPELINE_BACKFILL_DAYS,
    overlap_days: int = PIPELINE_OVERLAP_DAYS,
    database_url: Optional[str] = None,
    offline_manifest: Optional[Path] = None,
    skip_summary: bool = False,
    strict_quality: bool = QUALITY_STRICT,
) -> Dict[str, Any]:
    """Execute Extract -> Transform -> Quality Check -> Load -> (Optional) Summary."""
    logger = logging.getLogger(__name__)
    engine = get_engine(database_url=database_url)
    check_connection(engine)
    initialize_schema(engine)
    seed_dim_city(engine)

    run_id = start_pipeline_run(engine, run_mode=mode)
    logger.info("Started pipeline run_id=%d (mode=%s, dialect=%s)", run_id, mode, engine.dialect.name)

    try:
        today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        end_date = today_ist
        fallback_start = end_date - timedelta(days=days - 1)

        watermarks = None
        if offline_manifest is not None:
            logger.info("Replaying extraction from offline manifest: %s", offline_manifest)
            with offline_manifest.open("r", encoding="utf-8") as fh:
                manifest = json.load(fh)
        else:
            city_start_dates = None
            if mode == "incremental":
                city_start_dates, watermarks = get_incremental_start_dates(
                    engine=engine,
                    fallback_start=fallback_start,
                    overlap_days=overlap_days,
                )
                logger.info("Incremental start dates computed from DB watermarks (overlap=%dd)", overlap_days)

            manifest = extract_all_cities(
                start_date=fallback_start,
                end_date=end_date,
                city_start_dates=city_start_dates,
            )

            if not manifest["cities"]:
                raise RuntimeError(f"Extraction returned zero cities. Errors: {manifest['errors']}")

        # Transform & clean with Pandas
        transform_result = transform_from_manifest(manifest, save_processed=True)

        # Validate data quality
        expected_cities = [c.city_name for c in INDIAN_CITIES]
        if offline_manifest is not None:
            expected_cities = [c["city_name"] for c in manifest.get("cities", [])]
        quality_report = run_quality_checks(transform_result, expected_cities=expected_cities)

        if strict_quality and not quality_report["overall_passed"]:
            finish_pipeline_run(
                engine=engine,
                run_id=run_id,
                status="FAILED",
                rows_extracted=len(transform_result.raw_merged_df),
                rows_cleaned=len(transform_result.clean_df),
                rows_quarantined=len(transform_result.quarantine_df),
                rows_loaded=0,
                quality_passed=False,
                quality_report=quality_report,
                error_message="Strict quality gate failed; aborted load.",
            )
            raise RuntimeError("Data quality checks failed under QUALITY_STRICT=true.")

        # Load into star schema
        load_stats = load_readings(engine, transform_result.clean_df, watermarks=watermarks)

        # Optional AI / rule-based daily summary
        summary_result = None
        if not skip_summary:
            try:
                summary_result = generate_and_store_daily_summary(engine)
            except Exception as exc:
                logger.warning("Daily summary step failed (non-fatal): %s", exc)

        finish_pipeline_run(
            engine=engine,
            run_id=run_id,
            status="SUCCESS",
            rows_extracted=len(transform_result.raw_merged_df),
            rows_cleaned=len(transform_result.clean_df),
            rows_quarantined=len(transform_result.quarantine_df),
            rows_loaded=load_stats["rows_new"],
            quality_passed=quality_report["overall_passed"],
            quality_report=quality_report,
        )

        logger.info(
            "Pipeline run_id=%d SUCCESS | raw=%d, clean=%d, quarantined=%d, new_loaded=%d, quality_passed=%s",
            run_id,
            len(transform_result.raw_merged_df),
            len(transform_result.clean_df),
            len(transform_result.quarantine_df),
            load_stats["rows_new"],
            quality_report["overall_passed"],
        )
        return {
            "run_id": run_id,
            "status": "SUCCESS",
            "manifest": manifest,
            "quality_report": quality_report,
            "load_stats": load_stats,
            "summary": summary_result,
        }

    except Exception as exc:
        logger.exception("Pipeline run_id=%d FAILED", run_id)
        finish_pipeline_run(
            engine=engine,
            run_id=run_id,
            status="FAILED",
            error_message=str(exc),
        )
        raise


def main() -> int:
    _configure_logging()
    parser = argparse.ArgumentParser(
        description="Indian Cities Air Quality Monitoring ETL Pipeline"
    )
    parser.add_argument(
        "--mode",
        choices=["incremental", "backfill"],
        default="incremental",
        help="incremental loads only new rows since last DB watermark; backfill fetches full window",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=PIPELINE_BACKFILL_DAYS,
        help="Number of days to fetch for backfill or empty-DB initialization (default: 30)",
    )
    parser.add_argument(
        "--overlap-days",
        type=int,
        default=PIPELINE_OVERLAP_DAYS,
        help="Safety overlap days in incremental mode for revised API readings (default: 1)",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="Optional SQLAlchemy database URL override (e.g. sqlite:///data/air_quality_demo.db)",
    )
    parser.add_argument(
        "--offline-manifest",
        type=Path,
        default=None,
        help="Replay transform/quality/load from an existing raw manifest.json without calling APIs",
    )
    parser.add_argument(
        "--skip-summary",
        action="store_true",
        help="Skip generating the daily AI/rule-based summary",
    )
    parser.add_argument(
        "--strict-quality",
        action="store_true",
        default=QUALITY_STRICT,
        help="Abort database load if any data quality check fails",
    )

    args = parser.parse_args()
    run_pipeline(
        mode=args.mode,
        days=args.days,
        overlap_days=args.overlap_days,
        database_url=args.database_url,
        offline_manifest=args.offline_manifest,
        skip_summary=args.skip_summary,
        strict_quality=args.strict_quality,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
