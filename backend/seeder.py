# backend/seeder.py
import asyncio
import json
from pathlib import Path
from datetime import datetime

# Импортируем из твоих новых файлов
from backend.database import _get_session_factory
from backend.models import Object
from backend.utils.cleaners import normalize_object_name

async def run_seeder():
    path = Path("data/domrf_objects.json")
    if not path.exists():
        print(f"Файл {path} не найден")
        return
        
    with open(path, encoding="utf-8") as f:
        objects_data = json.load(f)

    session_factory = _get_session_factory()
    async with session_factory() as session:
        for item in objects_data:
            ready_date = None
            if item.get("ready_date"):
                try:
                    ready_date = datetime.strptime(item["ready_date"], "%Y-%m-%d").date()
                except ValueError:
                    pass
                    
            name = normalize_object_name(item.get("name"))
            
            # Ищем ссылку на картинку в различных форматах Дом.РФ
            photo_url = item.get("image_url")
            if not photo_url:
                photo_data = item.get("objRenderPhotoSize") or item.get("photoRenderDTO")
                if isinstance(photo_data, list) and photo_data:
                    photo_url = photo_data[0].get("objRenderPhotoUrl")
                elif isinstance(photo_data, dict):
                    photo_url = photo_data.get("objRenderPhotoUrl")
            
            if photo_url and photo_url.startswith("/"):
                photo_url = f"https://xn--80az8a.xn--d1aqf.xn--p1ai{photo_url}"
            
            obj = Object(
                id=int(item["id"]),
                name=name,
                address=item.get("address"),
                address_source="domrf",
                lat=item.get("lat"),
                lon=item.get("lng"),
                site_status=item.get("site_status"),
                ready_date=ready_date,
                miniature_url=photo_url
            )
            await session.merge(obj)
            
        await session.commit()
        print(f"Успешно загружено {len(objects_data)} объектов в таблицу objects.")

if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(run_seeder())