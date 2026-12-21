"""Streamlit dashboard for the Indian Cities Air Quality Monitoring Pipeline."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# Ensure repo root is importable when launched via `streamlit run dashboard/app.py`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config.settings import UNHEALTHY_PM25_NAAQS_THRESHOLD, WHO_PM25_24H_GUIDELINE
from src.analytics import (
    get_cities,
    get_daily_summaries,
    get_date_bounds,
    get_exceedance_days,
    get_hourly_profile,
    get_overview_kpis,
    get_recent_pipeline_runs,
    get_rolling_averages,
    get_trend_comparison,
    get_weather_scatter_sample,
    get_weekday_vs_weekend,
    get_wind_impact,
    get_worst_cities,
    get_worst_episodes,
)
from src.db import check_connection, get_engine

st.set_page_config(
    page_title="AirPulse | Air Quality Dashboard",
    page_icon="🌫️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Subtle styling polish
st.markdown(
    """
    <style>
    .briefing-card {
        background: linear-gradient(135deg, rgba(30, 58, 138, 0.08), rgba(14, 116, 144, 0.08));
        border-left: 4px solid #0284c7;
        padding: 1rem 1.25rem;
        border-radius: 0.5rem;
        margin-bottom: 1.25rem;
    }
    .briefing-meta {
        font-size: 0.8rem;
        opacity: 0.75;
        margin-bottom: 0.35rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


import os


def _load_streamlit_secrets_into_env() -> None:
    """Expose Streamlit Community Cloud secrets as env vars before connecting."""
    secret_keys = (
        "DATABASE_URL",
        "MYSQL_HOST",
        "MYSQL_PORT",
        "MYSQL_DATABASE",
        "MYSQL_USER",
        "MYSQL_PASSWORD",
        "MYSQL_SSL",
        "MYSQL_SSL_CA",
        "MYSQL_SSL_CA_PEM",
    )
    try:
        secrets = st.secrets
        for key in secret_keys:
            if not os.getenv(key) and key in secrets:
                os.environ[key] = str(secrets[key])

        # Also support a nested [mysql] section in secrets.toml
        if "mysql" in secrets and hasattr(secrets["mysql"], "items"):
            mapping = {
                "host": "MYSQL_HOST",
                "port": "MYSQL_PORT",
                "database": "MYSQL_DATABASE",
                "user": "MYSQL_USER",
                "password": "MYSQL_PASSWORD",
                "ssl": "MYSQL_SSL",
                "ssl_ca": "MYSQL_SSL_CA",
                "ssl_ca_pem": "MYSQL_SSL_CA_PEM",
            }
            for sub_key, env_key in mapping.items():
                if not os.getenv(env_key) and sub_key in secrets["mysql"]:
                    os.environ[env_key] = str(secrets["mysql"][sub_key])
    except Exception:
        # No secrets.toml present (local env / .env mode)
        return


@st.cache_resource
def load_engine():
    _load_streamlit_secrets_into_env()
    return get_engine()


def main() -> None:
    st.title("AirPulse – Air Quality Data Pipeline & Dashboard")
    st.caption(
        "Tracking hourly air quality & weather across 10 major Indian cities "
        "from Open-Meteo → Pandas Quality Gates → MySQL Star Schema."
    )

    try:
        engine = load_engine()
        check_connection(engine)
    except Exception as exc:
        st.error(f"Could not connect to the database: {exc}")
        st.info(
            "Configure `DATABASE_URL` or `MYSQL_*` in `.env`, or run "
            "`python -m src.pipeline --mode backfill --days 14` to populate a local SQLite demo DB."
        )
        st.stop()

    min_date, max_date = get_date_bounds(engine)
    all_cities = get_cities(engine)

    if min_date is None or max_date is None or not all_cities:
        st.warning("The database schema is ready, but no readings have been loaded yet.")
        st.code("python -m src.pipeline --mode backfill --days 30", language="bash")
        st.stop()

    # ---------------- Sidebar Filters ----------------
    with st.sidebar:
        st.header("Filters")
        dialect_label = "MySQL" if engine.dialect.name == "mysql" else "SQLite (Local Demo)"
        st.caption(f"Database: **{dialect_label}**")

        selected_dates = st.date_input(
            "Date range",
            value=(min_date, max_date),
            min_value=min_date,
            max_value=max_date,
        )
        if isinstance(selected_dates, (list, tuple)) and len(selected_dates) == 2:
            start_date, end_date = selected_dates
        else:
            start_date, end_date = min_date, max_date

        selected_cities = st.multiselect(
            "Cities",
            options=all_cities,
            default=all_cities,
        )
        if not selected_cities:
            selected_cities = all_cities

        trend_window = st.selectbox(
            "Trend comparison window (days)",
            options=[7, 14, 30],
            index=0,
            help="Compares the most recent N days against the prior N days to detect worsening air.",
        )

        st.divider()
        if st.button("Refresh data"):
            st.cache_data.clear()
            st.rerun()

        st.caption("Reference thresholds (24h PM2.5):")
        st.caption(f"• WHO Guideline: **{WHO_PM25_24H_GUIDELINE:.0f} µg/m³**")
        st.caption(f"• India NAAQS: **{UNHEALTHY_PM25_NAAQS_THRESHOLD:.0f} µg/m³**")

    # ---------------- Daily AI / Briefing Banner ----------------
    summaries_df = get_daily_summaries(engine, limit=5)
    if not summaries_df.empty:
        latest = summaries_df.iloc[0]
        provider_badge = latest["provider"]
        st.markdown(
            f"""
            <div class="briefing-card">
                <div class="briefing-meta">
                    DAILY BRIEFING • {latest['summary_date']} • Source: <code>{provider_badge}</code>
                </div>
                <div>{latest['summary_text']}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    # ---------------- KPI Row ----------------
    kpis = get_overview_kpis(engine, start_date, end_date, selected_cities)
    worst_df = get_worst_cities(engine, start_date, end_date, selected_cities)
    worst_city = worst_df.iloc[0]["city_name"] if not worst_df.empty else "—"
    worst_pm = f"{worst_df.iloc[0]['avg_pm2_5']:.1f} µg/m³" if not worst_df.empty else ""

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Avg PM2.5", f"{kpis.get('avg_pm2_5') or 0:.1f} µg/m³")
    c2.metric("Avg US AQI", f"{kpis.get('avg_us_aqi') or 0:.0f}")
    c3.metric("Unhealthy Hours", f"{kpis.get('unhealthy_pct') or 0:.1f}%")
    c4.metric("Most Polluted", worst_city, worst_pm, delta_color="inverse")
    c5.metric("Total Readings", f"{int(kpis.get('total_readings') or 0):,}")

    # ---------------- Analytical Tabs ----------------
    tab_cities, tab_trends, tab_when, tab_weather, tab_quality = st.tabs(
        [
            "Worst Cities & Map",
            "Trends & Rolling Averages",
            "When Is Air Worst?",
            "Weather Impact",
            "Data Quality & Pipeline",
        ]
    )

    # TAB 1: Worst Cities & Map
    with tab_cities:
        col_left, col_right = st.columns([1.1, 1.0])
        with col_left:
            st.subheader("City Pollution Ranking (Avg PM2.5)")
            if not worst_df.empty:
                fig_bar = px.bar(
                    worst_df.sort_values("avg_pm2_5", ascending=True),
                    x="avg_pm2_5",
                    y="city_name",
                    orientation="h",
                    color="avg_us_aqi",
                    color_continuous_scale="YlOrRd",
                    hover_data=["state", "max_pm2_5", "unhealthy_hours_pct", "avg_pm10"],
                    labels={
                        "avg_pm2_5": "Average PM2.5 (µg/m³)",
                        "city_name": "City",
                        "avg_us_aqi": "Avg US AQI",
                    },
                )
                fig_bar.add_vline(
                    x=UNHEALTHY_PM25_NAAQS_THRESHOLD,
                    line_dash="dash",
                    line_color="#dc2626",
                    annotation_text="India NAAQS (60)",
                )
                fig_bar.add_vline(
                    x=WHO_PM25_24H_GUIDELINE,
                    line_dash="dot",
                    line_color="#16a34a",
                    annotation_text="WHO (15)",
                )
                fig_bar.update_layout(height=430, margin=dict(l=10, r=20, t=20, b=20))
                st.plotly_chart(fig_bar, width="stretch")

        with col_right:
            st.subheader("Geographic View (PM2.5 & AQI)")
            if not worst_df.empty:
                map_kwargs = dict(
                    lat="latitude",
                    lon="longitude",
                    size="avg_pm2_5",
                    color="avg_us_aqi",
                    color_continuous_scale="YlOrRd",
                    size_max=34,
                    zoom=3.8,
                    center={"lat": 21.5, "lon": 79.0},
                    hover_name="city_name",
                    hover_data={
                        "avg_pm2_5": True,
                        "avg_us_aqi": True,
                        "unhealthy_hours_pct": True,
                        "latitude": False,
                        "longitude": False,
                    },
                )
                if hasattr(px, "scatter_map"):
                    fig_map = px.scatter_map(worst_df, map_style="open-street-map", **map_kwargs)
                else:
                    fig_map = px.scatter_mapbox(worst_df, mapbox_style="open-street-map", **map_kwargs)
                fig_map.update_layout(height=430, margin=dict(l=0, r=0, t=20, b=0))
                st.plotly_chart(fig_map, width="stretch")

        st.subheader("Exceedance Days (WHO vs India NAAQS)")
        exc_df = get_exceedance_days(engine, start_date, end_date, selected_cities)
        if not exc_df.empty:
            st.dataframe(
                exc_df.rename(
                    columns={
                        "city_name": "City",
                        "total_days": "Days Tracked",
                        "days_above_who_15": "Days > WHO (15 µg/m³)",
                        "days_above_naaqs_60": "Days > NAAQS (60 µg/m³)",
                        "pct_days_above_naaqs": "% Days > NAAQS",
                    }
                ),
                width="stretch",
                hide_index=True,
            )

    # TAB 2: Trends & Rolling Averages
    with tab_trends:
        st.subheader("PM2.5 Daily & Rolling Averages")
        rolling_df = get_rolling_averages(engine, start_date, end_date, selected_cities)
        if not rolling_df.empty:
            metric_choice = st.radio(
                "Series to display",
                options=["pm2_5_rolling_7d", "daily_pm2_5", "pm2_5_rolling_14d", "us_aqi_rolling_7d"],
                format_func=lambda k: {
                    "pm2_5_rolling_7d": "7-Day Rolling Avg PM2.5",
                    "daily_pm2_5": "Daily Avg PM2.5",
                    "pm2_5_rolling_14d": "14-Day Rolling Avg PM2.5",
                    "us_aqi_rolling_7d": "7-Day Rolling Avg US AQI",
                }[k],
                horizontal=True,
            )
            fig_trend = px.line(
                rolling_df,
                x="full_date",
                y=metric_choice,
                color="city_name",
                labels={"full_date": "Date", metric_choice: metric_choice.replace("_", " ").upper(), "city_name": "City"},
            )
            if "pm2_5" in metric_choice:
                fig_trend.add_hline(
                    y=UNHEALTHY_PM25_NAAQS_THRESHOLD,
                    line_dash="dash",
                    line_color="#dc2626",
                    annotation_text="NAAQS 60 µg/m³",
                )
            fig_trend.update_layout(height=420, margin=dict(l=10, r=20, t=20, b=20))
            st.plotly_chart(fig_trend, width="stretch")

        st.subheader(f"Is Air Quality Getting Worse? (Last {trend_window}d vs Prior {trend_window}d)")
        trend_cmp = get_trend_comparison(engine, window_days=trend_window, cities=selected_cities)
        if not trend_cmp.empty:
            col_t1, col_t2 = st.columns([1.0, 1.2])
            with col_t1:
                valid_cmp = trend_cmp.dropna(subset=["pm2_5_pct_change"])
                if not valid_cmp.empty:
                    fig_delta = px.bar(
                        valid_cmp.sort_values("pm2_5_pct_change"),
                        x="pm2_5_pct_change",
                        y="city_name",
                        orientation="h",
                        color="trend_status",
                        color_discrete_map={
                            "Worsening": "#dc2626",
                            "Stable": "#f59e0b",
                            "Improving": "#16a34a",
                            "Insufficient data": "#6b7280",
                        },
                        labels={"pm2_5_pct_change": "PM2.5 % Change", "city_name": "City", "trend_status": "Status"},
                    )
                    fig_delta.add_vline(x=0, line_color="#475569")
                    fig_delta.update_layout(height=360, margin=dict(l=10, r=10, t=20, b=20))
                    st.plotly_chart(fig_delta, width="stretch")
                else:
                    st.info(
                        f"Need at least {trend_window * 2} days of data to compute a "
                        f"{trend_window}-day period-over-period comparison."
                    )
            with col_t2:
                st.dataframe(
                    trend_cmp[
                        [
                            "city_name",
                            "recent_pm2_5",
                            "prev_pm2_5",
                            "pm2_5_delta",
                            "pm2_5_pct_change",
                            "trend_status",
                        ]
                    ].rename(
                        columns={
                            "city_name": "City",
                            "recent_pm2_5": f"Recent {trend_window}d PM2.5",
                            "prev_pm2_5": f"Prior {trend_window}d PM2.5",
                            "pm2_5_delta": "Delta (µg/m³)",
                            "pm2_5_pct_change": "% Change",
                            "trend_status": "Trend",
                        }
                    ),
                    width="stretch",
                    hide_index=True,
                )

    # TAB 3: When Is Air Worst?
    with tab_when:
        st.subheader("Hourly Pollution Profile (City × Hour of Day, IST)")
        hourly_df = get_hourly_profile(engine, start_date, end_date, selected_cities)
        if not hourly_df.empty:
            pivot = hourly_df.pivot(index="city_name", columns="hour_of_day", values="avg_pm2_5")
            fig_hm = px.imshow(
                pivot,
                aspect="auto",
                color_continuous_scale="YlOrRd",
                labels={"x": "Hour of Day (IST)", "y": "City", "color": "Avg PM2.5"},
            )
            fig_hm.update_layout(height=400, margin=dict(l=10, r=10, t=20, b=20))
            st.plotly_chart(fig_hm, width="stretch")

        col_w1, col_w2 = st.columns([1.0, 1.2])
        with col_w1:
            st.subheader("Weekday vs Weekend PM2.5")
            wk_df = get_weekday_vs_weekend(engine, start_date, end_date, selected_cities)
            if not wk_df.empty:
                fig_wk = px.bar(
                    wk_df,
                    x="city_name",
                    y="avg_pm2_5",
                    color="day_type",
                    barmode="group",
                    labels={"city_name": "City", "avg_pm2_5": "Avg PM2.5 (µg/m³)", "day_type": "Day Type"},
                )
                fig_wk.update_layout(height=360, margin=dict(l=10, r=10, t=20, b=20))
                st.plotly_chart(fig_wk, width="stretch")

        with col_w2:
            st.subheader("Top 15 Worst Pollution Episode Days")
            episodes_df = get_worst_episodes(engine, start_date, end_date, selected_cities, limit=15)
            if not episodes_df.empty:
                st.dataframe(
                    episodes_df.rename(
                        columns={
                            "full_date": "Date",
                            "city_name": "City",
                            "daily_avg_pm2_5": "Avg PM2.5",
                            "peak_pm2_5": "Peak PM2.5",
                            "daily_avg_aqi": "Avg AQI",
                            "avg_wind_kmh": "Wind (km/h)",
                            "avg_humidity_pct": "Humidity (%)",
                        }
                    ),
                    width="stretch",
                    hide_index=True,
                )

    # TAB 4: Weather Impact
    with tab_weather:
        col_wc1, col_wc2 = st.columns([1.0, 1.3])
        with col_wc1:
            st.subheader("Wind Speed vs Avg PM2.5")
            wind_df = get_wind_impact(engine, start_date, end_date, selected_cities)
            if not wind_df.empty:
                fig_wind = px.bar(
                    wind_df,
                    x="wind_bucket",
                    y="avg_pm2_5",
                    color="unhealthy_pct",
                    color_continuous_scale="OrRd",
                    hover_data=["readings", "avg_us_aqi"],
                    labels={
                        "wind_bucket": "Wind Speed Bucket",
                        "avg_pm2_5": "Avg PM2.5 (µg/m³)",
                        "unhealthy_pct": "% Unhealthy Hours",
                    },
                )
                fig_wind.update_layout(height=380, margin=dict(l=10, r=10, t=20, b=20))
                st.plotly_chart(fig_wind, width="stretch")

        with col_wc2:
            st.subheader("PM2.5 vs Weather Covariate")
            x_var = st.selectbox(
                "Weather variable",
                options=["wind_speed_kmh", "humidity_pct", "temperature_c", "pressure_hpa"],
                format_func=lambda k: {
                    "wind_speed_kmh": "Wind Speed (km/h)",
                    "humidity_pct": "Relative Humidity (%)",
                    "temperature_c": "Temperature (°C)",
                    "pressure_hpa": "Surface Pressure (hPa)",
                }[k],
            )
            scatter_df = get_weather_scatter_sample(engine, start_date, end_date, selected_cities, limit=2500)
            if not scatter_df.empty:
                fig_sc = px.scatter(
                    scatter_df,
                    x=x_var,
                    y="pm2_5",
                    color="city_name",
                    opacity=0.45,
                    labels={"pm2_5": "PM2.5 (µg/m³)", "city_name": "City"},
                )
                fig_sc.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=20))
                st.plotly_chart(fig_sc, width="stretch")

    # TAB 5: Data Quality & Pipeline
    with tab_quality:
        st.subheader("Recent Pipeline Runs")
        runs_df = get_recent_pipeline_runs(engine, limit=20)
        if not runs_df.empty:
            display_runs = runs_df.drop(columns=["quality_report_json"]).copy()
            display_runs["quality_passed"] = display_runs["quality_passed"].map({1: "PASS", 0: "FAIL"})
            st.dataframe(display_runs, width="stretch", hide_index=True)

            latest_report_raw = runs_df.iloc[0]["quality_report_json"]
            if latest_report_raw:
                st.subheader("Latest Run Quality Audit")
                report = json.loads(latest_report_raw)
                checks = report.get("checks", {})

                q1, q2, q3, q4 = st.columns(4)
                q1.metric(
                    "Overall Gate",
                    "PASS" if report.get("overall_passed") else "FAIL",
                )
                q2.metric(
                    "Duplicates Removed",
                    report.get("row_counts", {}).get("duplicates_removed", 0),
                )
                q3.metric(
                    "Impossible Quarantined",
                    checks.get("impossible_readings", {}).get("raw_impossible_rows", 0),
                )
                cov = checks.get("coverage", {})
                q4.metric(
                    "City Coverage",
                    f"{cov.get('present_city_count', 0)}/{cov.get('expected_city_count', 10)}",
                )

                # Missing values table
                missing_cols = checks.get("missing_values", {}).get("columns", {})
                if missing_cols:
                    miss_df = pd.DataFrame(
                        [
                            {
                                "Column": col,
                                "Null Count": meta["null_count"],
                                "Null %": meta["null_pct"],
                                "Critical": "Yes" if meta["critical"] else "No",
                            }
                            for col, meta in missing_cols.items()
                        ]
                    )
                    st.dataframe(miss_df, width="stretch", hide_index=True)
        else:
            st.info("No pipeline runs logged yet.")

        if not summaries_df.empty:
            st.subheader("Daily Summary Archive")
            st.dataframe(
                summaries_df[["summary_date", "provider", "summary_text"]],
                width="stretch",
                hide_index=True,
            )


if __name__ == "__main__":
    main()
