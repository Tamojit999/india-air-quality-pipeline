-- ============================================================================
-- Analytical SQL Queries — Indian Cities Air Quality Monitoring (MySQL 8.0+)
-- ============================================================================

-- 1. Worst Cities Ranking (overall or filtered by date range)
SELECT
    c.city_name,
    c.state,
    c.region,
    ROUND(AVG(f.pm2_5), 1)                                          AS avg_pm2_5,
    ROUND(MAX(f.pm2_5), 1)                                          AS max_pm2_5,
    ROUND(AVG(f.pm10), 1)                                           AS avg_pm10,
    ROUND(AVG(f.us_aqi), 0)                                         AS avg_us_aqi,
    ROUND(100.0 * AVG(f.is_unhealthy), 1)                           AS unhealthy_hours_pct,
    COUNT(*)                                                        AS total_readings
FROM fact_air_quality_readings f
JOIN dim_city c ON f.city_id = c.city_id
JOIN dim_date d ON f.date_id = d.date_id
GROUP BY c.city_id, c.city_name, c.state, c.region
ORDER BY avg_pm2_5 DESC;


-- 2. Exceedance Days per City (days where daily avg PM2.5 > Indian NAAQS 60 µg/m³ & WHO 15 µg/m³)
WITH daily_city AS (
    SELECT
        c.city_name,
        d.full_date,
        AVG(f.pm2_5) AS daily_avg_pm2_5
    FROM fact_air_quality_readings f
    JOIN dim_city c ON f.city_id = c.city_id
    JOIN dim_date d ON f.date_id = d.date_id
    GROUP BY c.city_name, d.full_date
)
SELECT
    city_name,
    COUNT(*)                                                        AS total_days,
    SUM(CASE WHEN daily_avg_pm2_5 > 15 THEN 1 ELSE 0 END)          AS days_above_who_15,
    SUM(CASE WHEN daily_avg_pm2_5 > 60 THEN 1 ELSE 0 END)          AS days_above_naaqs_60,
    ROUND(100.0 * AVG(CASE WHEN daily_avg_pm2_5 > 60 THEN 1 ELSE 0 END), 1)
                                                                    AS pct_days_above_naaqs
FROM daily_city
GROUP BY city_name
ORDER BY days_above_naaqs_60 DESC, days_above_who_15 DESC;


-- 3. 7-Day and 14-Day Rolling Averages per City
WITH daily_city AS (
    SELECT
        c.city_name,
        d.full_date,
        ROUND(AVG(f.pm2_5), 2)   AS daily_pm2_5,
        ROUND(AVG(f.us_aqi), 1)  AS daily_us_aqi
    FROM fact_air_quality_readings f
    JOIN dim_city c ON f.city_id = c.city_id
    JOIN dim_date d ON f.date_id = d.date_id
    GROUP BY c.city_name, d.full_date
)
SELECT
    city_name,
    full_date,
    daily_pm2_5,
    daily_us_aqi,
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
ORDER BY city_name, full_date;


-- 4. Is Air Quality Getting Worse? (Compare most recent window vs prior equal window)
WITH bounds AS (
    SELECT MAX(full_date) AS max_date FROM dim_date
    WHERE date_id IN (SELECT DISTINCT date_id FROM fact_air_quality_readings)
),
windowed AS (
    SELECT
        c.city_name,
        AVG(CASE WHEN d.full_date > DATE_SUB(b.max_date, INTERVAL 7 DAY)
                 THEN f.pm2_5 END) AS recent_7d_pm2_5,
        AVG(CASE WHEN d.full_date <= DATE_SUB(b.max_date, INTERVAL 7 DAY)
                  AND d.full_date > DATE_SUB(b.max_date, INTERVAL 14 DAY)
                 THEN f.pm2_5 END) AS prev_7d_pm2_5,
        AVG(CASE WHEN d.full_date > DATE_SUB(b.max_date, INTERVAL 7 DAY)
                 THEN f.us_aqi END) AS recent_7d_aqi,
        AVG(CASE WHEN d.full_date <= DATE_SUB(b.max_date, INTERVAL 7 DAY)
                  AND d.full_date > DATE_SUB(b.max_date, INTERVAL 14 DAY)
                 THEN f.us_aqi END) AS prev_7d_aqi
    FROM fact_air_quality_readings f
    JOIN dim_city c ON f.city_id = c.city_id
    JOIN dim_date d ON f.date_id = d.date_id
    CROSS JOIN bounds b
    GROUP BY c.city_name
)
SELECT
    city_name,
    ROUND(recent_7d_pm2_5, 1)                                       AS recent_7d_pm2_5,
    ROUND(prev_7d_pm2_5, 1)                                         AS prev_7d_pm2_5,
    ROUND(recent_7d_pm2_5 - prev_7d_pm2_5, 1)                       AS pm2_5_delta,
    ROUND(100.0 * (recent_7d_pm2_5 - prev_7d_pm2_5) / NULLIF(prev_7d_pm2_5, 0), 1)
                                                                    AS pm2_5_pct_change,
    ROUND(recent_7d_aqi, 0)                                         AS recent_7d_aqi,
    ROUND(prev_7d_aqi, 0)                                           AS prev_7d_aqi,
    CASE
        WHEN (recent_7d_pm2_5 - prev_7d_pm2_5) / NULLIF(prev_7d_pm2_5, 0) >= 0.10 THEN 'Worsening'
        WHEN (recent_7d_pm2_5 - prev_7d_pm2_5) / NULLIF(prev_7d_pm2_5, 0) <= -0.10 THEN 'Improving'
        ELSE 'Stable'
    END                                                             AS trend_status
