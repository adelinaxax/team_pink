"""
geo_osm.py - названия ЖК из OpenStreetMap по координатам центра участка.

Работает поверх таблиц geo_nspd.py: берёт lat/lon из object_plots (статус ok)
и запрашивает Overpass API для поиска ближайших зданий с тегом name.

    python geo_osm.py run                    # все ok-участки без osm_name
    python geo_osm.py run --force            # перезапросить и уже заполненные
    python geo_osm.py run --object 21683     # только один объект
    python geo_osm.py run --radius 60        # радиус поиска, м (по умолчанию 80)
    python geo_osm.py run --verbose          # показать всех кандидатов
    python geo_osm.py run --debug            # сохранить сырые ответы Overpass
    python geo_osm.py show                   # что записалось

Overpass API - бесплатный публичный сервис. Правило вежливости:
~1 запрос в 1.5 сек, при 502/504 - ретрай с паузой и переход на зеркало.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "novostroyki.db"
DEBUG_DIR = BASE_DIR / "data" / "overpass_debug"

# Публичные зеркала Overpass. Пробуем по очереди, пока не ответит хоть одно.
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

HEADERS = {
    "User-Agent": "kazan-newbuild-research/0.1 (student project)",
    "Accept": "application/json",
}

DELAY = 1.5             # пауза между успешными запросами, сек
RETRY_BASE = 1.0        # базовая пауза ретрая (1, 3, 7 сек)
RETRY_ATTEMPTS = 3      # попыток на одно зеркало

# Приоритеты типов объектов в OSM. Чем больше, тем предпочтительнее.
PRIORITY = {
    ("building", "apartments"):     5,   # ЖК как многоэтажка
    ("building", "residential"):    4,   # жилой дом
    ("building", "construction"):   3,   # стройка (для новых ЖК)
    ("landuse", "residential"):     2,   # жилой район / массив
}
MIN_PRIORITY = 2

# Вес приоритета при выборе: score = priority * PRIORITY_WEIGHT - distance
# При 80 м радиус: apartments в 80 м (5*200-80=920) > residential в 20 м (4*200-20=780).
PRIORITY_WEIGHT = 200.0


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    if not DB_PATH.exists():
        sys.exit(f"База не найдена: {DB_PATH}")
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        _migrate(con)
    except sqlite3.OperationalError as exc:
        sys.exit(f"{exc}\nСначала: python geo.py scan и python geo_nspd.py run")
    return con


def _migrate(con: sqlite3.Connection) -> None:
    have = {r["name"] for r in con.execute("PRAGMA table_info(object_plots)")}
    required = {"object_id", "cadastral", "status", "lat", "lon"}
    missing = required - have
    if missing:
        raise sqlite3.OperationalError(
            f"в object_plots нет колонок: {sorted(missing)}")
    if "osm_name" not in have:
        con.execute("ALTER TABLE object_plots ADD COLUMN osm_name TEXT")
    if "osm_type" not in have:
        con.execute("ALTER TABLE object_plots ADD COLUMN osm_type TEXT")
    con.commit()


# ------------------------------ расстояние ---------------------------------
def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Приблизительное расстояние между двумя точками в метрах (haversine)."""
    R = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# ------------------------------ Overpass -----------------------------------
def _priority_of(tags: dict) -> tuple[int, str]:
    b = (tags.get("building") or "").lower()
    lu = (tags.get("landuse") or "").lower()
    if b:
        p = PRIORITY.get(("building", b), 0)
        return (p, b) if p else (0, f"building={b}")
    if lu:
        p = PRIORITY.get(("landuse", lu), 0)
        return (p, lu) if p else (0, f"landuse={lu}")
    return 0, "?"


