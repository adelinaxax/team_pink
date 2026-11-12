from __future__ import annotations

import logging
import math
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import dispose_engine, get_session

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    yield
    await dispose_engine()


app = FastAPI(
    title="Анализ рынка новостроек Казани",
    version="0.1.0",
    lifespan=lifespan,
)
EARTH_RADIUS_METERS = 6_371_000
KAZAN_MARKER = re.compile(r"\bг(?:ород)?\.?\s*Казань\b", re.IGNORECASE)
OBJECTS_QUERY = text(
    """
    SELECT
        o.id,
        COALESCE(
            (
                SELECT NULLIF(BTRIM(p.osm_name), '')
                FROM object_plots AS p
                WHERE p.object_id = o.id
                  AND NULLIF(BTRIM(p.osm_name), '') IS NOT NULL
                ORDER BY p.osm_name
                LIMIT 1
            ),
            CASE
                WHEN NULLIF(BTRIM(o.name), '') IS NOT NULL
                 AND LOWER(BTRIM(o.name)) <> LOWER('объект ' || o.id)
                    THEN BTRIM(o.name)
                ELSE 'Новостройка №' || o.id
            END
        ) AS name,
        COALESCE(
            NULLIF(BTRIM(g.address), ''),
            CASE
                WHEN CHAR_LENGTH(BTRIM(o.address)) <= 200
                    THEN NULLIF(BTRIM(o.address), '')
            END
        ) AS address,
        g.lat,
        g.lon
    FROM objects AS o
    JOIN object_geo AS g ON g.object_id = o.id
    WHERE g.lat IS NOT NULL AND g.lon IS NOT NULL
    ORDER BY o.id
    """
)


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate the great-circle distance between two points, in meters."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    haversine = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_METERS * math.asin(math.sqrt(min(1.0, haversine)))


def format_address(address: str | None) -> str:
    if not address:
        return "Адрес не указан"

    matches = list(KAZAN_MARKER.finditer(address))
    if matches:
        address = address[matches[-1].end():]

    address = address.strip(" \t\r\n,;:-–—.")
    return address or "Адрес не указан"


@app.get("/api/objects", response_model=list[dict[str, Any]])
async def get_objects(
    lat: float | None = Query(default=None, ge=-90, le=90),
    lng: float | None = Query(default=None, ge=-180, le=180),
    radius: int = Query(default=1000, ge=500, le=2000),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """Return mapped developments, optionally filtered around a point."""
    if (lat is None) != (lng is None):
        raise HTTPException(status_code=422, detail="Параметры lat и lng нужно передавать вместе")

    try:
        result = await session.execute(OBJECTS_QUERY)
        objects = [
            {
                "id": str(row.id),
                "name": row.name,
                "address": format_address(row.address),
                "lat": row.lat,
                "lng": row.lon,
                "price": None,
                "sales_pace": None,
            }
            for row in result
        ]
    except SQLAlchemyError as exc:
        logger.error("PostgreSQL request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Не удалось получить объекты из базы данных",
        ) from None

    if lat is not None and lng is not None:
        nearby = []
        for item in objects:
            distance = haversine_meters(lat, lng, item["lat"], item["lng"])
            if distance <= radius:
                nearby.append({**item, "distance_m": round(distance)})
        return sorted(nearby, key=lambda item: item["distance_m"])

    return objects


app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
