import argparse
import hashlib
import html as _html
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import pymupdf as fitz
import httpx

# ----------------------------- настройки ---------------------------------
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "novostroyki.db"
TARGET_PREFIXES = ("15.1", "15.2", "19.7")
MAX_PDF_MB = 150

log = logging.getLogger("crawler")

# ----------------------------- схема БД ----------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS objects (
    id          TEXT PRIMARY KEY,
    name        TEXT,
    address     TEXT,
    developer   TEXT,
    first_seen  TEXT,
    last_seen   TEXT
);

CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    object_id   TEXT NOT NULL REFERENCES objects(id),
    doc_date    TEXT,
    decl_number TEXT,
    url         TEXT NOT NULL,
    sha256      TEXT,
    size_bytes  INTEGER,
    pages       INTEGER,
    status      TEXT NOT NULL DEFAULT 'new',
    error       TEXT,
    fetched_at  TEXT,
    parsed_at   TEXT,
    UNIQUE (object_id, url)
);

CREATE TABLE IF NOT EXISTS declaration_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    code        TEXT NOT NULL,
    seq         INTEGER NOT NULL DEFAULT 1,
    label       TEXT,
    value_text  TEXT,
    value_num   REAL,
    raw_text    TEXT,
    UNIQUE (document_id, code, seq)
);
"""

def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con

def init_db() -> None:
    with connect() as con:
        con.executescript(SCHEMA)

def now() -> str:
    return datetime.now().isoformat(timespec="seconds")

def parse_date(value) -> str | None:
    if not value: return None
    s = str(value)[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try: return datetime.strptime(s, fmt).date().isoformat()
        except ValueError: pass
    return None

# ------------------------ Парсинг PDF ------------------------------------
CODE_WORD = re.compile(r"^[1-9]\d?(?:\.\d{1,2}){1,6}$")
VALUE_RE = re.compile(r"^(-?\d[\d ]*(?:[.,]\d+)?)\s*(?:кв\.?\s?м\.?|м2|м²|руб(?:\.|лей|ля)?|шт\.?|%)?$", re.I)

class W(NamedTuple):
    text: str; x0: float; x1: float; y: float

def clean(s: str) -> str:
    s = s.replace("\u00ad", "")
    return re.sub(r"\s+", " ", re.sub(r"[\u2010\u2011]\s*", "", s)).strip()

def to_num(s: str) -> float | None:
    m = VALUE_RE.match(s.replace("\u00a0", " ").strip())
    return float(m.group(1).replace(" ", "").replace(",", ".")) if m else None

def is_target(code: str) -> bool:
    parts = code.split(".")
    return any(parts[:len(p.split("."))] == p.split(".") for p in TARGET_PREFIXES)

GLUED_CODE = re.compile(r"^([1-9]\d?(?:\.\d{1,2}){1,6})(?=[^\d.\s])(.+)$")

def split_glued(words: list[W]) -> list[W]:
    out: list[W] = []
    for w in words:
        m = GLUED_CODE.match(w.text)
        if not m:
            out.append(w); continue
        code, rest = m.group(1), m.group(2)
        cut = w.x0 + (w.x1 - w.x0) * len(code) / len(w.text)
        out.append(W(code, w.x0, cut, w.y))
        out.append(W(rest, cut, w.x1, w.y))
    return out

def group_rows(words: list[W]) -> list[tuple[float, list[W]]]:
    rows: list[tuple[float, list[W]]] = []
    for w in sorted(words, key=lambda w: (w.y, w.x0)):
        if rows and abs(rows[-1][0] - w.y) <= 3.0:
            rows[-1][1].append(w)
        else:
            rows.append((w.y, [w]))
    return [(y, sorted(ws, key=lambda w: w.x0)) for y, ws in rows]

class Parser:
    def __init__(self, max_dx: float = 0.30):
        self.max_dx = max_dx
        self.items: list[dict] = []
        self.counters: dict[str, int] = {}
        self.pending: tuple[dict, float] | None = None

    def add_page(self, words: list[W], width: float) -> None:
        words = split_glued([w for w in words if clean(w.text)])
        if not words: return
        min_x = min(w.x0 for w in words)
        codes = sorted((w for w in words if CODE_WORD.match(w.text) and int(w.text.split(".")[0]) <= 25 and (w.x0 - min_x) / width <= self.max_dx), key=lambda w: (w.y, w.x0))
        code_ids = {id(c) for c in codes}
        rows = group_rows([w for w in words if id(w) not in code_ids])

        if self.pending:
            item, col_x = self.pending
            limit = codes[0].y - 3.0 if codes else float("inf")
            for y, ws in rows:
                if y >= limit: break
                txt = clean(" ".join(w.text for w in ws if w.x0 >= col_x))
                if to_num(txt) is not None:
                    item["value_text"], item["value_num"] = txt, to_num(txt)
                    break
            self.pending = None

        for i, c in enumerate(codes):
            if not is_target(c.text): continue
            col_x = c.x0 + 40.0
            y_prev = codes[i - 1].y if i else None
            y_next = codes[i + 1].y if i + 1 < len(codes) else None
            top = c.y - 6.0
            bottom = (y_next - 6.0) if y_next is not None else float("inf")
            band = [(y, [w for w in ws if w.x0 >= col_x]) for y, ws in rows if top <= y < bottom]
            band = [(y, ws) for y, ws in band if ws]
            value_text = value_num = value_y = None
            if len(band) <= 12:
                for y, ws in band:
                    txt = clean(" ".join(w.text for w in ws))
                    num = to_num(txt)
                    if num is not None:
                        value_text, value_num, value_y = txt, num, y
                        break
            lo = (y_prev + c.y) / 2 if y_prev is not None else c.y - 45
            hi = value_y if value_y is not None else c.y + 6.0
            label_rows = [clean(" ".join(w.text for w in ws if w.x0 >= col_x)) for y, ws in rows if lo <= y < hi]
            label = " ".join(t for t in label_rows if t and to_num(t) is None)[:300]
            self.counters[c.text] = self.counters.get(c.text, 0) + 1
            item = {"code": c.text, "seq": self.counters[c.text], "label": label,
                    "value_text": value_text, "value_num": value_num,
                    "raw_text": " | ".join(filter(None, label_rows + [value_text or ""]))[:2000]}
            self.items.append(item)
            if value_text is None and y_next is None and len(band) <= 12:
                self.pending = (item, col_x)

# «Дата первичного размещения: 28.09.2018» — вырезаем из текста ДО любого поиска.
# Ловит варианты: «Дата первичного размещения», «дата первичного размещения 28.09.2018»,
# «Первичное размещение: 28.09.2018», с табами/переносами внутри.
FIRST_PLACEMENT_RE = re.compile(
    r"(?:Дат[аы][\s\S]{0,40}?)?"
    r"первичн\w*[\s\S]{0,40}?размещени\w*"
    r"[\s\S]{0,30}?\d{1,2}\.\d{1,2}\.\d{4}",
    re.I,
)


def _strip_first_placement(text: str) -> str:
    """Убирает из текста упоминания «даты первичного размещения» вместе с датой."""
    return FIRST_PLACEMENT_RE.sub(" ", text)


def _find_decl_date(text: str) -> str | None:
    """Дата самой декларации. Первичное размещение уже вырезано из text."""

    # 1) № <номер> от/на/по состоянию на <дата>
    m = re.search(
        r"№\s*[^\s]+\s+(?:от|на|по\s+состоянию\s+на)\s+"
        r"(\d{1,2}\.\d{1,2}\.\d{4})",
        text, re.I)
    if m:
        return m.group(1)

    # 2) «Дата подачи декларации: 29.12.2018» (порядок слов может быть любой)
    m = re.search(
        r"Дат[аы][\s\S]{0,40}?(?:подачи|декларации)[\s\S]{0,40}?"
        r"(\d{1,2}\.\d{1,2}\.\d{4})",
        text, re.I)
    if m:
        return m.group(1)

    # 3) «Декларация … дата … 29.12.2018»
    m = re.search(
        r"деклараци[\s\S]{0,80}?(\d{1,2}\.\d{1,2}\.\d{4})",
        text, re.I)
    if m:
        return m.group(1)

    # 4) запасной: первая дата в пределах 200 символов после «№»
    m_num = re.search(r"№\s*[0-9][\w\-/]+", text)
    if m_num:
        around = text[m_num.start(): m_num.start() + 200]
        m_date = re.search(r"(\d{1,2}\.\d{1,2}\.\d{4})", around)
        if m_date:
            return m_date.group(1)

    return None


def extract_meta(path: Path) -> dict:
    """Ищет номер, дату декларации и АДРЕС в шапке или в п.9.2"""
    meta = {"number": None, "date": None, "address": None}
    with fitz.open(path) as doc:
        text = doc[0].get_text("text")
        text_clean = _strip_first_placement(clean(text))

        m = re.search(r"№\s*([^\s]+)", text_clean)
        if m:
            meta["number"] = m.group(1)

        raw_date = _find_decl_date(text_clean)
        if raw_date:
            meta["date"] = parse_date(raw_date)

        m = re.search(r"по адресу:\s*(.+?)(?:\s+Дата первичного размещения|$)",
                      text_clean, re.I)
        if m:
            meta["address"] = m.group(1)[:500]

        if not meta["address"]:
            for page in doc:
                page_text = page.get_text("text")
                m_addr = re.search(
                    r"9\.2\.17\s+Уточнение адреса:\s*(.+?)(?=\n|9\.2)",
                    page_text, re.I)
                if m_addr:
                    meta["address"] = clean(m_addr.group(1))
                    break
                m_street = re.search(
                    r"9\.2\.10\s+Наименование улицы:\s*(.+?)(?=\n|9\.2)",
                    page_text, re.I)
                if m_street:
                    meta["address"] = clean(m_street.group(1))
                    break
    return meta

def parse_declaration(path: Path) -> tuple[list[dict], int]:
    p = Parser()
    with fitz.open(path) as doc:
        n = doc.page_count
        for page in doc:
            words = [W(t, x0, x1, (y0 + y1) / 2) for x0, y0, x1, y1, t, *_ in page.get_text("words")]
            p.add_page(words, page.rect.width or 1.0)
    return p.items, n

# --------------------------- Загрузка локальных PDF ----------------------
def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()

def ingest_folder(target: Path) -> None:
    init_db()
    files = [target] if target.is_file() else sorted(target.rglob("*.pdf"))
    if not files:
        print(f"В папке {target} не найдено PDF-файлов.")
        return

    with connect() as con:
        for i, f in enumerate(files, 1):
            print(f"[{i}/{len(files)}] Обработка: {f.name}")
            try:
                # 1. Проверка на дубликаты (по хешу)
                sha = file_sha256(f)
                if con.execute("SELECT 1 FROM documents WHERE sha256=?", (sha,)).fetchone():
                    print("  [ПРОПУСК] Этот файл уже есть в базе.")
                    continue

                # 2. Парсинг
                items, pages = parse_declaration(f)
                if not items:
                    print("  [ОШИБКА] Не найдены пункты декларации. Это точно проектная декларация?")
                    continue
                
                meta = extract_meta(f)
                if not meta["date"]:
                    print("  [ПРЕДУПРЕЖДЕНИЕ] Не найдена дата в шапке PDF.")

                # 3. Определение ID объекта (из имени файла или из названия папки)
                obj_match = re.search(r"obj(\d+)", f.name)
                if obj_match:
                    object_id = obj_match.group(1)
                    object_name = f"Объект {object_id}"
                else:
                    # Если ID нет в имени файла, берем имя родительской папки (например, "ЖК Таулар")
                    object_id = f.parent.name
                    object_name = object_id

                # 4. Сохранение в БД
                con.execute("""
                    INSERT INTO objects (id, name, address, first_seen, last_seen) 
                    VALUES (?, ?, ?, ?, ?) 
                    ON CONFLICT(id) DO UPDATE SET 
                        address=COALESCE(excluded.address, objects.address), 
                        last_seen=excluded.last_seen
                """, (object_id, object_name, meta["address"], now(), now()))

                doc_id = con.execute("""
                    INSERT INTO documents (object_id, doc_date, decl_number, url, sha256, size_bytes, pages, status, fetched_at, parsed_at) 
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'parsed', ?, ?)
                """, (object_id, meta["date"], meta["number"], f"file:{f.name}", sha, f.stat().st_size, pages, now(), now())).lastrowid

                con.executemany("""
                    INSERT INTO declaration_items (document_id, code, seq, label, value_text, value_num, raw_text) 
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, [(doc_id, it["code"], it["seq"], it["label"], it["value_text"], it["value_num"], it["raw_text"]) for it in items])
                
                con.commit()
                print(f"  [УСПЕХ] Загружено: № {meta['number']} от {meta['date']}, пунктов: {len(items)}")
                
            except Exception as exc:
                print(f"  [ОШИБКА] {exc}")

