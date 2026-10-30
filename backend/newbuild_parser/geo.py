"""
geo.py - адрес и координаты ЖК по кадастровому номеру земельного участка (п. 12.3.1 декларации).

Работает с той же базой (data/novostroyki.db), добавляет только свои таблицы
object_plots и object_geo - существующие данные не трогает.

    python geo.py scan                    # найти кадастровые номера в PDF (папка pdf_files)
    python geo.py debug файл.pdf          # если номер не нашёлся: что видно вокруг п. 12.3.1
    python geo.py resolve                 # запросить НСПД по найденным участкам (pynspd/httpx)
    python geo.py resolve --force         # перезапросить и уже ok (обновить адрес, полигон)
    python geo.py resolve --retry         # + повторно not_found
    python geo.py resolve --object 21645  # только один объект
    python geo.py resolve --nominatim     # для ЖК без НСПД - поиск по адресу из декларации
    python geo.py show                    # все участки в базе
    python geo.py plot list 21645         # участки одного объекта
    python geo.py plot add 21645 16:50:070105:4    # добавить участок вручную
    python geo.py plot remove 21645 16:50:070105:4 # удалить участок
    python geo.py address 21645 "Казань, ул. ..."  # адрес объекта вручную
    python geo.py address 21645 --clear            # сбросить ручной адрес
    python geo.py set 21645 55.78 49.12            # координаты вручную

Источник - публичный геопортал НСПД (nspd.gov.ru). Это неофициальный API:
- основной путь - библиотека pynspd (обходит MITM-сертификат антивируса);
- резервный - httpx с verify=False (используется, если pynspd не установлен).

Для недостроенных ЖК (адрес ещё не присвоен): если у участка нет почтового адреса,
скрипт пробует найти адрес здания на участке (pynspd.tab_objects_list).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

try:
    import pymupdf as fitz
except ImportError:  # старые версии
    import fitz

try:
    from pynspd import Nspd
    from shapely.geometry import mapping as _shapely_mapping
    HAS_PYNSPD = True
except ImportError:
    HAS_PYNSPD = False

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "novostroyki.db"
PDF_DIR = BASE_DIR / "pdf_files"
DEBUG_DIR = BASE_DIR / "data" / "nspd_debug"

NSPD_URL = "https://nspd.gov.ru/api/geoportal/v2/search/geoportal"
NSPD_HEADERS = {"Referer": "https://nspd.gov.ru/map?thematic=PKK",
                "User-Agent": "Mozilla/5.0 (compatible; kazan-newbuild-research)"}
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_HEADERS = {"User-Agent": "kazan-newbuild-research/0.1 (student project)"}
DELAY = 1.5
CAD_RE = re.compile(r"\b\d{2}:\d{2}:\d{6,7}:\d+\b")
CAD_STRICT = re.compile(r"\d{2}:\d{2}:\d{4,7}:\d{1,7}")
CAD_LOOSE = re.compile(r"(?<!\d)(\d{2}:\d{2}:\d{4,7}:\d{1,7})(?!\d)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS object_plots (
    object_id   TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    cadastral   TEXT NOT NULL,
    lat REAL, lon REAL,
    address_egrn TEXT,
    geometry_json TEXT,
    status      TEXT NOT NULL DEFAULT 'new',
    error       TEXT,
    checked_at  TEXT,
    PRIMARY KEY (object_id, cadastral)
);
CREATE TABLE IF NOT EXISTS object_geo (
    object_id   TEXT PRIMARY KEY REFERENCES objects(id) ON DELETE CASCADE,
    lat REAL, lon REAL,
    address     TEXT,
    address_source TEXT,
    source      TEXT,
    quality     TEXT,
    updated_at  TEXT
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _migrate(con: sqlite3.Connection) -> None:
    """Добавляет недостающие колонки в старые базы. Безопасно вызывать каждый раз."""
    have_plots = {r["name"] for r in con.execute("PRAGMA table_info(object_plots)")}
    if "geometry_json" not in have_plots:
        con.execute("ALTER TABLE object_plots ADD COLUMN geometry_json TEXT")

    have_geo = {r["name"] for r in con.execute("PRAGMA table_info(object_geo)")}
    if "address_source" not in have_geo:
        con.execute("ALTER TABLE object_geo ADD COLUMN address_source TEXT")
        con.execute("""
            UPDATE object_geo SET address_source = CASE
                WHEN source = 'manual'    THEN 'manual'
                WHEN source = 'nominatim' THEN 'nominatim'
                WHEN source = 'nspd_plot' THEN 'nspd'
            END
            WHERE address IS NOT NULL
        """)
    con.commit()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


# =================== 1. кадастровые номера из PDF ==========================
def _clean(s: str) -> str:
    s = s.replace("\u00ad", "").replace("\u200b", "")
    s = re.sub(r"[\u2010\u2011]\s*", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _collapse_doubled(text: str) -> str:
    def fix(m: re.Match) -> str:
        s = m.group(0)
        return s[0::2] if len(s) % 2 == 0 and ":" in s else s
    return re.sub(r"(?:(\d)\1|::)+", fix, text)


def _prepare(page_texts: list[str]) -> str:
    text = _collapse_doubled(_clean(" ".join(page_texts)))
    return re.sub(r"(?<=\d)\s*:\s*(?=\d)", ":", text)


def _find_near(text: str, code: str, stops: tuple[str, ...],
               back: int = 300, fwd: int = 600) -> list[str]:
    found: list[str] = []
    for m in re.finditer(r"(?<![\d.])" + re.escape(code) + r"(?![\d.])", text):
        seg = text[m.end():m.end() + fwd]
        cut = min([i for i in (seg.find(s) for s in stops) if i >= 0] or [len(seg)])
        window = text[max(0, m.start() - back):m.start()] + " " + seg[:cut]
        for c in CAD_LOOSE.findall(window):
            for stop in stops:
                head = stop.split(".")[0]
                if c.endswith(head) and seg[:cut + len(stop)].find(c + stop[len(head):]) >= 0 \
                        and len(c.split(":")[-1]) > len(head):
                    c = c[:-len(head)]
                    break
            found.append(c)
    return found


def cadastral_from_text(page_texts: list[str]) -> tuple[list[str], str]:
    text = _prepare(page_texts)
    got = _find_near(text, "12.3.1", ("12.3.2", "13 О"))
    if got:
        return list(dict.fromkeys(got)), "12.3.1"
    got = _find_near(text, "19.1.2", ("19.2", "19.1.3"))
    if got:
        return list(dict.fromkeys(got)), "19.1.2"
    return list(dict.fromkeys(CAD_LOOSE.findall(text))), "весь документ"


def cadastral_from_pdf(path: Path) -> tuple[list[str], str]:
    with fitz.open(path) as doc:
        return cadastral_from_text([page.get_text("text") for page in doc])


def cmd_debug(pdf: Path) -> None:
    with fitz.open(pdf) as doc:
        raw_pages = [page.get_text("text") for page in doc]
    text = _prepare(raw_pages)
    print(f"Файл: {pdf.name}, страниц: {len(raw_pages)}")
    hits = [m.start() for m in re.finditer(r"(?<![\d.])12\.3\.1(?![\d.])", text)]
    print(f"Вхождений '12.3.1': {len(hits)}")
    for i in hits[:3]:
        print("  ...", repr(text[max(0, i - 200): i + 300]), "...")
    print(f"Вхождений 'адастровый': {len(re.findall('адастровый', text))}")
    print("Все номера вида NN:NN:NNNNNN:N в документе:",
          list(dict.fromkeys(CAD_LOOSE.findall(text))) or "нет")
    print("Итог поиска:", cadastral_from_text(raw_pages))


def cmd_scan(folder: Path, rescan_all: bool = False) -> None:
    files = [folder] if folder.is_file() else sorted(folder.rglob("*.pdf"))
    if not files:
        print(f"PDF не найдены: {folder}")
        return
    con = connect()
    added = 0
    for n, f in enumerate(files, 1):
        m = re.search(r"obj(\d+)", f.name)
        if not m:
            print(f"[{n}/{len(files)}] {f.name}: пропущен (в имени нет obj<ID>)")
            continue
        oid = m.group(1)
        if not con.execute("SELECT 1 FROM objects WHERE id=?", (oid,)).fetchone():
            print(f"[{n}/{len(files)}] {f.name}: объекта {oid} нет в базе - сначала python crawler.py ingest")
            continue
        if not rescan_all and con.execute("SELECT 1 FROM object_plots WHERE object_id=?", (oid,)).fetchone():
            print(f"[{n}/{len(files)}] {f.name}: объект {oid} - участок уже известен, пропуск")
            continue
        try:
            cads, where = cadastral_from_pdf(f)
        except Exception as exc:
            print(f"[{n}/{len(files)}] {f.name}: ошибка чтения - {exc}")
            continue
        if not cads:
            print(f"[{n}/{len(files)}] {f.name}: кадастровый номер не найден "
                  f"(диагностика: python geo.py debug \"{f}\")")
            continue
        new = 0
        for c in cads:
            cur = con.execute("INSERT OR IGNORE INTO object_plots (object_id, cadastral) VALUES (?,?)",
                              (oid, c))
            new += cur.rowcount
        con.commit()
        added += new
        note = "" if where == "12.3.1" else f"  (!) найден не в п. 12.3.1, а: {where} - проверьте"
        print(f"[{n}/{len(files)}] {f.name}: объект {oid}, участок: {', '.join(cads)}"
              + ("" if new else "  (уже был)") + note)
    print(f"\nНовых участков записано: {added}")


# =================== 2. НСПД: pynspd (основной путь) =======================
def _get_building_address(nspd, landplot_feat) -> str | None:
    """Ищет почтовый адрес здания на участке.
    Приоритет: жилое (МКД/жилой дом) -> любое здание с адресом -> None."""
    try:
        related = nspd.tab_objects_list(landplot_feat)
    except Exception:
        return None
    if not related:
        return None

    residential: list[str] = []
    other_buildings: list[str] = []

    for cads in related.values():
        if not cads:
            continue
        for cad in cads:
            try:
                b = nspd.find_building(cad)
            except Exception:
                continue
            if b is None:
                continue
            props = b.properties.options.model_dump()

            rec_type = (props.get("build_record_type_value") or "").strip().lower()
            if rec_type and "здан" not in rec_type:
                continue

            address = (props.get("readable_address") or "").strip()
            if not address:
                continue
            if address.lower().startswith("местоположение установлено"):
                continue

            purpose = (props.get("purpose") or "").lower()
            if "многоквартирн" in purpose or "жилой" in purpose:
                residential.append(address)
            else:
                other_buildings.append(address)

    return (residential or other_buildings or [None])[0]


def _lookup_pynspd(nspd, cad: str, debug: bool = False) -> dict | None:
    feat = nspd.find_landplot(cad)
    if feat is None:
        return None

    shape = feat.geometry.to_shape()          # в этой версии pynspd уже в EPSG:4326
    c = shape.centroid

    address = None
    raw_props = {}
    try:
        raw_props = feat.properties.options.model_dump()
        address = raw_props.get("readable_address") or None
    except Exception:
        pass

    if not address or address.lower().startswith("местоположение установлено"):
        address = _get_building_address(nspd, feat)

    result = {"lat": c.y, "lon": c.x, "address": address,
              "geometry": _shapely_mapping(shape)}

    if debug:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        (DEBUG_DIR / f"{cad.replace(':', '_')}_pynspd.json").write_text(
            json.dumps({"address": address, "geojson": result["geometry"],
                        "landplot_props": raw_props},
                       ensure_ascii=False, indent=1, default=str),
            encoding="utf-8")
    return result


# =================== 3. НСПД: httpx (резервный путь) =======================
def mercator_to_lonlat(x: float, y: float) -> tuple[float, float]:
    lon = x / 20037508.342789244 * 180.0
    lat = math.degrees(2 * math.atan(math.exp(y / 6378137.0)) - math.pi / 2)
    return lon, lat


def _find_features(obj) -> list:
    if isinstance(obj, dict):
        if isinstance(obj.get("features"), list):
            return obj["features"]
        for v in obj.values():
            r = _find_features(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_features(v)
            if r:
                return r
    return []


def _ring_centroid(ring: list) -> tuple[float, float, float]:
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        cross = x0 * y1 - x1 * y0
        a += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(a) < 1e-9:
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        return sum(xs) / len(xs), sum(ys) / len(ys), 0.0
    return cx / (3 * a), cy / (3 * a), abs(a / 2)


def geometry_center(geom: dict) -> tuple[float, float] | None:
    if not geom:
        return None
    t, c = geom.get("type"), geom.get("coordinates")
    rings: list[list] = []
    if t == "Point":
        x, y = c[0], c[1]
    else:
        if t == "Polygon":
            rings = [c[0]]
        elif t == "MultiPolygon":
            rings = [p[0] for p in c]
        else:
            return None
        best = max((_ring_centroid([tuple(p[:2]) for p in r]) for r in rings),
                   key=lambda r: r[2])
        x, y = best[0], best[1]
    if abs(x) <= 180 and abs(y) <= 90:
        return x, y
    return mercator_to_lonlat(x, y)


def _address_from_props(props: dict) -> str | None:
    flat: list[tuple[str, str]] = []

    def walk(o, prefix=""):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, f"{prefix}.{k}".lower())
        elif isinstance(o, str) and o.strip():
            flat.append((prefix, o.strip()))

    walk(props)
    for key_part in ("readable_address", "address"):
        for k, v in flat:
            if key_part in k:
                return v
    return None


def parse_nspd(data: dict, cad: str) -> dict | None:
    feats = _find_features(data)
    if not feats:
        return None
    pick = None
    for f in feats:
        if cad in json.dumps(f.get("properties", {}), ensure_ascii=False):
            pick = f
            break
    pick = pick or feats[0]
    center = geometry_center(pick.get("geometry"))
    if not center:
        return None
    geom = pick.get("geometry")
    return {"lon": center[0], "lat": center[1],
            "address": _address_from_props(pick.get("properties", {})),
            "geometry": geom}


def _lookup_httpx(client, cad: str, debug: bool = False) -> dict | None:
    r = client.get(NSPD_URL, params={"thematicSearchId": 1, "query": cad},
                   headers=NSPD_HEADERS)
    r.raise_for_status()
    data = r.json()
    if debug:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        (DEBUG_DIR / f"{cad.replace(':', '_')}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return parse_nspd(data, cad)


def _nominatim_lookup(client, address: str) -> tuple[float, float] | None:
    q = address if "казань" in address.lower() else f"{address}, Казань"
    r = client.get(NOMINATIM_URL,
                   params={"q": q, "format": "jsonv2", "limit": 1, "countrycodes": "ru"},
                   headers=NOMINATIM_HEADERS)
    r.raise_for_status()
    res = r.json()
    return (float(res[0]["lat"]), float(res[0]["lon"])) if res else None


def _get_with_retry(fn, attempts: int = 3):
    last = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:
            last = exc
            text = str(exc).upper()
            transient = ("TIMED OUT" in text or "TIMEOUT" in text or "RESET" in text
                         or exc.__class__.__name__ in
                         ("ReadTimeout", "ConnectTimeout", "RemoteProtocolError", "ReadError"))
            if "CERTIFICATE" in text or not transient or i == attempts - 1:
                raise
            time.sleep(3 * (i + 1))
    raise last


# =================== 4. пересборка object_geo ==============================
def rebuild_object_geo(con: sqlite3.Connection) -> None:
    """object_geo = центр участков из НСПД; ручные координаты и адрес не трогаем."""
    rows = con.execute("""
        SELECT object_id, AVG(lat) AS lat, AVG(lon) AS lon,
               (SELECT address_egrn FROM object_plots p2
                 WHERE p2.object_id = p.object_id AND p2.address_egrn IS NOT NULL LIMIT 1) AS addr
        FROM object_plots p WHERE status='ok' GROUP BY object_id""").fetchall()
    for r in rows:
        cur = con.execute(
            "SELECT source, address_source FROM object_geo WHERE object_id=?",
            (r["object_id"],)).fetchone()
        if cur and cur["source"] == "manual":
            continue
        addr_manual = bool(cur and cur["address_source"] == "manual")
        con.execute("""
            INSERT INTO object_geo
              (object_id, lat, lon, address, address_source, source, quality, updated_at)
            VALUES (?, ?, ?, ?, ?, 'nspd_plot', 'plot', ?)
            ON CONFLICT(object_id) DO UPDATE SET
              lat = excluded.lat,
              lon = excluded.lon,
              address = CASE WHEN object_geo.address_source = 'manual'
                             THEN object_geo.address
                             ELSE COALESCE(excluded.address, object_geo.address) END,
              address_source = CASE
                WHEN object_geo.address_source = 'manual' THEN 'manual'
                WHEN excluded.address IS NOT NULL THEN 'nspd'
                ELSE object_geo.address_source END,
              source = 'nspd_plot',
              quality = 'plot',
              updated_at = excluded.updated_at
        """, (r["object_id"], r["lat"], r["lon"], r["addr"],
              None if addr_manual else ("nspd" if r["addr"] else None),
              now()))
    con.commit()


# =================== 5. resolve ===========================================
def cmd_resolve(force: bool, retry: bool, limit: int | None,
                object_id: str | None, delay: float, debug: bool,
                insecure: bool, use_nominatim: bool) -> None:
    con = connect()
    if force:
        states = ["new", "error", "not_found", "ok"]
    else:
        states = ["new", "error"] + (["not_found"] if retry else [])

    sql = (f"SELECT object_id, cadastral FROM object_plots "
           f"WHERE status IN ({','.join('?' * len(states))})")
    params: list = list(states)
    if object_id:
        sql += " AND object_id = ?"
        params.append(object_id)
    sql += " ORDER BY object_id, cadastral"

    todo = con.execute(sql, params).fetchall()
    if limit:
        todo = todo[:limit]

    if not todo:
        print("Нет участков для запроса (нужно python geo.py scan; "
              "--retry чтобы повторить not_found, --force чтобы и ok).")
        return

    engine = "pynspd" if HAS_PYNSPD else "httpx (verify=False)"
    print(f"К запросу: {len(todo)} участков. Движок: {engine}. "
          f"Пауза {delay} сек. Debug={'on' if debug else 'off'}.")

    if HAS_PYNSPD:
        _resolve_with_pynspd(con, todo, delay, debug)
    else:
        _resolve_with_httpx(con, todo, delay, debug, insecure)

    rebuild_object_geo(con)

    if use_nominatim:
        _nominatim_fallback(con, insecure)

    ok = con.execute("SELECT COUNT(*) FROM object_plots WHERE status='ok'").fetchone()[0]
    total = con.execute("SELECT COUNT(*) FROM object_plots").fetchone()[0]
    with_geo = con.execute(
        "SELECT COUNT(*) FROM object_plots WHERE geometry_json IS NOT NULL").fetchone()[0]
    print(f"\nИтого: ok {ok} / {total} участков, из них с полигоном: {with_geo}.")


def _resolve_with_pynspd(con, todo, delay, debug) -> None:
    with Nspd(client_timeout=60, client_retries=3) as nspd:
        for n, row in enumerate(todo, 1):
            oid, cad = row["object_id"], row["cadastral"]
            try:
                res = _lookup_pynspd(nspd, cad, debug)
                if res:
                    con.execute("""
                        UPDATE object_plots
                           SET lat=?, lon=?, address_egrn=?, geometry_json=?,
                               status='ok', error=NULL, checked_at=?
                         WHERE object_id=? AND cadastral=?
                    """, (res["lat"], res["lon"], res["address"],
                          json.dumps(res["geometry"], ensure_ascii=False, default=str)
                          if res.get("geometry") else None,
                          now(), oid, cad))
                    short = (res["address"] or "—")[:60]
                    print(f"[{n}/{len(todo)}] {cad} (объект {oid}): "
                          f"{res['lat']:.5f}, {res['lon']:.5f}  {short}")
                else:
                    con.execute("""
                        UPDATE object_plots SET status='not_found', checked_at=?
                         WHERE object_id=? AND cadastral=?
                    """, (now(), oid, cad))
                    print(f"[{n}/{len(todo)}] {cad} (объект {oid}): НЕ НАЙДЕН в НСПД")
            except Exception as exc:
                con.execute("""
                    UPDATE object_plots SET status='error', error=?, checked_at=?
                     WHERE object_id=? AND cadastral=?
                """, (f"{type(exc).__name__}: {str(exc)[:250]}", now(), oid, cad))
                print(f"[{n}/{len(todo)}] {cad}: ОШИБКА: {type(exc).__name__}: {exc}")
            con.commit()
            time.sleep(delay)


def _resolve_with_httpx(con, todo, delay, debug, insecure) -> None:
    with httpx.Client(timeout=httpx.Timeout(60.0, connect=30.0),
                      verify=not insecure, follow_redirects=True) as client:
        for n, row in enumerate(todo, 1):
            oid, cad = row["object_id"], row["cadastral"]
            try:
                res = _get_with_retry(lambda: _lookup_httpx(client, cad, debug))
                if res:
                    con.execute("""
                        UPDATE object_plots
                           SET lat=?, lon=?, address_egrn=?, geometry_json=?,
                               status='ok', error=NULL, checked_at=?
                         WHERE object_id=? AND cadastral=?
                    """, (res["lat"], res["lon"], res["address"],
                          json.dumps(res["geometry"], ensure_ascii=False, default=str)
                          if res.get("geometry") else None,
                          now(), oid, cad))
                    print(f"[{n}/{len(todo)}] {cad} (объект {oid}): OK  "
                          f"{res['lat']:.5f}, {res['lon']:.5f}  {res['address'] or ''}")
                else:
                    con.execute("""
                        UPDATE object_plots SET status='not_found', checked_at=?
                         WHERE object_id=? AND cadastral=?
                    """, (now(), oid, cad))
                    print(f"[{n}/{len(todo)}] {cad} (объект {oid}): НЕ НАЙДЕН в НСПД")
            except httpx.ConnectError as exc:
                hint = (" (ошибка сертификата - попробуйте --insecure)"
                        if "CERTIFICATE" in str(exc).upper() else "")
                con.execute("""
                    UPDATE object_plots SET status='error', error=?, checked_at=?
                     WHERE object_id=? AND cadastral=?
                """, (str(exc)[:300], now(), oid, cad))
                print(f"[{n}/{len(todo)}] {cad}: ОШИБКА соединения{hint}: {exc}")
            except Exception as exc:
                con.execute("""
                    UPDATE object_plots SET status='error', error=?, checked_at=?
                     WHERE object_id=? AND cadastral=?
                """, (str(exc)[:300], now(), oid, cad))
                print(f"[{n}/{len(todo)}] {cad}: ОШИБКА: {exc}")
            con.commit()
            time.sleep(delay)


def _nominatim_fallback(con, insecure: bool) -> None:
    rows = con.execute("""
        SELECT o.id, o.address FROM objects o
        LEFT JOIN object_geo g ON g.object_id = o.id
        WHERE g.object_id IS NULL AND o.address IS NOT NULL""").fetchall()
    if not rows:
        return
    with httpx.Client(timeout=30, verify=not insecure, follow_redirects=True) as client:
        for r in rows:
            try:
                pos = _get_with_retry(lambda: _nominatim_lookup(client, r["address"]))
            except Exception as exc:
                print(f"Nominatim, объект {r['id']}: ошибка {exc}")
                continue
            if pos:
                con.execute("""
                    INSERT INTO object_geo
                      (object_id, lat, lon, address, address_source, source, quality, updated_at)
                    VALUES (?,?,?,?, 'nominatim', 'nominatim', 'street', ?)
                """, (r["id"], pos[0], pos[1], r["address"], now()))
                print(f"Nominatim, объект {r['id']}: {pos[0]:.5f}, {pos[1]:.5f}  "
                      f"({r['address'][:60]})")
            else:
                print(f"Nominatim, объект {r['id']}: адрес не найден ({r['address'][:60]})")
            con.commit()
            time.sleep(1.1)


# =================== 6. show / plot list ==================================
def cmd_show() -> None:
    con = connect()
    rows = con.execute("""
        SELECT p.object_id, p.cadastral, p.status, p.lat, p.lon,
               p.address_egrn, (p.geometry_json IS NOT NULL) AS has_geom,
               o.name
          FROM object_plots p
          LEFT JOIN objects o ON o.id = p.object_id
         ORDER BY p.object_id, p.cadastral""").fetchall()
    if not rows:
        print("В object_plots пусто. Сначала python geo.py scan")
        return
    for r in rows:
        pos = f"{r['lat']:.5f}, {r['lon']:.5f}" if r["lat"] is not None else "—"
        geom = "poly" if r["has_geom"] else "—"
        print(f"{r['object_id']:<8} {r['cadastral']:<22} [{r['status']:<10}] "
              f"{pos:<22} {geom:<5} {r['address_egrn'] or ''}")
        if r["name"]:
            print(f"         {r['name']}")


def cmd_plot_list(oid: str) -> None:
    con = connect()
    rows = con.execute("""
        SELECT cadastral, status, lat, lon, address_egrn, error,
               (geometry_json IS NOT NULL) AS has_geom
          FROM object_plots WHERE object_id=? ORDER BY cadastral""", (oid,)).fetchall()
    if not rows:
        print(f"У объекта {oid} участков нет")
        return
    print(f"Объект {oid}:")
    for r in rows:
        pos = f"{r['lat']:.5f}, {r['lon']:.5f}" if r["lat"] is not None else "—"
        print(f"  {r['cadastral']:<22} [{r['status']:<10}] {pos:<22} "
              f"{'poly' if r['has_geom'] else '—':<5} {r['address_egrn'] or ''}")
        if r["error"]:
            print(f"    ошибка: {r['error']}")


# =================== 7. ручные правки =====================================
def _validate_cadastral(s: str) -> str:
    s = re.sub(r"\s+", "", s.strip())
    if not CAD_STRICT.fullmatch(s):
        sys.exit(f"Не похоже на кадастровый номер: {s!r} (ожидается NN:NN:NNNNNN:N)")
    return s


def cmd_plot_add(oid: str, cad: str) -> None:
    con = connect()
    cad = _validate_cadastral(cad)
    if not con.execute("SELECT 1 FROM objects WHERE id=?", (oid,)).fetchone():
        sys.exit(f"Объекта {oid} нет в базе - сначала python crawler.py ingest")
    other = con.execute(
        "SELECT object_id FROM object_plots WHERE cadastral=? AND object_id<>?",
        (cad, oid)).fetchone()
    if other:
        print(f"  (!) этот участок уже привязан к объекту {other['object_id']}")
    cur = con.execute(
        "INSERT OR IGNORE INTO object_plots (object_id, cadastral) VALUES (?,?)", (oid, cad))
    con.commit()
    if cur.rowcount:
        print(f"Объект {oid}: добавлен участок {cad} (статус new - не забудьте python geo.py resolve)")
    else:
        print(f"Объект {oid}: участок {cad} уже есть в базе")


def cmd_plot_remove(oid: str, cad: str) -> None:
    con = connect()
    cad = _validate_cadastral(cad)
    row = con.execute(
        "SELECT status FROM object_plots WHERE object_id=? AND cadastral=?",
        (oid, cad)).fetchone()
    if not row:
        sys.exit(f"У объекта {oid} нет участка {cad}")
    con.execute("DELETE FROM object_plots WHERE object_id=? AND cadastral=?", (oid, cad))
    con.commit()
    remaining = con.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(status='ok'), 0) AS n_ok "
        "FROM object_plots WHERE object_id=?", (oid,)).fetchone()
    msg = f"Объект {oid}: участок {cad} удален"
    if remaining["n_ok"] == 0:
        msg += "  (у объекта не осталось подтвержденных участков - координаты из НСПД больше не пересчитаются)"
    print(msg)
    rebuild_object_geo(con)
    if remaining["n_ok"] > 0:
        print("object_geo пересчитан по оставшимся участкам")


def cmd_address(oid: str, address: str | None, clear: bool = False) -> None:
    con = connect()
    if not con.execute("SELECT 1 FROM objects WHERE id=?", (oid,)).fetchone():
        sys.exit(f"Объекта {oid} нет в базе")
    if clear:
        cur = con.execute(
            "UPDATE object_geo SET address=NULL, address_source=NULL, updated_at=? "
            "WHERE object_id=? AND address_source='manual'",
            (now(), oid))
        con.commit()
        print(f"Объект {oid}: ручной адрес сброшен" if cur.rowcount
              else f"Объект {oid}: ручного адреса не было")
        return
    if not address:
        sys.exit('Укажите адрес: python geo.py address 21645 "Казань, ул. ..." '
                 'или --clear для сброса')
    con.execute("""INSERT INTO object_geo (object_id, address, address_source, updated_at)
                   VALUES (?, ?, 'manual', ?)
                   ON CONFLICT(object_id) DO UPDATE SET
                     address=excluded.address,
                     address_source='manual',
                     updated_at=excluded.updated_at""", (oid, address.strip(), now()))
    con.commit()
    print(f"Объект {oid}: адрес обновлен (manual): {address.strip()}")


def cmd_set(oid: str, lat: float, lon: float, address: str | None) -> None:
    con = connect()
    if not con.execute("SELECT 1 FROM objects WHERE id=?", (oid,)).fetchone():
        sys.exit(f"Объекта {oid} нет в базе.")
    if address:
        con.execute("""INSERT INTO object_geo
                         (object_id, lat, lon, address, address_source, source, quality, updated_at)
                       VALUES (?,?,?,?, 'manual', 'manual', 'manual', ?)
                       ON CONFLICT(object_id) DO UPDATE SET
                         lat=excluded.lat, lon=excluded.lon,
                         address=excluded.address, address_source='manual',
                         source='manual', quality='manual', updated_at=excluded.updated_at""",
                    (oid, lat, lon, address, now()))
    else:
        con.execute("""INSERT INTO object_geo
                         (object_id, lat, lon, source, quality, updated_at)
                       VALUES (?,?,?, 'manual', 'manual', ?)
                       ON CONFLICT(object_id) DO UPDATE SET
                         lat=excluded.lat, lon=excluded.lon,
                         source='manual', quality='manual', updated_at=excluded.updated_at""",
                    (oid, lat, lon, now()))
    con.commit()
    print(f"Объект {oid}: координаты {lat}, {lon} записаны (источник: вручную).")


# =================== 8. main ==============================================
def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sc = sub.add_parser("scan", help="найти кадастровые номера в PDF")
    sc.add_argument("folder", nargs="?", default=str(PDF_DIR))
    sc.add_argument("--all", action="store_true",
                    help="перечитать и те объекты, у которых участок уже известен")

    rs = sub.add_parser("resolve", help="координаты, адрес и полигон участков из НСПД")
    rs.add_argument("--force", action="store_true",
                    help="переобработать и уже ok (обновить адрес/полигон)")
    rs.add_argument("--retry", action="store_true",
                    help="повторить и not_found")
    rs.add_argument("--limit", type=int, default=None)
    rs.add_argument("--object", dest="object_id", default=None,
                    help="только один объект по id")
    rs.add_argument("--delay", type=float, default=DELAY,
                    help="пауза между запросами, сек (по умолчанию 1.5)")
    rs.add_argument("--insecure", action="store_true",
                    help="httpx без проверки сертификата (pynspd игнорирует)")
    rs.add_argument("--nominatim", action="store_true",
                    help="для ЖК без НСПД - поиск по адресу из декларации")
    rs.add_argument("--debug", action="store_true",
                    help="сохранять сырые ответы в data/nspd_debug")

    dbg = sub.add_parser("debug", help="что видно вокруг п. 12.3.1 в PDF")
    dbg.add_argument("pdf")

    sub.add_parser("show", help="все участки в базе")

    pl = sub.add_parser("plot", help="управление участками объекта")
    pl_sub = pl.add_subparsers(dest="plot_cmd", required=True)
    pl_add = pl_sub.add_parser("add", help="добавить кадастровый номер")
    pl_add.add_argument("object_id")
    pl_add.add_argument("cadastral")
    pl_rm = pl_sub.add_parser("remove", help="удалить кадастровый номер")
    pl_rm.add_argument("object_id")
    pl_rm.add_argument("cadastral")
    pl_ls = pl_sub.add_parser("list", help="показать участки объекта")
    pl_ls.add_argument("object_id")

    ad = sub.add_parser("address", help="адрес объекта вручную")
    ad.add_argument("object_id")
    ad.add_argument("address", nargs="?", default=None)
    ad.add_argument("--clear", action="store_true",
                    help="сбросить ручной адрес, чтобы НСПД мог его заполнить")

    st = sub.add_parser("set", help="задать координаты вручную")
    st.add_argument("object_id")
    st.add_argument("lat", type=float)
    st.add_argument("lon", type=float)
    st.add_argument("--address", default=None)

    a = ap.parse_args()
    if a.cmd == "scan":
        cmd_scan(Path(a.folder), a.all)
    elif a.cmd == "resolve":
        cmd_resolve(a.force, a.retry, a.limit, a.object_id,
                    a.delay, a.debug, a.insecure, a.nominatim)
    elif a.cmd == "debug":
        cmd_debug(Path(a.pdf))
    elif a.cmd == "show":
        cmd_show()
    elif a.cmd == "plot":
        if a.plot_cmd == "add":
            cmd_plot_add(a.object_id, a.cadastral)
        elif a.plot_cmd == "remove":
            cmd_plot_remove(a.object_id, a.cadastral)
        elif a.plot_cmd == "list":
            cmd_plot_list(a.object_id)
    elif a.cmd == "address":
        cmd_address(a.object_id, a.address, a.clear)
    elif a.cmd == "set":
        cmd_set(a.object_id, a.lat, a.lon, a.address)


if __name__ == "__main__":
    main()