def _build_query(lat: float, lon: float, radius: float) -> str:
    return f"""
    [out:json][timeout:25];
    (
      way["building"]["name"](around:{radius},{lat},{lon});
      relation["building"]["name"](around:{radius},{lat},{lon});
      way["landuse"="residential"]["name"](around:{radius},{lat},{lon});
      relation["landuse"="residential"]["name"](around:{radius},{lat},{lon});
    );
    out tags center;
    """


def _post_one(endpoint: str, query: str, timeout: float) -> tuple[int, dict | None]:
    """Один POST к Overpass. Возвращает (status_code, json|None)."""
    try:
        with httpx.Client(timeout=timeout, headers=HEADERS) as client:
            r = client.post(endpoint, data={"data": query})
        if r.status_code == 200:
            try:
                return 200, r.json()
            except json.JSONDecodeError:
                return 200, None
        return r.status_code, None
    except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError,
            httpx.RemoteProtocolError):
        return -1, None


def query_overpass(lat: float, lon: float, radius: float = 50,
                   debug: bool = False) -> list:
    """Пробует все зеркала по очереди; на каждом - до RETRY_ATTEMPTS попыток."""
    query = _build_query(lat, lon, radius)
    last_status = "no attempt"

    for ep in OVERPASS_ENDPOINTS:
        for attempt in range(RETRY_ATTEMPTS):
            status, data = _post_one(ep, query, timeout=40)
            if status == 200 and data is not None:
                if debug:
                    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
                    fname = f"{lat:.6f}_{lon:.6f}_r{int(radius)}.json"
                    (DEBUG_DIR / fname).write_text(
                        json.dumps(data, ensure_ascii=False, indent=1)[:200_000],
                        encoding="utf-8")
                return data.get("elements", [])
            last_status = f"{ep} -> HTTP {status}" if status > 0 else f"{ep} -> сетевая ошибка"
            # сетевая ошибка или 5xx - смысл ретраить; 4xx (кроме 429) - нет
            if 400 <= status < 500 and status != 429:
                break
            time.sleep(RETRY_BASE * (2 ** attempt) + 0.5)
        # переходим к следующему зеркалу

    print(f"    все зеркала Overpass не ответили (последнее: {last_status})")
    return []


# ------------------------------ выбор лучшего ------------------------------
def pick_best(elements: list, center_lat: float, center_lon: float,
              min_priority: int = MIN_PRIORITY,
              verbose: bool = False) -> dict | None:
    """Выбирает ЖК по формуле: score = priority * PRIORITY_WEIGHT - distance.
    Возвращает первого по score или None."""
    cands = []
    for el in elements:
        tags = el.get("tags", {})
        name = (tags.get("name:ru") or tags.get("name") or "").strip()
        if not name:
            continue
        pr, kind = _priority_of(tags)
        if pr < min_priority:
            continue

        center = el.get("center") or {}
        el_lat, el_lon = center.get("lat"), center.get("lon")
        if el_lat is None or el_lon is None:
            # можно взять среднее из geometry, но в нашем запросе out center
            dist = 1e9
        else:
            dist = distance_m(center_lat, center_lon, el_lat, el_lon)

        score = pr * PRIORITY_WEIGHT - dist
        cands.append({
            "name": name,
            "priority": pr,
            "kind": kind,
            "osm_type": el.get("type"),
            "osm_id": el.get("id"),
            "distance": dist,
            "score": score,
        })

    if not cands:
        return None
    cands.sort(key=lambda c: -c["score"])

    if verbose:
        print(f"    кандидатов: {len(cands)}, топ-3:")
        for c in cands[:3]:
            print(f"      {c['score']:7.1f}  "
                  f"pri={c['priority']} dist={c['distance']:5.0f}м  "
                  f"{c['kind']:<11}  {c['name']}")

    return cands[0]


