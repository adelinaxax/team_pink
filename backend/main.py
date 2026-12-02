import asyncio
import threading
import time
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session
from backend.models import Object
from backend.object_price_stats import router as price_stats_router

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DOMRF_HOST = "xn--80az8a.xn--d1aqf.xn--p1ai"
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_CACHE_TTL = 60 * 60
IMAGE_ERROR_CACHE_TTL = 5 * 60

PLACEHOLDER_SVG = '''<svg xmlns="http://www.w3.org/2000/svg" width="640" height="420" viewBox="0 0 640 420">
<rect width="640" height="420" fill="#eef1f4"/>
<g fill="none" stroke="#9aa6b2" stroke-width="5" stroke-linejoin="round">
 <path d="M230 300V156l90-48 90 48v144M260 300v-92h120v92M290 170h20m40 0h20M290 194h20m40 0h20"/>
 <path d="M205 300h230"/>
</g>
<text x="320" y="350" text-anchor="middle" font-family="Arial,sans-serif" font-size="22" fill="#6b7785">Изображение пока недоступно</text>
</svg>'''.encode("utf-8")


class SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        parsed = urllib.parse.urlsplit(new_url)
        if parsed.scheme != "https" or parsed.hostname != DOMRF_HOST:
            return None
        return super().redirect_request(request, response, code, message, headers, new_url)


def image_media_type(content: bytes) -> str | None:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_image_url(image_url: Any) -> str | None:
    if not isinstance(image_url, str) or not image_url:
        return None
    parsed = urllib.parse.urlsplit(image_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != DOMRF_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/api/ext/file/")
    ):
        return None
    return image_url


_image_cache: dict[str, tuple[float, bytes, str, bool]] = {}
_image_cache_lock = threading.Lock()