FROM windowed
WHERE recent_7d_pm2_5 IS NOT NULL
ORDER BY pm2_5_pct_change DESC;


-- 5. When Is the Air Worst? (Hourly Diurnal Profile by City)
SELECT
    c.city_name,
    f.hour_of_day,
    ROUND(AVG(f.pm2_5), 1)                                          AS avg_pm2_5,
    ROUND(AVG(f.us_aqi), 0)                                         AS avg_us_aqi,
    ROUND(100.0 * AVG(f.is_unhealthy), 1)                           AS unhealthy_pct
FROM fact_air_quality_readings f
JOIN dim_city c ON f.city_id = c.city_id
GROUP BY c.city_name, f.hour_of_day
ORDER BY c.city_name, f.hour_of_day;


-- 6. Seasonal & Monthly Trends
SELECT
    d.year,
    d.month,
    d.month_name,
    d.season,
    c.city_name,
    ROUND(AVG(f.pm2_5), 1)                                          AS avg_pm2_5,
    ROUND(AVG(f.us_aqi), 0)                                         AS avg_us_aqi,
    ROUND(100.0 * AVG(f.is_unhealthy), 1)                           AS unhealthy_hours_pct
FROM fact_air_quality_readings f
JOIN dim_city c ON f.city_id = c.city_id
JOIN dim_date d ON f.date_id = d.date_id
GROUP BY d.year, d.month, d.month_name, d.season, c.city_name
ORDER BY d.year, d.month, avg_pm2_5 DESC;


-- 7. Weather Impact: Wind Speed vs PM2.5 Buckets
SELECT
    CASE
        WHEN f.wind_speed_kmh < 5  THEN '1. Calm (<5 km/h)'
        WHEN f.wind_speed_kmh < 10 THEN '2. Light (5-10 km/h)'
        WHEN f.wind_speed_kmh < 20 THEN '3. Moderate (10-20 km/h)'
        ELSE                            '4. Windy (20+ km/h)'
    END                                                             AS wind_bucket,
    COUNT(*)                                                        AS readings,
    ROUND(AVG(f.pm2_5), 1)                                          AS avg_pm2_5,
    ROUND(AVG(f.us_aqi), 0)                                         AS avg_us_aqi,
    ROUND(100.0 * AVG(f.is_unhealthy), 1)                           AS unhealthy_pct
FROM fact_air_quality_readings f
WHERE f.wind_speed_kmh IS NOT NULL
GROUP BY wind_bucket
ORDER BY wind_bucket;


-- 8. Weekday vs Weekend Air Quality
SELECT
    c.city_name,
    CASE WHEN d.is_weekend = 1 THEN 'Weekend' ELSE 'Weekday' END   AS day_type,
    ROUND(AVG(f.pm2_5), 1)                                          AS avg_pm2_5,
    ROUND(AVG(f.no2), 1)                                            AS avg_no2,
    ROUND(AVG(f.us_aqi), 0)                                         AS avg_us_aqi
FROM fact_air_quality_readings f
JOIN dim_city c ON f.city_id = c.city_id
JOIN dim_date d ON f.date_id = d.date_id
GROUP BY c.city_name, day_type
ORDER BY c.city_name, day_type;


-- 9. Top 15 Worst Pollution Episode Days
SELECT
    d.full_date,
    c.city_name,
    ROUND(AVG(f.pm2_5), 1)                                          AS daily_avg_pm2_5,
    ROUND(MAX(f.pm2_5), 1)                                          AS peak_pm2_5,
    ROUND(AVG(f.us_aqi), 0)                                         AS daily_avg_aqi,
    ROUND(AVG(f.wind_speed_kmh), 1)                                 AS avg_wind_kmh,
    ROUND(AVG(f.humidity_pct), 1)                                   AS avg_humidity_pct
FROM fact_air_quality_readings f
JOIN dim_city c ON f.city_id = c.city_id
JOIN dim_date d ON f.date_id = d.date_id
GROUP BY d.full_date, c.city_name
ORDER BY daily_avg_pm2_5 DESC
LIMIT 15;
