import json
import re
from pathlib import Path

from db import connect

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
OUTPUT_PATH = PROJECT_ROOT / "data" / "objects.json"
KAZAN_MARKER = re.compile(r"\bг(?:ород)?\.?\s*Казань\b", re.IGNORECASE)


def format_address(address: str | None) -> str:
    if not address:
        return "Адрес не указан"

    matches = list(KAZAN_MARKER.finditer(address))
    if matches:
        address = address[matches[-1].end():]

    address = address.strip(" \t\r\n,;:-–—.")
    return address or "Адрес не указан"


def export_objects() -> tuple[int, int]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT o.id, o.name,
                   COALESCE(
                       NULLIF(TRIM(g.address), ''),
                       CASE WHEN LENGTH(TRIM(o.address)) <= 200 THEN NULLIF(TRIM(o.address), '') END
                   ) AS address,
                   g.lat, g.lon,
                   (
                       SELECT NULLIF(TRIM(p.osm_name), '')
                       FROM object_plots p
                       WHERE p.object_id = o.id AND TRIM(COALESCE(p.osm_name, '')) != ''
                       ORDER BY p.osm_name
                       LIMIT 1
                   ) AS osm_name
            FROM objects o
            JOIN object_geo g ON g.object_id = o.id
            WHERE g.lat IS NOT NULL AND g.lon IS NOT NULL
            ORDER BY o.id
            """
        ).fetchall()

    objects = []
    osm_named_count = 0
    for row in rows:
        object_id = row["id"]
        source_name = row["name"]
        address = row["address"]
        lat = row["lat"]
        lng = row["lon"]
        osm_name = row["osm_name"]
        if osm_name:
            name = osm_name
            osm_named_count += 1
        elif source_name and source_name.strip().casefold() != f"объект {object_id}".casefold():
            name = source_name.strip()
        else:
            name = f"Новостройка №{object_id}"

        objects.append({
            "id": str(object_id),
            "name": name,
            "address": format_address(address),
            "lat": lat,
            "lng": lng,
            "price": None,
            "sales_pace": None,
        })

    if not objects:
        raise ValueError("В Neon не найдено объектов с координатами.")

    OUTPUT_PATH.write_text(
        json.dumps(objects, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return len(objects), osm_named_count


if __name__ == "__main__":
    total, named = export_objects()
    print(f"Экспортировано объектов: {total}; названий из OSM: {named}")
    print(f"Файл карты: {OUTPUT_PATH}")
