import argparse
import json
import os
import re
import subprocess
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
SCRIPT_DIR = Path(__file__).resolve().parent
STATE_DIR = SCRIPT_DIR / ".state"
PAGES_DIR = SCRIPT_DIR / "object_pages"
KAZAN_OBJECTS = DATA_DIR / "kazan_objects.json"
DB_CACHE = DATA_DIR / "db_objects_cache.json"
MISSING_OBJECTS = DATA_DIR / "kazan_objects_missing_from_db.json"
DOWNLOAD_QUEUE = STATE_DIR / "download_queue.json"
BROWSER = Path(r"C:\Program Files\Yandex\YandexBrowser\Application\browser.exe")
SITE_BASE = "https://наш.дом.рф"
SITE_HOSTS = {"xn--80az8a.xn--d1aqf.xn--p1ai"}
MAX_PER_RUN = 6
DELAY_SECONDS = 3


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def load_records(path: Path, id_field: str) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path} должен содержать JSON-массив.")

    records: list[dict[str, Any]] = []
    seen = set()
    for row in data:
        if not isinstance(row, dict) or row.get(id_field) is None:
            raise ValueError(f"В {path} есть запись без поля {id_field}.")
        object_id = str(row[id_field])
        if object_id in seen:
            raise ValueError(f"В {path} повторяется ID {object_id}.")
        seen.add(object_id)
        records.append({**row, id_field: object_id})
    return records


class ObjectPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href") or ""
        path = unquote(urlsplit(href).path)
        match = re.search(r"/объект/(\d+)/?$", path)
        if match:
            self.ids.add(match.group(1))

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)


class FileLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href") or ""
        if "/api/ext/file/" in href:
            self.links.add(urljoin(SITE_BASE, href))


