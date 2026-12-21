"""Database engine builder supporting online MySQL 8.0+ (PyMySQL + TLS) and SQLite demo mode."""

from __future__ import annotations

import logging
import os
import ssl
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from config.settings import BASE_DIR

logger = logging.getLogger(__name__)


def build_database_url() -> str:
    """Resolve the SQLAlchemy connection URL from environment variables.

    Priority:
      1. DATABASE_URL (full SQLAlchemy URI)
      2. MYSQL_* individual connection parameters
      3. Local SQLite fallback (sqlite:///data/air_quality_demo.db) if nothing is configured
    """
    explicit_url = os.getenv("DATABASE_URL", "").strip()
    if explicit_url:
        # Normalize mysql:// to mysql+pymysql:// for SQLAlchemy compatibility
        if explicit_url.startswith("mysql://"):
            explicit_url = explicit_url.replace("mysql://", "mysql+pymysql://", 1)
        return explicit_url

    mysql_host = os.getenv("MYSQL_HOST", "").strip()
    mysql_user = os.getenv("MYSQL_USER", "").strip()
    mysql_db = os.getenv("MYSQL_DATABASE", "air_quality").strip()
    mysql_port = os.getenv("MYSQL_PORT", "3306").strip()
    mysql_password = os.getenv("MYSQL_PASSWORD", "")

    if mysql_host and mysql_user:
        encoded_user = quote_plus(mysql_user)
        encoded_pw = quote_plus(mysql_password)
        return f"mysql+pymysql://{encoded_user}:{encoded_pw}@{mysql_host}:{mysql_port}/{mysql_db}?charset=utf8mb4"

    default_sqlite = BASE_DIR / "data" / "air_quality_demo.db"
    default_sqlite.parent.mkdir(parents=True, exist_ok=True)
    logger.warning(
        "No MySQL credentials configured (DATABASE_URL or MYSQL_HOST/MYSQL_USER). "
        "Using local SQLite demo database at %s",
        default_sqlite,
    )
    return f"sqlite:///{default_sqlite.as_posix()}"


def get_engine(database_url: Optional[str] = None) -> Engine:
    """Create a configured SQLAlchemy Engine with TLS support for cloud MySQL."""
    url = database_url or build_database_url()
    connect_args: Dict[str, Any] = {}
    engine_kwargs: Dict[str, Any] = {"pool_pre_ping": True, "future": True}

    if url.startswith("mysql"):
        engine_kwargs["pool_recycle"] = 1800
        ssl_enabled = os.getenv("MYSQL_SSL", "false").lower() in ("1", "true", "yes")
        ssl_ca = os.getenv("MYSQL_SSL_CA", "").strip()
        ssl_ca_pem = os.getenv("MYSQL_SSL_CA_PEM", "").strip()

        if ssl_ca:
            ctx = ssl.create_default_context(cafile=ssl_ca)
            connect_args["ssl"] = ctx
        elif ssl_ca_pem:
            # Supports pasting a cloud provider CA cert (e.g. Aiven ca.pem) into secrets
            normalized_pem = ssl_ca_pem.replace("\\n", "\n")
            ctx = ssl.create_default_context(cadata=normalized_pem)
            connect_args["ssl"] = ctx
        elif ssl_enabled or "aivencloud.com" in url or "tidbcloud.com" in url:
            # Managed cloud MySQL providers require TLS; verify using system CA bundle
            ctx = ssl.create_default_context()
            connect_args["ssl"] = ctx
    elif url.startswith("sqlite"):
        if url != "sqlite:///:memory:":
            raw_path = url.replace("sqlite:///", "", 1)
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
        connect_args["check_same_thread"] = False

    if connect_args:
        engine_kwargs["connect_args"] = connect_args

    return create_engine(url, **engine_kwargs)


def is_mysql(engine: Engine) -> bool:
    return engine.dialect.name == "mysql"


def check_connection(engine: Engine) -> bool:
    """Verify database connectivity with a lightweight SELECT 1 probe."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True
