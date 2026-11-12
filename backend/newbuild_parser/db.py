from __future__ import annotations

import atexit
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def connect() -> psycopg.Connection:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL не задана. Укажите строку подключения Neon в .env.")

    try:
        connection = psycopg.connect(
            database_url,
            sslmode="require",
            connect_timeout=60,
            row_factory=dict_row,
        )
    except psycopg.Error as exc:
        raise RuntimeError(
            f"Не удалось подключиться к PostgreSQL ({type(exc).__name__}): {exc}"
        ) from None

    atexit.register(connection.close)
    return connection

