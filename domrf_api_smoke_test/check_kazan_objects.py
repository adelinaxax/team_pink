#!/usr/bin/env python3
"""Check catalog names, locations, statuses, and completion dates."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INPUT_FILE = PROJECT_ROOT / "data" / "kazan_objects.json"
OUTPUT_FILE = PROJECT_ROOT / "domrf_api_smoke_test" / "kazan_objects_api_check.csv"
BASE_URL = "https://xn--80az8a.xn--d1aqf.xn--p1ai"
OBJECT_ENDPOINT = "/сервисы/api/kn/object"
DEFAULT_DELAY_SECONDS = 1.0
MIN_DELAY_SECONDS = 0.5
TIMEOUT_SECONDS = 20
FIELDS = (
    "object_id",
    "http_status",
    "found_in_api",
    "has_name",
    "name",
    "has_site_status",
    "site_status",
    "has_ready_date",
    "ready_date",
    "completion_year",
    "is_completed",
    "completed_without_name",
    "has_address",
    "address",
    "has_coordinates",
    "latitude",
    "longitude",
    "has_name_and_location",
    "error",
)


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, request, response, code, message, headers, new_url
    ):
        return None


def load_object_ids(path: Path) -> list[str]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read object list {path}: {error}") from None
    if not isinstance(records, list):
        raise ValueError(f"{path} must contain a JSON array")

    object_ids: list[str] = []
    seen: set[str] = set()
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict) or record.get("object_id") is None:
            raise ValueError(f"Record {index} in {path} has no object_id")
        object_id = str(record["object_id"]).strip()
        if not object_id.isdigit():
            raise ValueError(f"Invalid object_id in record {index}: {object_id!r}")
        if object_id not in seen:
            seen.add(object_id)
            object_ids.append(object_id)
    if not object_ids:
        raise ValueError(f"No object IDs found in {path}")
    return object_ids


def fetch_object(object_id: str) -> tuple[int, dict[str, Any] | None, str | None]:
    path = urllib.parse.quote(OBJECT_ENDPOINT, safe="/")
    url = f"{BASE_URL}{path}?{urllib.parse.urlencode({'objId': object_id})}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "team_pink-domrf-diagnostic/1.0",
            "Accept": "application/json",
        },
    )
    opener = urllib.request.build_opener(NoRedirectHandler())

    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            status = response.status
            headers = response.headers
            body = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        headers = error.headers
        body = error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, None, f"{type(error).__name__}: {error}"

    if status != 200:
        decoded = " ".join(body.decode("utf-8", errors="replace").split())
        response_preview = json.dumps(decoded[:300], ensure_ascii=True)
        details = [
            f"HTTP {status}",
            f"content-type={headers.get('Content-Type', 'unknown')}",
        ]
        for header in ("Server", "X-Request-ID", "Date"):
            value = headers.get(header)
            if value:
                details.append(f"{header.lower()}={value}")
        if decoded:
            details.append(f"body={response_preview}")
        return status, None, "; ".join(details)

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        decoded = " ".join(body.decode("utf-8", errors="replace").split())
        preview = json.dumps(decoded[:300], ensure_ascii=True)
        return (
            status,
            None,
            f"Invalid JSON response: {error}; "
            f"content-type={headers.get('Content-Type', 'unknown')}; "
            f"body={preview}",
        )
    if not isinstance(payload, dict):
        return status, None, "Unexpected response format"

    data = payload.get("data")
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return status, None, "Response does not contain data.list"
    matching = next(
        (
            row
            for row in rows
            if isinstance(row, dict) and str(row.get("objId")) == object_id
        ),
        None,
    )
    if matching is None:
        return status, None, "Object ID not present in response"
    return status, matching, None


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _coordinate(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _completion_year(value: str) -> int | None:
    try:
        return date.fromisoformat(value[:10]).year
    except ValueError:
        return None


def result_row(
    object_id: str,
    status: int,
    record: dict[str, Any] | None,
    error: str | None,
) -> dict[str, Any]:
    name = (
        _text(record.get("objCommercNm"))
        or _text(record.get("complexShortName"))
        if record
        else ""
    )
    site_status = _text(record.get("siteStatus")) if record else ""
    ready_date = _text(record.get("objReady100PercDt")) if record else ""
    is_completed = site_status.casefold() == "сданные" if record else ""
    completion_year = _completion_year(ready_date) if ready_date else None
    address = (
        _text(record.get("objAddr")) or _text(record.get("shortAddr"))
        if record
        else ""
    )
    latitude = _coordinate(record.get("latitude")) if record else None
    longitude = _coordinate(record.get("longitude")) if record else None
    has_coordinates = latitude is not None and longitude is not None
    has_location = bool(address) or has_coordinates
    return {
        "object_id": object_id,
        "http_status": status or "",
        "found_in_api": record is not None,
        "has_name": bool(name) if record is not None else "",
        "name": name,
        "has_site_status": bool(site_status) if record is not None else "",
        "site_status": site_status,
        "has_ready_date": bool(ready_date) if record is not None else "",
        "ready_date": ready_date,
        "completion_year": completion_year if completion_year is not None else "",
        "is_completed": is_completed,
        "completed_without_name": (
            is_completed and not name if record is not None else ""
        ),
        "has_address": bool(address) if record is not None else "",
        "address": address,
        "has_coordinates": has_coordinates if record is not None else "",
        "latitude": latitude if latitude is not None else "",
        "longitude": longitude if longitude is not None else "",
        "has_name_and_location": (
            bool(name) and has_location if record is not None else ""
        ),
        "error": error or "",
    }


def _format_row(row: dict[str, Any]) -> str:
    if not row["found_in_api"]:
        status = row["http_status"] or "network error"
        detail = row["error"].split("; body=", maxsplit=1)[0]
        return f"{row['object_id']} | НЕ ПРОВЕРЕН | {status} | {detail}"

    if row["has_coordinates"]:
        location = f"{row['latitude']:.6f},{row['longitude']:.6f}"
    elif row["has_address"]:
        location = row["address"]
    else:
        location = "НЕТ АДРЕСА/КООРДИНАТ"
    name = row["name"] or "НЕТ НАЗВАНИЯ"
    site_status = row["site_status"] or "НЕТ СТАТУСА"
    ready_date = row["ready_date"] or "НЕТ ДАТЫ ВВОДА"
    flags = (
        f"name={'да' if row['has_name'] else 'нет'}, "
        f"status={'да' if row['has_site_status'] else 'нет'}, "
        f"ready_date={'да' if row['has_ready_date'] else 'нет'}, "
        f"address={'да' if row['has_address'] else 'нет'}, "
        f"coords={'да' if row['has_coordinates'] else 'нет'}"
    )
    suffix = f" | {row['error']}" if row["error"] else ""
    return (
        f"{row['object_id']} | {name} | {site_status} | {ready_date} | "
        f"{location} | {flags}{suffix}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check every object ID in data/kazan_objects.json against Dom.RF."
    )
    parser.add_argument("--input", type=Path, default=INPUT_FILE)
    parser.add_argument("--output", type=Path, default=OUTPUT_FILE)
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help="seconds between requests; minimum 0.5 (default: 1)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="check only the first N unique IDs (for a small trial run)",
    )
    parser.add_argument(
        "--start-id",
        help="start from this ID in the input list",
    )
    args = parser.parse_args(argv)
    if args.delay < MIN_DELAY_SECONDS:
        parser.error("--delay must be at least 0.5 seconds")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")

    try:
        object_ids = load_object_ids(args.input)
        if args.start_id is not None:
            try:
                start_index = object_ids.index(str(args.start_id))
            except ValueError:
                raise ValueError(
                    f"Start ID {args.start_id} is not in {args.input}"
                ) from None
            object_ids = object_ids[start_index:]
        if args.limit is not None:
            object_ids = object_ids[: args.limit]
        args.output.parent.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as error:
        print(f"Setup failed: {error}", file=sys.stderr)
        return 2

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    print(f"Checking {len(object_ids)} object IDs from {args.input}")
    print("ID | Название | Статус | Дата ввода | Адрес или координаты | Наличие полей")
    counts = {
        "found": 0,
        "unverified": 0,
        "name": 0,
        "site_status": 0,
        "ready_date": 0,
        "address": 0,
        "coordinates": 0,
        "name_and_location": 0,
    }
    stop = False
    processed = 0
    checked_rows: list[dict[str, Any]] = []

    try:
        with args.output.open("w", encoding="utf-8-sig", newline="") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=FIELDS)
            writer.writeheader()
            for index, object_id in enumerate(object_ids):
                status, record, error = fetch_object(object_id)
                row = result_row(object_id, status, record, error)
                processed += 1
                checked_rows.append(row)
                writer.writerow(row)
                output_file.flush()

                print(_format_row(row))
                if row["found_in_api"]:
                    counts["found"] += 1
                    counts["name"] += bool(row["has_name"])
                    counts["site_status"] += bool(row["has_site_status"])
                    counts["ready_date"] += bool(row["has_ready_date"])
                    counts["address"] += bool(row["has_address"])
                    counts["coordinates"] += bool(row["has_coordinates"])
                    counts["name_and_location"] += bool(
                        row["has_name_and_location"]
                    )
                else:
                    counts["unverified"] += 1

                if status in (403, 429):
                    print(
                        f"Stopped on HTTP {status}; progress is saved in {args.output}. "
                        "The script does not retry or bypass access controls."
                    )
                    stop = True
                    break
                if status == 0:
                    print(
                        f"Stopped after a network error; progress is saved in {args.output}."
                    )
                    stop = True
                    break
                if status >= 500:
                    print(
                        f"Stopped on HTTP {status}; progress is saved in {args.output}."
                    )
                    stop = True
                    break
                if index + 1 < len(object_ids):
                    time.sleep(args.delay)
    except OSError as error:
        print(f"Could not write report {args.output}: {error}", file=sys.stderr)
        return 2

    print("\nSummary:")
    print(f"  IDs checked: {processed}")
    print(f"  Found and checked: {counts['found']}")
    print(f"  Not verified (request failed): {counts['unverified']}")
    if counts["found"]:
        print(f"  With name: {counts['name']}/{counts['found']}")
        print(
            f"  With construction status: "
            f"{counts['site_status']}/{counts['found']}"
        )
        print(
            f"  With completion date: "
            f"{counts['ready_date']}/{counts['found']}"
        )
        print(f"  With address: {counts['address']}/{counts['found']}")
        print(f"  With coordinates: {counts['coordinates']}/{counts['found']}")
        print(
            "  With name and address/coordinates: "
            f"{counts['name_and_location']}/{counts['found']}"
        )
    completed_rows = [
        row
        for row in checked_rows
        if row["found_in_api"] and row["is_completed"]
    ]
    missing_name_rows = [
        row for row in completed_rows if row["completed_without_name"]
    ]
    print("\nAnalysis — completed objects only:")
    print(f"  Completed objects checked: {len(completed_rows)}")
    print(f"  Completed without a name: {len(missing_name_rows)}")
    if missing_name_rows:
        print(
            "  IDs without a name: "
            + ", ".join(
                f"{row['object_id']} ({row['completion_year'] or 'year unknown'})"
                for row in missing_name_rows
            )
        )
    if completed_rows:
        by_year: dict[int | None, list[dict[str, Any]]] = {}
        for row in completed_rows:
            year = row["completion_year"] or None
            by_year.setdefault(year, []).append(row)
        print("  Completion year | Completed | Without name")
        for year, rows in sorted(
            by_year.items(), key=lambda item: (item[0] is None, item[0] or 0)
        ):
            missing_count = sum(bool(row["completed_without_name"]) for row in rows)
            label = str(year) if year is not None else "unknown"
            print(f"  {label} | {len(rows)} | {missing_count}")
    print(f"  Full report: {args.output}")
    return 1 if stop else 0


if __name__ == "__main__":
    sys.exit(main())
