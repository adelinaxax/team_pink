from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_ROOT / "data" / "domrf_objects.json"
OSM_CACHE_FILE = PROJECT_ROOT / "data" / "osm_address_cache.json"
DEBUG_DIR = PROJECT_ROOT / "data" / "domrf_compare_debug"

DOMRF_HOST = "xn--80az8a.xn--d1aqf.xn--p1ai"
BASE_URL = f"https://{DOMRF_HOST}"
COMPARE_PATH = "/сервисы/api/kn/compare"
COMPARE_MAX_BYTES = 15 * 1024 * 1024

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_HEADERS = {
    "User-Agent": "kazan-newbuild-research/0.2 (reverse geocoding for a student project)",
    "Accept": "application/json",
}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow HTTPS redirects only when they remain on the trusted Dom.RF host."""

    def redirect_request(
        self,
        request: urllib.request.Request,
        response: Any,
        code: int,
        message: str,
        headers: Any,
        new_url: str,
    ) -> urllib.request.Request | None:
        parsed = urllib.parse.urlsplit(new_url)
        if parsed.scheme != "https" or parsed.hostname != DOMRF_HOST:
            return None
        return super().redirect_request(
            request, response, code, message, headers, new_url
        )


def domrf_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(SameHostRedirectHandler())


def load_json_list(path: Path) -> list[dict[str, Any]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Не удалось прочитать {path}: {exc}") from exc
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise SystemExit(f"{path} должен содержать JSON-массив объектов")
    return value


def atomic_save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = path.with_suffix(path.suffix + ".tmp")
    temporary_file.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_file.replace(path)


def find_object(value: Any, object_id: int | str) -> dict[str, Any] | None:
    target = str(object_id)
    if isinstance(value, dict):
        for key in ("objId", "objectId", "id"):
            candidate_id = value.get(key)
            if candidate_id is not None and str(candidate_id) == target:
                return value
        for nested_value in value.values():
            found = find_object(nested_value, target)
            if found is not None:
                return found
    elif isinstance(value, list):
        for nested_value in value:
            found = find_object(nested_value, target)
            if found is not None:
                return found
    return None


def fetch_compare_record(object_id: int, debug: bool = False) -> dict[str, Any]:
    query = urllib.parse.urlencode({"objectId": str(object_id)})
    path = urllib.parse.quote(COMPARE_PATH, safe="/")
    url = f"{BASE_URL}{path}?{query}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; KazanNewbuildResearch/0.2)",
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{BASE_URL}/",
        },
    )

    try:
        with domrf_opener().open(request, timeout=30) as response:
            raw = response.read(COMPARE_MAX_BYTES + 1)
            content_type = response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} при запросе compare") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"сетевая ошибка compare: {exc.reason}") from exc

    if len(raw) > COMPARE_MAX_BYTES:
        raise RuntimeError("ответ compare больше допустимых 15 МБ")

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        preview = raw[:250].decode("utf-8", errors="replace").replace("\n", " ")
        raise RuntimeError(
            f"compare вернул не JSON (Content-Type: {content_type!r}); "
            f"возможно, ответ WAF/страница проверки. Начало ответа: {preview!r}"
        ) from exc

    if not isinstance(payload, dict):
        raise RuntimeError("compare вернул JSON неожиданной структуры")

    record = find_object(payload.get("data", payload), object_id)
    if record is None:
        raise RuntimeError(f"В ответе compare не найден объект {object_id}")

    if debug:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        atomic_save_json(DEBUG_DIR / f"{object_id}.json", payload)

    return record


def validate_thumbnail_url(value: Any, object_id: int) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"У объекта {object_id} поле objMiniatureUrl имеет неверный тип")

    resolved = urllib.parse.urljoin(BASE_URL, value)
    parsed = urllib.parse.urlsplit(resolved)
    if (
        parsed.scheme != "https"
        or parsed.hostname != DOMRF_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/api/ext/file/")
    ):
        raise ValueError(
            f"Недоверенная ссылка objMiniatureUrl для объекта {object_id}: {resolved}"
        )
    return resolved


def find_address_fields(record: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = {}

    def walk(value: Any, prefix: str = "") -> None:
        if isinstance(value, dict):
            for key, nested in value.items():
                current = f"{prefix}.{key}" if prefix else str(key)
                if re.search(r"address|addr|адрес", str(key), re.IGNORECASE):
                    if isinstance(nested, (str, int, float)) or nested is None:
                        found[current] = nested
                walk(nested, current)
        elif isinstance(value, list):
            for index, nested in enumerate(value):
                walk(nested, f"{prefix}[{index}]")

    walk(record)
    return found


def run_images(args: argparse.Namespace) -> int:
    objects = load_json_list(DATA_FILE)

    if args.object_id is not None:
        selected = [x for x in objects if str(x.get("id")) == str(args.object_id)]
        if not selected:
            raise SystemExit(f"Объект {args.object_id} не найден в {DATA_FILE}")
    elif args.all:
        selected = objects[:]
    else:
        selected = [x for x in objects if not x.get("image_checked")][: args.limit]

    if not selected:
        print("Нет объектов для проверки.")
        return 0

    print(f"Проверяю {len(selected)} объектов через compare API.")
    success = 0

    for index, item in enumerate(selected, start=1):
        object_id = int(item["id"])
        if index > 1:
            time.sleep(args.delay_seconds)

        try:
            record = fetch_compare_record(object_id, debug=args.debug)
            address_fields = find_address_fields(record)
            if address_fields:
                print(f"  Адресные поля API {object_id}: {json.dumps(address_fields, ensure_ascii=False)}")
            else:
                print(f"  Адресные поля API {object_id}: не найдены в compare")

            thumbnail_url = validate_thumbnail_url(
                record.get("objMiniatureUrl"), object_id
            )
            if thumbnail_url:
                item["image_url"] = thumbnail_url
                item["image_status"] = "available"
                success += 1
                print(f"[{index}/{len(selected)}] {object_id}: ссылка на миниатюру получена")
            else:
                item["image_status"] = "not_found"
                print(f"[{index}/{len(selected)}] {object_id}: миниатюры нет")

            item["image_checked"] = True
            item["image_checked_at"] = timestamp()
            item.pop("image_error", None)
            atomic_save_json(DATA_FILE, objects)

        except Exception as exc:
            item["image_error"] = f"{type(exc).__name__}: {exc}"
            atomic_save_json(DATA_FILE, objects)
            print(f"[{index}/{len(selected)}] {object_id}: ОШИБКА: {exc}")
            if args.stop_on_error:
                return 1

    print(f"Готово: ссылки получены для {success} из {len(selected)} объектов.")
    return 0


def get_coordinates(item: dict[str, Any]) -> tuple[float, float] | None:
    pairs = (
        ("lat", "lng"),
        ("latitude", "longitude"),
        ("lat", "lon"),
        ("objLat", "objLon"),
        ("objLatitude", "objLongitude"),
    )
    for lat_key, lon_key in pairs:
        if item.get(lat_key) is None or item.get(lon_key) is None:
            continue
        try:
            lat = float(item[lat_key])
            lon = float(item[lon_key])
        except (TypeError, ValueError):
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


def format_osm_address(payload: dict[str, Any]) -> str | None:
    address = payload.get("address")
    if not isinstance(address, dict):
        return None

    street = (
        address.get("road")
        or address.get("pedestrian")
        or address.get("residential")
        or address.get("street")
        or address.get("path")
    )
    house = address.get("house_number")
    locality = address.get("suburb") or address.get("neighbourhood") or address.get("city_district")

    parts: list[str] = []
    if street:
        parts.append(str(street) + (f", {house}" if house else ""))
    elif address.get("building"):
        parts.append(str(address["building"]))
    if locality and str(locality).lower() not in {"казань", "kazan"}:
        parts.append(str(locality))

    if parts:
        return ", ".join(dict.fromkeys(parts))

    display_name = payload.get("display_name")
    if isinstance(display_name, str) and display_name.strip():
        parts = [p.strip() for p in display_name.split(",")]
        parts = [
            p for p in parts
            if p.lower() not in {"казань", "kazan", "республика татарстан", "россия", "russia"}
        ]
        return ", ".join(parts[:3]) or None
    return None


def reverse_geocode(lat: float, lon: float) -> str | None:
    query = urllib.parse.urlencode({
        "lat": f"{lat:.7f}",
        "lon": f"{lon:.7f}",
        "format": "jsonv2",
        "addressdetails": 1,
        "zoom": 18,
    })
    request = urllib.request.Request(
        f"{NOMINATIM_URL}?{query}",
        headers=NOMINATIM_HEADERS,
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        return None
    return format_osm_address(payload)


def run_osm(args: argparse.Namespace) -> int:
    objects = load_json_list(DATA_FILE)
    try:
        cache_value = json.loads(OSM_CACHE_FILE.read_text(encoding="utf-8"))
        cache = cache_value if isinstance(cache_value, dict) else {}
    except (OSError, json.JSONDecodeError):
        cache = {}

    if args.object_id is not None:
        selected = [x for x in objects if str(x.get("id")) == str(args.object_id)]
        if not selected:
            raise SystemExit(f"Объект {args.object_id} не найден в {DATA_FILE}")
    else:
        selected = objects[:]

    processed = 0
    for item in selected:
        object_id = str(item.get("id"))
        coords = get_coordinates(item)
        if coords is None:
            if args.verbose:
                print(f"{object_id}: нет корректных координат, пропуск")
            continue

        lat, lon = coords
        cache_key = f"{object_id}:{lat:.7f}:{lon:.7f}"
        if not args.force and item.get("osm_address_checked"):
            continue

        try:
            if cache_key in cache:
                address = cache[cache_key]
            else:
                if processed:
                    time.sleep(max(args.delay_seconds, 1.1))
                address = reverse_geocode(lat, lon)
                cache[cache_key] = address
                atomic_save_json(OSM_CACHE_FILE, cache)

            item["osm_address"] = address
            item["osm_address_checked"] = True
            item["osm_address_checked_at"] = timestamp()
            item["osm_address_source"] = "OpenStreetMap Nominatim" if address else None
            atomic_save_json(DATA_FILE, objects)
            processed += 1
            print(f"{object_id}: {address or 'адрес не найден'}")
        except Exception as exc:
            print(f"{object_id}: ошибка Nominatim: {exc}")
            if args.stop_on_error:
                return 1

    print(f"Проверено через OSM: {processed} объектов.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Загрузка миниатюр Дом.РФ и обратное геокодирование адресов через OSM."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    images = sub.add_parser("images", help="получить objMiniatureUrl из compare API")
    group = images.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="проверить все объекты")
    group.add_argument("--object-id", type=int, help="проверить один объект")
    images.add_argument("--limit", type=int, default=10)
    images.add_argument("--delay-seconds", type=float, default=1.2)
    images.add_argument("--debug", action="store_true", help="сохранить сырой JSON compare")
    images.add_argument("--stop-on-error", action="store_true")

    osm = sub.add_parser("osm", help="получить адрес по координатам через OSM")
    osm.add_argument("--all", action="store_true", help="проверить все объекты (по умолчанию)")
    osm.add_argument("--object-id", type=int, help="проверить один объект")
    osm.add_argument("--force", action="store_true", help="повторно проверить уже обработанные объекты")
    osm.add_argument("--delay-seconds", type=float, default=1.2)
    osm.add_argument("--verbose", action="store_true")
    osm.add_argument("--stop-on-error", action="store_true")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit должен быть положительным")
    if getattr(args, "delay_seconds", 1.1) < 1.1:
        parser.error("Для запросов Nominatim/Дом.РФ используйте паузу не менее 1.1 сек")

    if args.command == "images":
        return run_images(args)
    if args.command == "osm":
        return run_osm(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
