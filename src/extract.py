"""Extract hourly air quality and weather data for 10 Indian cities from Open-Meteo APIs.

Raw API responses are persisted unmodified as JSON files under data/raw/YYYY-MM-DD/
alongside a manifest.json summarizing each request for full auditability and replay.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from config.settings import (
    AIR_QUALITY_HOURLY_PARAMS,
    INDIAN_CITIES,
    OPEN_METEO_AIR_QUALITY_URL,
    OPEN_METEO_WEATHER_ARCHIVE_URL,
    OPEN_METEO_WEATHER_FORECAST_URL,
    RAW_DATA_DIR,
    WEATHER_ARCHIVE_LAG_DAYS,
    WEATHER_HOURLY_PARAMS,
    CityConfig,
)

logger = logging.getLogger(__name__)


def _request_json_with_retry(
    session: requests.Session,
    url: str,
    params: Dict[str, Any],
    max_retries: int = 3,
    backoff_seconds: float = 2.0,
    timeout: int = 30,
) -> Tuple[Dict[str, Any], int]:
    """Perform a GET request with exponential backoff for transient errors."""
    last_error: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(
                    f"Transient HTTP {response.status_code}: {response.text[:200]}",
                    response=response,
                )
            response.raise_for_status()
            return response.json(), response.status_code
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < max_retries:
                sleep_time = backoff_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "Request attempt %d/%d failed for %s (%s); retrying in %.1fs",
                    attempt,
                    max_retries,
                    url,
                    exc,
                    sleep_time,
                )
                time.sleep(sleep_time)
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_error}")


def _split_weather_date_ranges(
    start_date: date,
    end_date: date,
    lag_days: int = WEATHER_ARCHIVE_LAG_DAYS,
) -> List[Tuple[str, date, date]]:
    """Split weather date range between archive API (older) and forecast API (recent).

    Open-Meteo's ERA5 archive API typically lags ~5 days behind real time, while
    the forecast API serves recent history cleanly without lag.
    """
    today = datetime.now(timezone.utc).date()
    cutoff = today - timedelta(days=lag_days)
    ranges: List[Tuple[str, date, date]] = []

    if start_date < cutoff:
        archive_end = min(end_date, cutoff - timedelta(days=1))
        if archive_end >= start_date:
            ranges.append((OPEN_METEO_WEATHER_ARCHIVE_URL, start_date, archive_end))

    if end_date >= cutoff:
        forecast_start = max(start_date, cutoff)
        if forecast_start <= end_date:
            ranges.append((OPEN_METEO_WEATHER_FORECAST_URL, forecast_start, end_date))

    return ranges


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


def fetch_city_air_quality(
    session: requests.Session,
    city: CityConfig,
    start_date: date,
    end_date: date,
) -> Tuple[Dict[str, Any], int, str]:
    params = {
        "latitude": city.latitude,
        "longitude": city.longitude,
        "hourly": ",".join(AIR_QUALITY_HOURLY_PARAMS),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "timezone": city.timezone,
    }
    payload, status_code = _request_json_with_retry(session, OPEN_METEO_AIR_QUALITY_URL, params)
    return payload, status_code, OPEN_METEO_AIR_QUALITY_URL


def fetch_city_weather_chunks(
    session: requests.Session,
    city: CityConfig,
    start_date: date,
    end_date: date,
) -> List[Tuple[Dict[str, Any], int, str, date, date]]:
    results: List[Tuple[Dict[str, Any], int, str, date, date]] = []
    for url, chunk_start, chunk_end in _split_weather_date_ranges(start_date, end_date):
        params = {
            "latitude": city.latitude,
            "longitude": city.longitude,
            "hourly": ",".join(WEATHER_HOURLY_PARAMS),
            "start_date": chunk_start.isoformat(),
            "end_date": chunk_end.isoformat(),
            "timezone": city.timezone,
        }
        payload, status_code = _request_json_with_retry(session, url, params)
        results.append((payload, status_code, url, chunk_start, chunk_end))
    return results


def extract_all_cities(
    start_date: date,
    end_date: date,
    city_start_dates: Optional[Dict[str, date]] = None,
    cities: Optional[List[CityConfig]] = None,
    output_dir: Optional[Path] = None,
    request_delay_sec: float = 0.25,
) -> Dict[str, Any]:
    """Fetch AQ + weather JSON payloads for all configured cities and persist raw files.

    Args:
        start_date: Default start date (used if city not in city_start_dates).
        end_date: Inclusive end date to fetch.
        city_start_dates: Optional per-city start dates for incremental loading.
        cities: Optional override list of CityConfig objects.
        output_dir: Optional directory for raw files; defaults to data/raw/YYYY-MM-DD/.
        request_delay_sec: Polite delay between cities to respect free API rate limits.

    Returns:
        Manifest dictionary describing all saved raw files and extracted row counts.
    """
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) cannot be after end_date ({end_date})")

    target_cities = cities if cities is not None else INDIAN_CITIES
    run_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")
    raw_dir = output_dir or (RAW_DATA_DIR / datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    raw_dir.mkdir(parents=True, exist_ok=True)

    manifest: Dict[str, Any] = {
        "run_stamp": run_stamp,
        "extracted_at_utc": datetime.now(timezone.utc).isoformat(),
        "default_start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "raw_dir": str(raw_dir),
        "total_aq_rows": 0,
        "total_weather_rows": 0,
        "cities": [],
        "errors": [],
    }

    with requests.Session() as session:
        session.headers.update({"User-Agent": "IndianAirQualityPipeline/1.0"})

        for idx, city in enumerate(target_cities):
            c_start = (
                city_start_dates.get(city.city_name, start_date)
                if city_start_dates
                else start_date
            )
            if c_start > end_date:
                logger.info("Skipping %s: already up to date (start %s > end %s)", city.city_name, c_start, end_date)
                continue

            logger.info("Extracting %s (%s to %s)...", city.city_name, c_start, end_date)
            city_record: Dict[str, Any] = {
                "city_name": city.city_name,
                "slug": city.slug,
                "start_date": c_start.isoformat(),
                "end_date": end_date.isoformat(),
                "air_quality_file": None,
                "air_quality_rows": 0,
                "weather_files": [],
                "weather_rows": 0,
            }

            try:
                aq_payload, aq_status, aq_url = fetch_city_air_quality(session, city, c_start, end_date)
                aq_path = raw_dir / f"{city.slug}_air_quality_{c_start.isoformat()}_to_{end_date.isoformat()}.json"
                _write_json(aq_path, aq_payload)
                aq_rows = len(aq_payload.get("hourly", {}).get("time", []))
                city_record["air_quality_file"] = str(aq_path)
                city_record["air_quality_status"] = aq_status
                city_record["air_quality_url"] = aq_url
                city_record["air_quality_rows"] = aq_rows
                manifest["total_aq_rows"] += aq_rows

                weather_chunks = fetch_city_weather_chunks(session, city, c_start, end_date)
                for chunk_idx, (w_payload, w_status, w_url, ch_start, ch_end) in enumerate(weather_chunks, start=1):
                    source_tag = "archive" if "archive" in w_url else "forecast"
                    w_path = raw_dir / (
                        f"{city.slug}_weather_{source_tag}_{ch_start.isoformat()}_to_{ch_end.isoformat()}.json"
                    )
                    _write_json(w_path, w_payload)
                    w_rows = len(w_payload.get("hourly", {}).get("time", []))
                    city_record["weather_files"].append(
                        {
                            "path": str(w_path),
                            "source": source_tag,
                            "status": w_status,
                            "url": w_url,
                            "rows": w_rows,
                            "chunk": chunk_idx,
                        }
                    )
                    city_record["weather_rows"] += w_rows
                    manifest["total_weather_rows"] += w_rows

                manifest["cities"].append(city_record)
            except Exception as exc:
                logger.exception("Failed extracting data for %s", city.city_name)
                manifest["errors"].append({"city_name": city.city_name, "error": str(exc)})

            if idx < len(target_cities) - 1 and request_delay_sec > 0:
                time.sleep(request_delay_sec)

    manifest_path = raw_dir / "manifest.json"
    _write_json(manifest_path, manifest)
    manifest["manifest_path"] = str(manifest_path)

    logger.info(
        "Extraction complete: %d cities, %d AQ rows, %d weather rows, %d errors -> %s",
        len(manifest["cities"]),
        manifest["total_aq_rows"],
        manifest["total_weather_rows"],
        len(manifest["errors"]),
        manifest_path,
    )
    return manifest
