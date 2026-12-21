"""Optional AI daily air quality summary generator.

Supports:
  - Google Gemini REST API (when GEMINI_API_KEY is set)
  - OpenAI Chat Completions API (when OPENAI_API_KEY is set)
  - Deterministic rule-based summary fallback (always works, zero API cost)
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from typing import Any, Dict, Tuple

import requests
from sqlalchemy.engine import Engine

from config.settings import (
    AI_PROVIDER,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    OPENAI_API_KEY,
    OPENAI_MODEL,
)
from src.analytics import get_date_bounds, get_hourly_profile, get_trend_comparison, get_worst_cities
from src.load import save_daily_summary

logger = logging.getLogger(__name__)


def _build_digest_payload(engine: Engine) -> Tuple[date, Dict[str, Any]]:
    _, max_date = get_date_bounds(engine)
    if max_date is None:
        return date.today(), {}

    recent_start = max_date - timedelta(days=6)
    worst_df = get_worst_cities(engine, start_date=recent_start, end_date=max_date)
    trend_df = get_trend_comparison(engine, window_days=7)
    hourly_df = get_hourly_profile(engine, start_date=recent_start, end_date=max_date)

    top_3 = worst_df.head(3)[["city_name", "avg_pm2_5", "avg_us_aqi", "unhealthy_hours_pct"]].to_dict(orient="records")
    cleanest_2 = worst_df.tail(2)[["city_name", "avg_pm2_5", "avg_us_aqi"]].to_dict(orient="records")

    worsening = (
        trend_df[trend_df["trend_status"] == "Worsening"][["city_name", "pm2_5_pct_change", "recent_pm2_5", "prev_pm2_5"]]
        .head(3)
        .to_dict(orient="records")
        if not trend_df.empty
        else []
    )
    improving = (
        trend_df[trend_df["trend_status"] == "Improving"][["city_name", "pm2_5_pct_change", "recent_pm2_5", "prev_pm2_5"]]
        .head(3)
        .to_dict(orient="records")
        if not trend_df.empty
        else []
    )

    peak_hour_row = None
    if not hourly_df.empty:
        avg_by_hour = hourly_df.groupby("hour_of_day", as_index=False)["avg_pm2_5"].mean()
        best_idx = avg_by_hour["avg_pm2_5"].idxmax()
        peak_hour_row = {
            "hour_of_day": int(avg_by_hour.loc[best_idx, "hour_of_day"]),
            "avg_pm2_5": round(float(avg_by_hour.loc[best_idx, "avg_pm2_5"]), 1),
        }

    highlights: Dict[str, Any] = {
        "window": f"{recent_start.isoformat()} to {max_date.isoformat()}",
        "worst_cities": top_3,
        "cleanest_cities": cleanest_2,
        "worsening_cities": worsening,
        "improving_cities": improving,
        "national_peak_hour_ist": peak_hour_row,
    }
    return max_date, highlights


def _build_prompt(highlights: Dict[str, Any]) -> str:
    return (
        "You are an air quality analyst covering 10 major Indian cities. "
        "Write a concise, clear daily briefing (4-6 sentences, no markdown headers) based strictly on these metrics. "
        "Highlight: (1) which cities have the worst air, (2) when pollution peaks during the day, "
        "(3) whether air quality is worsening or improving compared to the prior week, and "
        "(4) one practical health/advisory takeaway.\n\n"
        f"DATA:\n{json.dumps(highlights, indent=2)}"
    )


def _call_gemini(prompt: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    response = requests.post(
        url,
        params={"key": GEMINI_API_KEY},
        json={"contents": [{"parts": [{"text": prompt}]}]},
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()


def _call_openai(prompt: str) -> str:
    url = "https://api.openai.com/v1/chat/completions"
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
        json={
            "model": OPENAI_MODEL,
            "messages": [
                {"role": "system", "content": "You write crisp, factual daily air quality summaries."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.3,
            "max_tokens": 250,
        },
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    return data["choices"][0]["message"]["content"].strip()


def _rule_based_summary(highlights: Dict[str, Any]) -> str:
    worst = highlights.get("worst_cities", [])
    cleanest = highlights.get("cleanest_cities", [])
    worsening = highlights.get("worsening_cities", [])
    improving = highlights.get("improving_cities", [])
    peak = highlights.get("national_peak_hour_ist")

    if not worst:
        return "Insufficient air quality readings available to generate a daily summary."

    top_str = ", ".join(
        f"{c['city_name']} ({c['avg_pm2_5']} µg/m³ PM2.5, AQI {int(c['avg_us_aqi'])})"
        for c in worst[:3]
    )
    clean_str = ", ".join(
        f"{c['city_name']} ({c['avg_pm2_5']} µg/m³)" for c in cleanest
    )

    parts = [
        f"Over {highlights['window']}, the most polluted cities tracked were {top_str}.",
        f"The cleanest air was recorded in {clean_str}.",
    ]
    if peak:
        parts.append(
            f"Across cities, average PM2.5 peaked around {peak['hour_of_day']:02d}:00 IST "
            f"({peak['avg_pm2_5']} µg/m³)."
        )
    if worsening:
        w_str = ", ".join(f"{c['city_name']} (+{c['pm2_5_pct_change']}%)" for c in worsening)
        parts.append(f"Air quality is worsening week-over-week in {w_str}.")
    if improving:
        i_str = ", ".join(f"{c['city_name']} ({c['pm2_5_pct_change']}%)" for c in improving)
        parts.append(f"Noticeable improvement was seen in {i_str}.")
    parts.append(
        "Sensitive groups in cities exceeding 60 µg/m³ PM2.5 should limit prolonged outdoor exertion during peak hours."
    )
    return " ".join(parts)


def generate_and_store_daily_summary(engine: Engine) -> Dict[str, Any]:
    """Generate a daily briefing (AI if configured, else deterministic) and store it."""
    summary_date, highlights = _build_digest_payload(engine)
    if not highlights:
        logger.warning("Skipping daily summary: no data in warehouse yet.")
        return {"provider": "none", "summary_text": "", "summary_date": summary_date.isoformat()}

    prompt = _build_prompt(highlights)
    provider_choice = AI_PROVIDER
    provider_used = "rule_based"
    summary_text = ""

    def _try_gemini() -> bool:
        nonlocal provider_used, summary_text
        if not GEMINI_API_KEY:
            return False
        try:
            summary_text = _call_gemini(prompt)
            provider_used = f"gemini:{GEMINI_MODEL}"
            return True
        except Exception as exc:
            logger.warning("Gemini summary call failed (%s); falling back.", exc)
            return False

    def _try_openai() -> bool:
        nonlocal provider_used, summary_text
        if not OPENAI_API_KEY:
            return False
        try:
            summary_text = _call_openai(prompt)
            provider_used = f"openai:{OPENAI_MODEL}"
            return True
        except Exception as exc:
            logger.warning("OpenAI summary call failed (%s); falling back.", exc)
            return False

    if provider_choice == "gemini":
        _try_gemini()
    elif provider_choice == "openai":
        _try_openai()
    elif provider_choice == "auto":
        if not _try_gemini():
            _try_openai()

    if not summary_text:
        summary_text = _rule_based_summary(highlights)
        provider_used = "rule_based"

    save_daily_summary(
        engine=engine,
        summary_date=summary_date,
        provider=provider_used,
        summary_text=summary_text,
        highlights=highlights,
    )
    logger.info("Stored daily summary for %s using provider=%s", summary_date, provider_used)
    return {
        "summary_date": summary_date.isoformat(),
        "provider": provider_used,
        "summary_text": summary_text,
        "highlights": highlights,
    }
