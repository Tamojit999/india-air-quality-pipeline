"""Central configuration for cities, API endpoints, quality bounds, and runtime settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
PROCESSED_DATA_DIR = DATA_DIR / "processed"
QUALITY_REPORT_DIR = DATA_DIR / "quality"
SQL_DIR = BASE_DIR / "sql"

TIMEZONE = "Asia/Kolkata"

# Open-Meteo free endpoints (no API key required)
OPEN_METEO_AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
OPEN_METEO_WEATHER_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_WEATHER_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# Archive API lags ~5 days behind real time; route recent dates to forecast API
WEATHER_ARCHIVE_LAG_DAYS = 7

AIR_QUALITY_HOURLY_PARAMS: List[str] = [
    "pm10",
    "pm2_5",
    "carbon_monoxide",
    "nitrogen_dioxide",
    "sulphur_dioxide",
    "ozone",
    "european_aqi",
    "us_aqi",
]

WEATHER_HOURLY_PARAMS: List[str] = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_direction_10m",
    "precipitation",
    "surface_pressure",
]


@dataclass(frozen=True)
class CityConfig:
    city_name: str
    state: str
    region: str
    latitude: float
    longitude: float
    population_millions: float
    timezone: str = TIMEZONE

    @property
    def slug(self) -> str:
        return self.city_name.lower().replace(" ", "_")


# 10 major Indian cities spanning diverse climate zones & pollution profiles
INDIAN_CITIES: List[CityConfig] = [
    CityConfig("Delhi", "Delhi (NCT)", "North", 28.6139, 77.2090, 32.9),
    CityConfig("Mumbai", "Maharashtra", "West", 19.0760, 72.8777, 21.3),
    CityConfig("Bengaluru", "Karnataka", "South", 12.9716, 77.5946, 13.6),
    CityConfig("Kolkata", "West Bengal", "East", 22.5726, 88.3639, 15.3),
    CityConfig("Chennai", "Tamil Nadu", "South", 13.0827, 80.2707, 11.8),
    CityConfig("Hyderabad", "Telangana", "South", 17.3850, 78.4867, 10.8),
    CityConfig("Pune", "Maharashtra", "West", 18.5204, 73.8567, 7.2),
    CityConfig("Ahmedabad", "Gujarat", "West", 23.0225, 72.5714, 8.6),
    CityConfig("Jaipur", "Rajasthan", "North-West", 26.9124, 75.7873, 4.2),
    CityConfig("Lucknow", "Uttar Pradesh", "North", 26.8467, 80.9462, 3.9),
]

# Physical / domain validity bounds for impossible-reading checks: (min_value, max_value)
VALUE_BOUNDS: Dict[str, Tuple[float, float]] = {
    "pm2_5": (0.0, 1500.0),
    "pm10": (0.0, 3000.0),
    "no2": (0.0, 1000.0),
    "so2": (0.0, 1000.0),
    "o3": (0.0, 1000.0),
    "co": (0.0, 50000.0),
    "us_aqi": (0.0, 500.0),
    "european_aqi": (0.0, 500.0),
    "temperature_c": (-15.0, 55.0),
    "humidity_pct": (0.0, 100.0),
    "wind_speed_kmh": (0.0, 200.0),
    "wind_direction_deg": (0.0, 360.0),
    "precipitation_mm": (0.0, 500.0),
    "pressure_hpa": (870.0, 1085.0),
}

CRITICAL_COLUMNS: List[str] = ["pm2_5", "pm10", "us_aqi"]

# Maximum acceptable missing percentage per critical column before failing quality gate
MAX_CRITICAL_MISSING_PCT: float = float(os.getenv("MAX_CRITICAL_MISSING_PCT", "15.0"))

# Threshold for flagging an hourly reading as unhealthy (US AQI >= 101 or PM2.5 > 60 µg/m³ NAAQS)
UNHEALTHY_US_AQI_THRESHOLD = 101
UNHEALTHY_PM25_NAAQS_THRESHOLD = 60.0
WHO_PM25_24H_GUIDELINE = 15.0

# Pipeline runtime settings
PIPELINE_BACKFILL_DAYS = int(os.getenv("PIPELINE_BACKFILL_DAYS", "30"))
PIPELINE_OVERLAP_DAYS = int(os.getenv("PIPELINE_OVERLAP_DAYS", "1"))
QUALITY_STRICT = os.getenv("QUALITY_STRICT", "false").lower() in ("1", "true", "yes")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# Optional AI summary settings
AI_PROVIDER = os.getenv("AI_PROVIDER", "auto").lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Gemini 2.5 Flash is unavailable to new Gemini projects. Use the current
# lightweight text model by default; deployments can still override it through
# the GEMINI_MODEL environment variable.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")


def classify_us_aqi(aqi: float | None) -> str:
    """Return the US EPA AQI category label."""
    if aqi is None:
        return "Unknown"
    if aqi <= 50:
        return "Good"
    if aqi <= 100:
        return "Moderate"
    if aqi <= 150:
        return "Unhealthy for Sensitive Groups"
    if aqi <= 200:
        return "Unhealthy"
    if aqi <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def get_indian_season(month: int) -> str:
    """Map calendar month (1-12) to Indian meteorological seasons."""
    if month in (12, 1, 2):
        return "Winter"
    if month in (3, 4, 5):
        return "Summer"
    if month in (6, 7, 8, 9):
        return "Monsoon"
    return "Post-Monsoon"
