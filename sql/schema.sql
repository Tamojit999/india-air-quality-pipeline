-- ============================================================================
-- Indian Cities Air Quality Monitoring Pipeline — MySQL 8.0+ Star Schema
-- ============================================================================
-- Star Schema:
--   Dimension tables: dim_city, dim_date
--   Fact table:       fact_air_quality_readings
--   Operational:      pipeline_runs, daily_summaries
-- ============================================================================

CREATE TABLE IF NOT EXISTS dim_city (
    city_id              INT          NOT NULL AUTO_INCREMENT,
    city_name            VARCHAR(80)  NOT NULL,
    state                VARCHAR(80)  NOT NULL,
    region               VARCHAR(40)  NOT NULL,
    latitude             DECIMAL(8,5) NOT NULL,
    longitude            DECIMAL(8,5) NOT NULL,
    timezone             VARCHAR(50)  NOT NULL DEFAULT 'Asia/Kolkata',
    population_millions  DECIMAL(5,2) NULL,
    is_active            TINYINT(1)   NOT NULL DEFAULT 1,
    created_at           TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (city_id),
    UNIQUE KEY uq_dim_city_name (city_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dim_date (
    date_id      INT         NOT NULL,  -- YYYYMMDD surrogate key
    full_date    DATE        NOT NULL,
    year         SMALLINT    NOT NULL,
    quarter      TINYINT     NOT NULL,
    month        TINYINT     NOT NULL,
    month_name   VARCHAR(15) NOT NULL,
    day          TINYINT     NOT NULL,
    day_of_week  TINYINT     NOT NULL,  -- 1=Monday .. 7=Sunday
    day_name     VARCHAR(15) NOT NULL,
    is_weekend   TINYINT(1)  NOT NULL,
    season       VARCHAR(20) NOT NULL,  -- Winter, Summer, Monsoon, Post-Monsoon
    PRIMARY KEY (date_id),
    UNIQUE KEY uq_dim_date_full_date (full_date),
    KEY idx_dim_date_year_month (year, month),
    KEY idx_dim_date_season (season)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS fact_air_quality_readings (
    reading_id          BIGINT        NOT NULL AUTO_INCREMENT,
    city_id             INT           NOT NULL,
    date_id             INT           NOT NULL,
    reading_timestamp   DATETIME      NOT NULL,
    hour_of_day         TINYINT       NOT NULL,
    -- Pollutants (µg/m³) & AQI
    pm2_5               DECIMAL(8,2)  NULL,
    pm10                DECIMAL(8,2)  NULL,
    no2                 DECIMAL(8,2)  NULL,
    so2                 DECIMAL(8,2)  NULL,
    o3                  DECIMAL(8,2)  NULL,
    co                  DECIMAL(10,2) NULL,
    us_aqi              SMALLINT      NULL,
    european_aqi        SMALLINT      NULL,
    aqi_category        VARCHAR(35)   NOT NULL DEFAULT 'Unknown',
    -- Weather covariates
    temperature_c       DECIMAL(5,2)  NULL,
    humidity_pct        DECIMAL(5,2)  NULL,
    wind_speed_kmh      DECIMAL(6,2)  NULL,
    wind_direction_deg  DECIMAL(5,1)  NULL,
    precipitation_mm    DECIMAL(6,2)  NULL,
    pressure_hpa        DECIMAL(7,2)  NULL,
    -- Derived indicator
    is_unhealthy        TINYINT(1)    NOT NULL DEFAULT 0,
    ingested_at         TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP
                                      ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (reading_id),
    UNIQUE KEY uq_city_timestamp (city_id, reading_timestamp),
    KEY idx_fact_date_city (date_id, city_id),
    KEY idx_fact_timestamp (reading_timestamp),
    KEY idx_fact_unhealthy (is_unhealthy, date_id),
    CONSTRAINT fk_fact_city FOREIGN KEY (city_id)
        REFERENCES dim_city (city_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    CONSTRAINT fk_fact_date FOREIGN KEY (date_id)
        REFERENCES dim_date (date_id) ON UPDATE CASCADE ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id               BIGINT       NOT NULL AUTO_INCREMENT,
    run_mode             VARCHAR(30)  NOT NULL,
    started_at           DATETIME     NOT NULL,
    finished_at          DATETIME     NULL,
    status               VARCHAR(20)  NOT NULL,  -- RUNNING, SUCCESS, FAILED
    rows_extracted       INT          NOT NULL DEFAULT 0,
    rows_cleaned         INT          NOT NULL DEFAULT 0,
    rows_quarantined     INT          NOT NULL DEFAULT 0,
    rows_loaded          INT          NOT NULL DEFAULT 0,
    quality_passed       TINYINT(1)   NOT NULL DEFAULT 0,
    quality_report_json  LONGTEXT     NULL,
    error_message        TEXT         NULL,
    PRIMARY KEY (run_id),
    KEY idx_pipeline_runs_started (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS daily_summaries (
    summary_id       BIGINT      NOT NULL AUTO_INCREMENT,
    summary_date     DATE        NOT NULL,
    provider         VARCHAR(40) NOT NULL,  -- gemini, openai, rule_based
    summary_text     TEXT        NOT NULL,
    highlights_json  LONGTEXT    NULL,
    created_at       TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (summary_id),
    UNIQUE KEY uq_daily_summary_date (summary_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
