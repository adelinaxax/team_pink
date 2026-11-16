# backend/main.py
import math
from fastapi import FastAPI, Depends, Query, HTTPException
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from pathlib import Path

from backend.database import get_session

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"

app = FastAPI(title="Анализ рынка новостроек Казани", version="0.3.0")

@app.get("/api/objects")
async def get_objects(
    lat: float | None = Query(default=None, ge=-90, le=90),
    lng: float | None = Query(default=None, ge=-180, le=180),
    radius: int = Query(default=1000, ge=500, le=2000),
    session: AsyncSession = Depends(get_session)
):
    if (lat is None) != (lng is None):
        raise HTTPException(status_code=422, detail="Параметры lat и lng нужно передавать вместе")

    # Сверхмощный SQL: 
    # 1. Считает Гаверсинус.
    # 2. CTE (SalesDeltas) вычисляет прирост продаж (S2 - S1) для каждого документа через LAG().
    # 3. DISTINCT ON (o.id) берет только самую свежую валидную декларацию для расчета цены.
    
    haversine_sql = "NULL"
    where_clause = ""
    
    if lat and lng:
        haversine_sql = f"""
            ROUND(6371000 * acos(
                cos(radians({lat})) * cos(radians(o.lat)) * 
                cos(radians(o.lon) - radians({lng})) + 
                sin(radians({lat})) * sin(radians(o.lat))
            ))
        """
        where_clause = f"WHERE {haversine_sql} <= {radius}"

    query = text(f"""
        WITH SalesDeltas AS (
            SELECT 
                d.object_id,
                d.decl_date,
                (s.residential_price - LAG(s.residential_price) OVER w) AS delta_price,
                (s.residential_area - LAG(s.residential_area) OVER w) AS delta_area,
                (s.residential_ddu_count - LAG(s.residential_ddu_count) OVER w) AS delta_ddu
            FROM documents d
            JOIN sales_19_7 s ON s.document_id = d.id
            WHERE d.has_sales_data = TRUE
            WINDOW w AS (PARTITION BY d.object_id ORDER BY d.decl_date)
        ),
        LatestValidSales AS (
            SELECT DISTINCT ON (object_id) 
                object_id, 
                delta_price, 
                delta_area, 
                delta_ddu
            FROM SalesDeltas
            WHERE delta_ddu > 0 AND delta_area > 0 -- Игнорируем расторжения
            ORDER BY object_id, decl_date DESC
        )
        SELECT 
            o.id, o.name, o.address, o.lat, o.lon, 
            o.developer_name, o.site_status, o.ready_date,
            o.api_price, o.api_sold_percent, o.miniature_url,
            {haversine_sql} AS distance_m,
            lvs.delta_price, lvs.delta_area, lvs.delta_ddu
        FROM objects o
        LEFT JOIN LatestValidSales lvs ON lvs.object_id = o.id
        {where_clause}
        ORDER BY distance_m ASC NULLS LAST;
    """)

    result = await session.execute(query)
    rows = result.fetchall()

    objects = []
    for r in rows:
        # Расчет аналитической цены (наша фин.модель из PDF)
        analytic_price = round(float(r.delta_price / r.delta_area)) if r.delta_area else None
        
        objects.append({
            "id": r.id,
            "name": r.name,
            "address": r.address,
            "lat": float(r.lat) if r.lat else None,
            "lng": float(r.lon) if r.lon else None,
            "site_status": "Сдан" if r.site_status == "Сданные" else r.site_status,
            "ready_date": r.ready_date.isoformat() if r.ready_date else None,
            "image_url": f"/api/objects/{r.id}/image" if r.miniature_url else None,
            "distance_m": int(r.distance_m) if r.distance_m is not None else None,
            
            # Новые аналитические поля для фронтенда!
            "price": analytic_price, 
            "sales_pace": int(r.delta_ddu) if r.delta_ddu else None,
            
            # Для справки, если захочешь вывести
            "api_price_reference": float(r.api_price) if r.api_price else None,
        })

    return objects

@app.get("/api/objects/{obj_id}/image", include_in_schema=False)
async def get_object_image(obj_id: int, session: AsyncSession = Depends(get_session)):
    """
    Проксирует картинку. Если ее нет, фронт получит SVG-заглушку (как у тебя сейчас).
    Для решения проблемы комплексов: можно добавить SQL-логику поиска фото у соседей.
    """
    obj = await session.scalar(select(Object).where(Object.id == obj_id))
    if not obj or not obj.miniature_url:
        raise HTTPException(status_code=404)
    # Здесь логика fetch_image_cached из твоего старого main.py
    # ...
    return Response(content=b"...", media_type="image/jpeg")

if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")