def delete_records(con, object_id=None, doc_id=None, all_records=False):
    if all_records:
        n_obj = con.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
        n_doc = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        n_items = con.execute("SELECT COUNT(*) FROM declaration_items").fetchone()[0]
        print("Будет удалено ВСЁ:")
        print(f"  объектов:   {n_obj}")
        print(f"  документов: {n_doc}")
        print(f"  значений:   {n_items}")
        if input("Точно очистить базу? (напиши yes): ").strip().lower() != "yes":
            print("Отменено.")
            return
        con.execute("DELETE FROM declaration_items")
        con.execute("DELETE FROM documents")
        con.execute("DELETE FROM objects")
        con.commit()
        print("База очищена.")
        return

    if doc_id is not None:
        row = con.execute("""
            SELECT d.id, d.decl_number, d.doc_date, o.name
            FROM documents d JOIN objects o ON o.id = d.object_id
            WHERE d.id = ?
        """, (doc_id,)).fetchone()
        if not row:
            print(f"Документ с id={doc_id} не найден.")
            return
        n_items = con.execute(
            "SELECT COUNT(*) FROM declaration_items WHERE document_id=?", (doc_id,)
        ).fetchone()[0]
        print(f"Документ id={doc_id}: № {row['decl_number']} от {row['doc_date']} ({row['name']})")
        print(f"  значений: {n_items}")
        if input("Удалить? (напиши yes): ").strip().lower() != "yes":
            print("Отменено.")
            return
        con.execute("DELETE FROM declaration_items WHERE document_id=?", (doc_id,))
        con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        con.commit()
        print("Удалено.")
        return

    if object_id:
        row = con.execute("SELECT id, name FROM objects WHERE id = ?", (object_id,)).fetchone()
        if not row:
            print(f"Объект с id={object_id} не найден. Доступные объекты смотри командой: python crawler.py list")
            return
        n_doc = con.execute("SELECT COUNT(*) FROM documents WHERE object_id=?", (object_id,)).fetchone()[0]
        n_items = con.execute("""
            SELECT COUNT(*) FROM declaration_items
            WHERE document_id IN (SELECT id FROM documents WHERE object_id=?)
        """, (object_id,)).fetchone()[0]
        print(f"Объект {object_id}: {row['name']}")
        print(f"  документов: {n_doc}")
        print(f"  значений:   {n_items}")
        if input("Удалить со всеми декларациями? (напиши yes): ").strip().lower() != "yes":
            print("Отменено.")
            return
        con.execute("""
            DELETE FROM declaration_items
            WHERE document_id IN (SELECT id FROM documents WHERE object_id=?)
        """, (object_id,))
        con.execute("DELETE FROM documents WHERE object_id=?", (object_id,))
        con.execute("DELETE FROM objects WHERE id=?", (object_id,))
        con.commit()
        print(f"Объект {object_id} удалён.")
        return            

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Создать пустую базу данных")
    sub.add_parser("stats", help="Показать статистику базы")
    sub.add_parser("list", help="Список объектов (ЖК) в базе с их id")

    ig = sub.add_parser("ingest", help="Загрузить папку с PDF в базу")
    ig.add_argument("path", help="Путь к папке с PDF")

    dl = sub.add_parser("delete", help="Удалить данные из базы")
    grp = dl.add_mutually_exclusive_group(required=True)
    grp.add_argument("--object", help="ID объекта (ЖК) — удалить со всеми его декларациями")
    grp.add_argument("--doc", type=int, help="ID одного документа")
    grp.add_argument("--all", action="store_true", help="Полностью очистить базу")

    a = ap.parse_args()

    if a.cmd == "init":
        init_db()
        print(f"База данных создана: {DB_PATH}")

    elif a.cmd == "stats":
        with connect() as con:
            n_obj = con.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
            n_doc = con.execute("SELECT COUNT(*) FROM documents WHERE status='parsed'").fetchone()[0]
            n_items = con.execute("SELECT COUNT(*) FROM declaration_items").fetchone()[0]
            last_date = con.execute("SELECT MAX(doc_date) FROM documents").fetchone()[0]
            print("\n=== СТАТИСТИКА ===")
            print(f"Объектов (ЖК):        {n_obj}")
            print(f"Документов:           {n_doc}")
            print(f"Значений:             {n_items}")
            print(f"Самая свежая декларация: {last_date}\n")

    elif a.cmd == "list":
        with connect() as con:
            rows = con.execute("""
                SELECT o.id, o.name, o.address,
                       (SELECT COUNT(*) FROM documents d WHERE d.object_id=o.id) AS n_docs
                FROM objects o ORDER BY o.name
            """).fetchall()
            if not rows:
                print("В базе нет объектов.")
            else:
                print(f"{'id':>12}  {'название':<42} {'док.':>4}  адрес")
                print("-" * 100)
                for r in rows:
                    name = (r["name"] or "—")[:42]
                    addr = (r["address"] or "")[:40]
                    print(f"{r['id']:>12}  {name:<42} {r['n_docs']:>4}  {addr}")

    elif a.cmd == "ingest":
        ingest_folder(Path(a.path))

    elif a.cmd == "delete":
        with connect() as con:
            delete_records(con, object_id=a.object, doc_id=a.doc, all_records=a.all)
