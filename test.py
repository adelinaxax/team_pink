import asyncio
import re
import httpx
from sqlalchemy import select
from backend.database import _get_session_factory
from backend.models import Object

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
HEADERS = {
    "User-Agent": "kazan-newbuild-research/0.2 (test script for student project)",
    "Accept": "application/json",
}

# Список слов-паразитов, которые OSM пихает в начало адреса (магазины, ТЦ, вывески)
JUNK_PREFIXES = [
    "магнит", "пятерочка", "красное и белое", "кит", "ривьера", 
    "окинава", "лента", "спар", "spar", "аптека", "wildberries", "ozon"
]

def clean_osm_address(display_name: str) -> str:
    """Убирает коммерческие вывески в начале адреса и оставляет суть."""
    parts = [p.strip() for p in display_name.split(",")]
    
    # Если первый кусок похож на магазин/ТЦ — сносим его
    if parts and any(junk in parts[0].lower() for junk in JUNK_PREFIXES):
        parts.pop(0)
        
    # Собираем обратно до города (оставляем улицу, дом, ЖК и район)
    cleaned_parts = []
    for p in parts:
        if "федеральный округ" in p.lower() or "городской округ" in p.lower():
            continue
        cleaned_parts.append(p)
        if "казань" in p.lower():
            break
            
    return ", ".join(cleaned_parts)

async def test_clean_osm():
    session_factory = _get_session_factory()
    
    async with session_factory() as session:
        result = await session.execute(
            select(Object).where(Object.lat.isnot(None), Object.lon.isnot(None)).limit(10)
        )
        objects = result.scalars().all()

    if not objects:
        print("В базе нет объектов с координатами!")
        return

    print(f"Тестируем очистку OSM-адресов для {len(objects)} объектов...\n")
    
    async with httpx.AsyncClient(timeout=15.0) as client:
        for i, obj in enumerate(objects, 1):
            lat, lon = float(obj.lat), float(obj.lon)
            
            params = {
                "lat": f"{lat:.7f}",
                "lon": f"{lon:.7f}",
                "format": "jsonv2",
                "addressdetails": 1,
                "zoom": 18,
            }

            try:
                if i > 1:
                    await asyncio.sleep(1.1)
                    
                response = await client.get(NOMINATIM_URL, params=params, headers=HEADERS)
                response.raise_for_status()
                data = response.json()
                
                raw_name = data.get("display_name", "")
                smart_address = clean_osm_address(raw_name)
                
                print(f"[{i}/10] ID {obj.id}:")
                print(f"  Было (Дом.РФ):  {obj.address}")
                print(f"  Сырой OSM:    {raw_name}")
                print(f"  ✨ Чистый адрес: {smart_address}\n")
                
            except Exception as e:
                print(f"[{i}/10] ID {obj.id}: Ошибка -> {e}\n")

if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(test_clean_osm())