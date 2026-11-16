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
            # Парсим дату
            ready_date = None
            if item.get("ready_date"):
                try:
                    ready_date = datetime.strptime(item["ready_date"], "%Y-%m-%d").date()
                except ValueError:
                    pass
                    
            name = normalize_object_name(item.get("name"))
            
            obj = Object(
                id=int(item["id"]),
                name=name,
                address=item.get("address"),
                address_source="domrf",
                lat=item.get("lat"),
                lon=item.get("lng"),
                site_status=item.get("site_status"),
                ready_date=ready_date
            )
            # merge обновит запись, если объект с таким id уже есть, или создаст новую
            await session.merge(obj)
            
        await session.commit()
        print(f"Успешно загружено {len(objects_data)} объектов в таблицу objects.")

if __name__ == "__main__":
    asyncio.run(
        run_seeder(),
        loop_factory=asyncio.SelectorEventLoop
    )