# ------------------------------- команды -----------------------------------
def cmd_run(force: bool, object_id: str | None,
            radius: float, delay: float, verbose: bool, debug: bool) -> None:
    con = connect()

    sql = ("SELECT object_id, cadastral, lat, lon FROM object_plots "
           "WHERE status='ok' AND lat IS NOT NULL AND lon IS NOT NULL")
    params: list = []
    if not force:
        sql += " AND osm_name IS NULL"
    if object_id:
        sql += " AND object_id = ?"
        params.append(object_id)
    sql += " ORDER BY object_id, cadastral"

    todo = con.execute(sql, params).fetchall()
    if not todo:
        print("Нет участков для запроса (нужны ok-участки с координатами; "
              "--force чтобы перезапросить уже заполненные).")
        return

    print(f"К запросу: {len(todo)} участков. Радиус {radius:.0f} м, "
          f"пауза {delay} сек. Зеркал: {len(OVERPASS_ENDPOINTS)}.")

    for n, r in enumerate(todo, 1):
        try:
            els = query_overpass(r["lat"], r["lon"], radius=radius, debug=debug)
        except Exception as exc:  # noqa: BLE001
            print(f"[{n}/{len(todo)}] {r['cadastral']}: ОШИБКА "
                  f"{type(exc).__name__}: {exc}")
            time.sleep(delay)
            continue

        if not els:
            print(f"[{n}/{len(todo)}] {r['cadastral']} (объект {r['object_id']}): "
                  f"пустой ответ Overpass")
            time.sleep(delay)
            continue

        best = pick_best(els, r["lat"], r["lon"], verbose=verbose)

        if best:
            con.execute(
                "UPDATE object_plots SET osm_name=?, osm_type=? "
                "WHERE object_id=? AND cadastral=?",
                (best["name"], best["kind"], r["object_id"], r["cadastral"]))
            con.commit()
            print(f"[{n}/{len(todo)}] {r['cadastral']} (объект {r['object_id']}): "
                  f"{best['name']}  [{best['kind']}, "
                  f"{best['osm_type']}/{best['osm_id']}, "
                  f"{best['distance']:.0f}м]")
        else:
            print(f"[{n}/{len(todo)}] {r['cadastral']} (объект {r['object_id']}): "
                  f"подходящего названия нет")
        time.sleep(delay)


def cmd_show() -> None:
    con = connect()
    rows = con.execute("""
        SELECT p.object_id, p.cadastral, p.osm_name, p.osm_type,
               o.name AS obj_name
          FROM object_plots p
          LEFT JOIN objects o ON o.id = p.object_id
         WHERE p.status = 'ok'
         ORDER BY p.object_id, p.cadastral
    """).fetchall()
    if not rows:
        print("Нет ok-участков.")
        return
    for r in rows:
        nm = r["osm_name"] or "—"
        kind = f" [{r['osm_type']}]" if r["osm_type"] else ""
        print(f"{r['object_id']:<8} {r['cadastral']:<22} {nm}{kind}")
        if r["obj_name"]:
            print(f"         {r['obj_name']}")


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="запросить Overpass API по координатам")
    r.add_argument("--force", action="store_true",
                   help="перезапросить уже заполненные osm_name")
    r.add_argument("--object", dest="object_id", default=None,
                   help="только один объект")
    r.add_argument("--radius", type=float, default=80,
                   help="радиус поиска в метрах (по умолчанию 80)")
    r.add_argument("--delay", type=float, default=DELAY,
                   help="пауза между запросами, сек (по умолчанию 1.5)")
    r.add_argument("--verbose", action="store_true",
                   help="показать всех кандидатов с приоритетами и расстояниями")
    r.add_argument("--debug", action="store_true",
                   help="сохранить сырые ответы Overpass в data/overpass_debug")

    sub.add_parser("show", help="показать названия из OSM")

    args = ap.parse_args()
    cmd = args.cmd or "run"
    if cmd == "run":
        cmd_run(args.force, args.object_id, args.radius,
                args.delay, args.verbose, args.debug)
    elif cmd == "show":
        cmd_show()


if __name__ == "__main__":
    main()
