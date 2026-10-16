from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_ROOT / "data" / "objects.json"
FRONTEND_DIR = PROJECT_ROOT / "frontend"

app = FastAPI(title="Анализ рынка новостроек Казани", version="0.1.0")
EARTH_RADIUS_METERS = 6_371_000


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


@app.get("/api/objects", response_model=list[dict[str, Any]])
async def get_objects(
    lat: float | None = Query(default=None, ge=-90, le=90),
    lng: float | None = Query(default=None, ge=-180, le=180),
    radius: int = Query(default=1000, ge=500, le=2000),
) -> list[dict[str, Any]]:
    """Return mock residential developments, optionally filtered around a point."""
    if (lat is None) != (lng is None):
        raise HTTPException(status_code=422, detail="Параметры lat и lng нужно передавать вместе")

    try:
        with DATA_FILE.open(encoding="utf-8") as objects_file:
            objects = json.load(objects_file)
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail="Не удалось прочитать файл объектов") from exc

    if not isinstance(objects, list):
        raise HTTPException(status_code=500, detail="Файл объектов должен содержать список")

    if lat is not None and lng is not None:
        nearby = []
        for item in objects:
            distance = haversine_meters(lat, lng, float(item["lat"]), float(item["lng"]))
            if distance <= radius:
                nearby.append({**item, "distance_m": round(distance)})
        return sorted(nearby, key=lambda item: item["distance_m"])

    return objects


app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
