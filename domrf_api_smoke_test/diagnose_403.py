#!/usr/bin/env python3
"""Diagnose ordinary Dom.RF API connectivity without following challenges."""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


HOST = "xn--80az8a.xn--d1aqf.xn--p1ai"
BASE_URL = f"https://{HOST}"
API_ROOT = "/сервисы/api/kn"
OBJECT_ID = "73960"
TIMEOUT_SECONDS = 20
BODY_LIMIT = 1500
SAFE_HEADERS = (
    "content-type",
    "date",
    "server",
    "via",
    "x-request-id",
    "x-cache",
    "cf-ray",
)


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, request, response, code, message, headers, new_url
    ):
        return None


def _safe_location(value: str | None) -> str:
    if not value:
        return "(not provided)"
    parsed = urllib.parse.urlsplit(value)
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, "", "")
    )


def _response_details(body: bytes) -> tuple[str, str]:
    decoded = body.decode("utf-8", errors="replace")
    try:
        payload: Any = json.loads(decoded)
    except json.JSONDecodeError:
        payload = None

    if isinstance(payload, dict):
        message = payload.get("message") or payload.get("detail")
        code = payload.get("errcode") or payload.get("code")
        if message is not None or code is not None:
            return (
                f"JSON message/code: {json.dumps({'message': message, 'code': code}, ensure_ascii=True)}",
                f"Body preview: {json.dumps(decoded[:BODY_LIMIT], ensure_ascii=True)}",
            )

    return (
        "No JSON error message found.",
        f"Body preview: {json.dumps(decoded[:BODY_LIMIT], ensure_ascii=True)}",
    )


def _probe(label: str, path: str, params: dict[str, str] | None = None) -> bool:
    url = BASE_URL + urllib.parse.quote(path, safe="/")
    if params:
        url += "?" + urllib.parse.urlencode(params)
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
            body = response.read(BODY_LIMIT)
            location = headers.get("Location")
    except urllib.error.HTTPError as error:
        status = error.code
        headers = error.headers
        body = error.read(BODY_LIMIT)
        location = headers.get("Location")
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        print(f"\n[{label}] NETWORK ERROR: {type(error).__name__}: {error}")
        return False

    print(f"\n[{label}] HTTP {status}")
    for name in SAFE_HEADERS:
        value = headers.get(name)
        if value:
            print(f"  {name}: {value}")
    if location:
        print(f"  redirect location (query removed): {_safe_location(location)}")
    for detail in _response_details(body):
        print(f"  {detail}")
    return 200 <= status < 300


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Probe Dom.RF endpoints with ordinary requests."
    )
    parser.add_argument(
        "--object-id",
        default=OBJECT_ID,
        help=f"object ID for object/compare probes (default: {OBJECT_ID})",
    )
    parser.add_argument(
        "--only",
        choices=("all", "map", "object", "compare"),
        default="all",
        help="probe only one endpoint (default: all)",
    )
    args = parser.parse_args(argv)

    print("Dom.RF plain-request diagnostic (does not follow redirects or use cookies)")
    print(f"Python: {platform.python_version()} | OS: {platform.platform()}")

    proxy_names = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    proxy_is_set = any(os.environ.get(name) for name in proxy_names)
    no_proxy_is_set = any(
        os.environ.get(name) for name in ("NO_PROXY", "no_proxy")
    )
    print(f"System proxy configured: {'yes' if proxy_is_set else 'no'} (values hidden)")
    print(f"NO_PROXY configured: {'yes' if no_proxy_is_set else 'no'} (values hidden)")

    try:
        addresses = sorted(
            {
                result[4][0]
                for result in socket.getaddrinfo(
                    HOST, 443, type=socket.SOCK_STREAM
                )
            }
        )
        print(f"DNS {HOST}: {', '.join(addresses)}")
    except OSError as error:
        print(f"DNS error: {type(error).__name__}: {error}")

    probes = {
        "map": lambda: _probe("map", f"{API_ROOT}/object/map"),
        "object": lambda: _probe(
            "object", f"{API_ROOT}/object", {"objId": args.object_id}
        ),
        "compare": lambda: _probe(
            "compare", f"{API_ROOT}/compare", {"objectId": args.object_id}
        ),
    }
    selected = (
        probes.items()
        if args.only == "all"
        else ((args.only, probes[args.only]),)
    )
    results = [probe() for _, probe in selected]
    passed = sum(results)
    print(f"\nSuccessful 2xx responses: {passed}/{len(results)}")
    if passed != len(results):
        print(
            "Share this output (it hides proxy values and redirect query strings). "
            "Do not paste .env contents, cookies, or authorization headers."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