def read_html(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def export_database_cache(_: argparse.Namespace) -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL не задана. Укажите её в корневом .env.")

    try:
        with psycopg.connect(
            database_url,
            sslmode="require",
            connect_timeout=60,
            row_factory=dict_row,
        ) as connection:
            rows = connection.execute(
                """
                SELECT id, name, address, developer, first_seen, last_seen
                FROM objects
                ORDER BY id
                """
            ).fetchall()
    except psycopg.Error as error:
        raise RuntimeError(
            f"Не удалось получить объекты из PostgreSQL ({type(error).__name__})."
        ) from None

    if not rows:
        raise RuntimeError("Запрос вернул 0 объектов; кэш не обновлён.")
    write_json(DB_CACHE, rows)
    print(f"Кэш обновлён: {len(rows)} объектов — {DB_CACHE}")


def extract_ids(args: argparse.Namespace) -> None:
    html_path = args.html
    parser = ObjectPageParser()
    parser.feed(read_html(html_path))
    link_ids = parser.ids
    text = " ".join(parser.text_parts)
    text_ids = set(re.findall(r"\bID\s*[:№]?\s*(\d+)\b", text))
    object_ids = sorted(link_ids | text_ids, key=int)
    if not object_ids:
        raise ValueError(f"В HTML не найдены ID объектов: {html_path}")

    records = [
        {
            "object_id": object_id,
            "url": f"{SITE_BASE}/сервисы/каталог-новостроек/объект/{object_id}",
        }
        for object_id in object_ids
    ]
    write_json(KAZAN_OBJECTS, records)
    print(f"Найдено уникальных ID: {len(records)}; сохранено: {KAZAN_OBJECTS}")


def compare_objects(_: argparse.Namespace) -> None:
    kazan = load_records(KAZAN_OBJECTS, "object_id")
    database = load_records(DB_CACHE, "id")
    database_ids = {row["id"] for row in database}
    missing = [row for row in kazan if row["object_id"] not in database_ids]
    write_json(MISSING_OBJECTS, missing)
    print(
        f"В каталоге: {len(kazan)}; в кэше БД: {len(database)}; "
        f"отсутствуют в БД: {len(missing)}"
    )
    print(f"Результат: {MISSING_OBJECTS}")


def open_object_pages(args: argparse.Namespace) -> None:
    if args.offset < 0:
        raise ValueError("--offset должен быть неотрицательным.")
    if not BROWSER.is_file():
        raise FileNotFoundError(f"Яндекс.Браузер не найден: {BROWSER}")
    missing = load_records(MISSING_OBJECTS, "object_id")
    batch = missing[args.offset:args.offset + MAX_PER_RUN]
    if not batch:
        print(f"Больше нет страниц для открытия (всего объектов: {len(missing)}).")
        return
    print(f"Открываю страницы {args.offset + 1}–{args.offset + len(batch)} из {len(missing)}.")
    for index, item in enumerate(batch):
        subprocess.Popen([str(BROWSER), item["url"]])
        if index + 1 < len(batch):
            time.sleep(DELAY_SECONDS)
    print(f"Сохрани страницы в {PAGES_DIR} как <object_id>.html.")
    if args.offset + len(batch) < len(missing):
        print(f"Следующая партия: --offset {args.offset + len(batch)}")


def build_download_queue(_: argparse.Namespace) -> None:
    if not PAGES_DIR.is_dir():
        raise FileNotFoundError(
            f"Нет папки {PAGES_DIR}. Сначала открой страницы и сохрани их как HTML."
        )
    page_files = sorted(
        path for path in PAGES_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in {".htm", ".html"}
    )
    if not page_files:
        raise FileNotFoundError(f"В {PAGES_DIR} нет HTML-файлов.")

    existing = {}
    if DOWNLOAD_QUEUE.exists():
        for item in json.loads(DOWNLOAD_QUEUE.read_text(encoding="utf-8")):
            existing[(urlsplit(item["url"]).hostname, urlsplit(item["url"]).path)] = item

    unique: dict[tuple[str | None, str], dict[str, Any]] = {}
    for page in page_files:
        parser = FileLinkParser()
        parser.feed(read_html(page))
        page_id_match = re.search(r"\d+", page.stem)
        page_id = page_id_match.group(0) if page_id_match else ""
        for url in parser.links:
            parsed = urlsplit(url)
            normalized_host = (
                parsed.hostname.encode("idna").decode("ascii")
                if parsed.hostname
                else None
            )
            if normalized_host not in SITE_HOSTS or not parsed.path.startswith("/api/ext/file/"):
                continue
            filename = parse_qs(parsed.query).get("filename", [""])[0]
            if not filename:
                continue
            key = (parsed.hostname, parsed.path)
            previous = existing.get(key, {})
            file_object_id = re.search(r"\bobj(\d+)\b", filename, re.IGNORECASE)
            unique.setdefault(
                key,
                {
                    "object_id": file_object_id.group(1) if file_object_id else page_id,
                    "file_id": parsed.path.removeprefix("/api/ext/file/"),
                    "url": url,
                    "original_filename": filename,
                    "status": previous.get("status", "pending"),
                },
            )

    if not unique:
        raise ValueError("В сохранённых HTML не найдены ссылки на скачиваемые декларации.")
    queue = list(unique.values())
    write_json(DOWNLOAD_QUEUE, queue)
    print(f"HTML-страниц: {len(page_files)}; уникальных файлов: {len(queue)}")
    print(f"Очередь сохранена: {DOWNLOAD_QUEUE}")


def download_declarations(_: argparse.Namespace) -> None:
    if not BROWSER.is_file():
        raise FileNotFoundError(f"Яндекс.Браузер не найден: {BROWSER}")
    if not DOWNLOAD_QUEUE.exists():
        raise FileNotFoundError("Очередь не найдена. Сначала выполните команду queue.")
    queue = json.loads(DOWNLOAD_QUEUE.read_text(encoding="utf-8"))
    pending = [item for item in queue if item.get("status", "pending") == "pending"][:MAX_PER_RUN]
    print(f"Открою ссылок: {len(pending)}; пауза: {DELAY_SECONDS} сек.")
    print("Статус opened означает передачу ссылки браузеру, не подтверждение скачивания.")
    for index, item in enumerate(pending):
        subprocess.Popen([str(BROWSER), item["url"]])
        item["status"] = "opened"
        write_json(DOWNLOAD_QUEUE, queue)
        print(f"[{index + 1}/{len(pending)}] {item['original_filename']}")
        if index + 1 < len(pending):
            time.sleep(DELAY_SECONDS)
    if not pending:
        print("Нет ссылок со статусом pending.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Сравнить ID новостроек и открыть декларации в Яндекс.Браузере."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("refresh-db", help="Обновить локальный JSON-кэш таблицы objects.")
    extract = commands.add_parser(
        "extract-ids",
        help="Извлечь ID из сохранённой страницы каталога.",
    )
    extract.add_argument("--html", type=Path, required=True)
    commands.add_parser("compare", help="Сохранить ID из Казани, отсутствующие в кэше БД.")
    pages = commands.add_parser("open-pages", help="Открыть страницы отсутствующих объектов.")
    pages.add_argument("--offset", type=int, default=0)
    commands.add_parser("queue", help="Создать очередь деклараций из сохранённых HTML-страниц.")
    commands.add_parser("download", help="Открыть следующую партию деклараций в браузере.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    commands = {
        "refresh-db": export_database_cache,
        "extract-ids": extract_ids,
        "compare": compare_objects,
        "open-pages": open_object_pages,
        "queue": build_download_queue,
        "download": download_declarations,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