def fetch_image_cached(image_url: str) -> tuple[bytes, str, bool]:
    now = time.time()
    with _image_cache_lock:
        cached = _image_cache.get(image_url)
        if cached and cached[0] > now:
            return cached[1], cached[2], cached[3]

    request = urllib.request.Request(
        image_url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "image/*,*/*;q=0.8",
            "Referer": f"https://{DOMRF_HOST}/",
        },
    )
    opener = urllib.request.build_opener(SameHostRedirectHandler())

    try:
        with opener.open(request, timeout=25) as upstream_response:
            content_length = upstream_response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_IMAGE_BYTES:
                raise ValueError("изображение больше 5 МБ")
            content = upstream_response.read(MAX_IMAGE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        fallback = (PLACEHOLDER_SVG, "image/svg+xml", True)
        with _image_cache_lock:
            _image_cache[image_url] = (now + IMAGE_ERROR_CACHE_TTL, *fallback)
        return fallback

    if len(content) > MAX_IMAGE_BYTES:
        fallback = (PLACEHOLDER_SVG, "image/svg+xml", True)
    else:
        media_type = image_media_type(content)
        fallback = (
            (PLACEHOLDER_SVG, "image/svg+xml", True)
            if media_type is None
            else (content, media_type, False)
        )

    ttl = IMAGE_ERROR_CACHE_TTL if fallback[2] else IMAGE_CACHE_TTL
    with _image_cache_lock:
        _image_cache[image_url] = (now + ttl, *fallback)
    return fallback


app = FastAPI(title="Анализ рынка новостроек Казани", version="0.4.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(price_stats_router)

LATEST_VALID_SALES_CTE = """
    ValidSales AS (
        SELECT
            d.id,
            d.object_id,
            d.decl_date,
            s.residential_price,
            s.residential_area,
            s.residential_ddu_count
        FROM documents d
        JOIN sales_19_7 s ON s.document_id = d.id
        WHERE d.has_sales_data = TRUE
          AND d.is_valid_for_analytics = TRUE
          AND d.decl_date IS NOT NULL
          AND s.residential_ddu_count > 0
          AND s.residential_area > 0
          AND s.residential_price > 0
          AND s.residential_price BETWEEN s.residential_area * 10000 AND s.residential_area * 2000000
    ),
    SalesDeltas AS (
        SELECT
            id,
            object_id,
            decl_date,
            residential_price,
            residential_area,
            (residential_price - LAG(residential_price) OVER w) AS delta_price,
            (residential_area - LAG(residential_area) OVER w) AS delta_area,
            (residential_ddu_count - LAG(residential_ddu_count) OVER w) AS delta_ddu,
            GREATEST(
                1,
                (EXTRACT(YEAR FROM decl_date)::int - EXTRACT(YEAR FROM LAG(decl_date) OVER w)::int) * 12 +
                (EXTRACT(MONTH FROM decl_date)::int - EXTRACT(MONTH FROM LAG(decl_date) OVER w)::int)
            ) AS m_diff
        FROM ValidSales
        WINDOW w AS (PARTITION BY object_id ORDER BY decl_date, id)
    ),
    LatestValidSales AS (
        SELECT DISTINCT ON (object_id)
            object_id,
            delta_price,
            delta_area,
            delta_ddu,
            m_diff
        FROM SalesDeltas
        WHERE delta_ddu > 0
          AND delta_area >= 15
          AND delta_price > 0
          AND delta_price BETWEEN delta_area * 10000 AND delta_area * 2000000
          AND delta_price * residential_area
              BETWEEN residential_price * delta_area * 0.35
                  AND residential_price * delta_area * 2.5
        ORDER BY object_id, decl_date DESC, id DESC
    )
"""


@app.get("/api/objects")
async def get_objects(
    lat: float | None = Query(default=None, ge=-90, le=90),
    lng: float | None = Query(default=None, ge=-180, le=180),
    radius: int = Query(default=1000, ge=100, le=5000),
    session: AsyncSession = Depends(get_session),
):
    if (lat is None) != (lng is None):
        raise HTTPException(
            status_code=422,
            detail="Параметры lat и lng нужно передавать вместе",
        )

    if lat is not None and lng is not None:
        query = text(f"""
            WITH {LATEST_VALID_SALES_CTE},
            ObjectsWithDistance AS (
                SELECT
                    o.id, o.name, o.address, o.lat, o.lon,
                    o.site_status, o.ready_date, o.miniature_url,
                    ROUND(6371000 * acos(
                        LEAST(1.0, GREATEST(-1.0,
                            cos(radians(:lat)) * cos(radians(o.lat)) *
                            cos(radians(o.lon) - radians(:lng)) +
                            sin(radians(:lat)) * sin(radians(o.lat))
                        ))
                    )) AS distance_m
                FROM objects o
                WHERE o.lat IS NOT NULL AND o.lon IS NOT NULL
            )
            SELECT
                o.id, o.name, o.address, o.lat, o.lon,
                o.site_status, o.ready_date, o.miniature_url,
                o.distance_m,
                lvs.delta_price, lvs.delta_area, lvs.delta_ddu, lvs.m_diff
            FROM ObjectsWithDistance o
            LEFT JOIN LatestValidSales lvs ON lvs.object_id = o.id
            WHERE o.distance_m <= :radius
            ORDER BY o.distance_m ASC NULLS LAST;
        """)
        result = await session.execute(
            query, {"lat": lat, "lng": lng, "radius": radius}
        )
    else:
        query = text(f"""
            WITH {LATEST_VALID_SALES_CTE}
            SELECT
                o.id, o.name, o.address, o.lat, o.lon,
                o.site_status, o.ready_date, o.miniature_url,
                NULL AS distance_m,
                lvs.delta_price, lvs.delta_area, lvs.delta_ddu, lvs.m_diff
            FROM objects o
            LEFT JOIN LatestValidSales lvs ON lvs.object_id = o.id;
        """)
        result = await session.execute(query)

    rows = result.fetchall()
    objects = []

    for r in rows:
        analytic_price = (
            round(float(r.delta_price) / float(r.delta_area))
            if r.delta_area and r.delta_price
            else None
        )

        objects.append({
            "id": r.id,
            "name": r.name,
            "address": r.address,
            "lat": float(r.lat) if r.lat is not None else None,
            "lng": float(r.lon) if r.lon is not None else None,
            "site_status": {"Сданные": "Сдан", "Строящиеся": "Строится"}.get(
                r.site_status, r.site_status
            ),
            "ready_date": str(r.ready_date) if r.ready_date else None,
            "image_url": f"/api/objects/{r.id}/image" if r.miniature_url else None,
            "distance_m": int(r.distance_m) if r.distance_m is not None else None,
            "price": analytic_price,
            "sales_pace": (
                round(float(r.delta_ddu) / max(1, int(r.m_diff)), 1)
                if r.delta_ddu is not None and r.m_diff is not None
                else None
            ),
        })
    return objects


@app.get("/api/objects/{obj_id}/image", include_in_schema=False)
async def get_object_image(
    obj_id: int, session: AsyncSession = Depends(get_session)
) -> Response:
    obj = await session.scalar(select(Object).where(Object.id == obj_id))

    if not obj or not obj.miniature_url:
        return Response(
            content=PLACEHOLDER_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=300", "X-Image-Fallback": "1"},
        )

    image_url = validate_image_url(obj.miniature_url)
    if image_url is None:
        return Response(
            content=PLACEHOLDER_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=300", "X-Image-Fallback": "1"},
        )

    # Запускаем синхронную блокирующую загрузку в отдельном потоке, чтобы не тормозить FastAPI
    content, media_type, is_fallback = await asyncio.to_thread(
        fetch_image_cached, image_url
    )

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=300" if is_fallback else "public, max-age=86400",
            "X-Image-Fallback": "1" if is_fallback else "0",
        },
    )


if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")