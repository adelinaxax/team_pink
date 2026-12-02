"""Аналитика цен и спроса:
- GET /api/objects/{object_id}/price-stats — по одному объекту
- GET /api/area/price-stats?lat=...&lng=...&radius=... — сводка по всем объектам в радиусе
"""
from __future__ import annotations

import asyncio
import math
import statistics
from collections import defaultdict
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session

router = APIRouter()
MONTHS_RU = ["янв", "фев", "мар", "апр", "май", "июн",
             "июл", "авг", "сен", "окт", "ноя", "дек"]

# Санитарные границы для отсечения опечаток застройщика (тыс. руб. вместо руб. и т.п.)
MIN_VALID_M2 = 10_000.0
MAX_VALID_M2 = 2_000_000.0
MIN_COMMERCIAL_M2 = 10_000.0
MAX_COMMERCIAL_M2 = 3_000_000.0
MIN_PARKING_UNIT = 100_000.0
MAX_PARKING_UNIT = 15_000_000.0
MIN_DELTA_AREA_FOR_NEW_M2 = 15.0
MIN_UNITS_FOR_ROOM_ESTIMATE = 3

STATUS_MAP = {"Сданные": "Сдан", "Строящиеся": "Строится"}


def _fmt_int(value: float) -> str:
    return f"{int(round(value)):,}".replace(",", " ")


def _month_label(value: date) -> str:
    return f"{MONTHS_RU[value.month - 1]} {str(value.year)[2:]}"


def _shift_month(value: date, delta_months: int) -> date:
    total = value.year * 12 + (value.month - 1) + delta_months
    return date(total // 12, total % 12 + 1, 1)


def _months_between(earlier: date, later: date) -> int:
    return (later.year - earlier.year) * 12 + (later.month - earlier.month)


def _is_plausible_m2(price_per_m2: float) -> bool:
    return math.isfinite(price_per_m2) and MIN_VALID_M2 <= price_per_m2 <= MAX_VALID_M2


def _x_label_indices(total: int, max_labels: int = 12) -> list[int]:
    if total <= 0:
        return []
    if total <= max_labels:
        return list(range(total))
    step = max(1, math.ceil(total / max_labels))
    indices = list(range(0, total, step))
    if indices[-1] != total - 1:
        if (total - 1) - indices[-1] < max(1, step // 2):
            indices[-1] = total - 1
        else:
            indices.append(total - 1)
    return indices


def _solve_ols(
    matrix: list[list[float]],
    values: list[float],
    ridge_diag: list[float] | None = None,
) -> list[float] | None:
    if not matrix:
        return None

    n, k = len(matrix), len(matrix[0])
    normal = [
        [sum(matrix[i][a] * matrix[i][b] for i in range(n)) for b in range(k)]
        for a in range(k)
    ]
    target = [sum(matrix[i][a] * values[i] for i in range(n)) for a in range(k)]
    for i in range(k):
        reg = ridge_diag[i] if ridge_diag is not None else 1e-6 * max(1.0, normal[i][i])
        normal[i][i] += reg

    augmented = [row[:] + [target[i]] for i, row in enumerate(normal)]
    for col in range(k):
        pivot = max(range(col, k), key=lambda row: abs(augmented[row][col]))
        if abs(augmented[pivot][col]) < 1e-10:
            return None
        augmented[col], augmented[pivot] = augmented[pivot], augmented[col]
        for row in range(k):
            if row == col:
                continue
            factor = augmented[row][col] / augmented[col][col]
            for cell in range(col, k + 1):
                augmented[row][cell] -= factor * augmented[col][cell]
    return [augmented[i][k] / augmented[i][i] for i in range(k)]


def _best_composition(
    count: int,
    area: float,
    inventory: dict[int, list[float]],
) -> dict[int, int] | None:
    if count <= 0 or area <= 0 or not inventory or count > 30:
        return None

    room_types = sorted(inventory)
    k = len(room_types)
    avg_list = [sum(inventory[r]) / len(inventory[r]) for r in room_types]
    min_list = [min(inventory[r]) for r in room_types]
    max_list = [max(inventory[r]) for r in room_types]
    cap_list = [len(inventory[r]) for r in room_types]
    total_inv = sum(cap_list) or 1
    shares = [c / total_inv for c in cap_list]

    suffix_min = [0.0] * k
    suffix_max = [0.0] * k
    suffix_cap = [0] * k
    suffix_min[k - 1] = min_list[k - 1]
    suffix_max[k - 1] = max_list[k - 1]
    suffix_cap[k - 1] = cap_list[k - 1]
    for i in range(k - 2, -1, -1):
        suffix_min[i] = min(min_list[i], suffix_min[i + 1])
        suffix_max[i] = max(max_list[i], suffix_max[i + 1])
        suffix_cap[i] = cap_list[i] + suffix_cap[i + 1]

    low_bound = area - 2.0
    high_bound = area + 2.0
    if (
        count > suffix_cap[0]
        or count * suffix_min[0] > high_bound
        or count * suffix_max[0] < low_bound
    ):
        return None

    best_score = float("inf")
    best_counts: list[int] | None = None
    current = [0] * k

    def search(index: int, remaining: int, cur_min: float, cur_max: float, cur_avg: float) -> None:
        nonlocal best_score, best_counts
        if index == k - 1:
            if remaining > cap_list[index]:
                return
            a_min = cur_min + remaining * min_list[index]
            a_max = cur_max + remaining * max_list[index]
            if a_min <= high_bound and a_max >= low_bound:
                est = cur_avg + remaining * avg_list[index]
                err = abs(est - area) / area
                if err <= 0.20:
                    current[index] = remaining
                    prop_penalty = sum(
                        (current[i] / count - shares[i]) ** 2 for i in range(k)
                    )
                    score = err + 0.08 * prop_penalty
                    if score < best_score:
                        best_score = score
                        best_counts = current[:]
            return

        r_min = min_list[index]
        r_max = max_list[index]
        r_avg = avg_list[index]
        next_min = suffix_min[index + 1]
        next_max = suffix_max[index + 1]
        next_cap = suffix_cap[index + 1]

        min_num = max(0, remaining - next_cap)
        max_num = min(remaining, cap_list[index])

        for number in range(min_num, max_num + 1):
            rest = remaining - number
            n_min = cur_min + number * r_min
            n_max = cur_max + number * r_max
            if n_min + rest * next_min > high_bound:
                continue
            if n_max + rest * next_max < low_bound:
                continue
            current[index] = number
            search(index + 1, rest, n_min, n_max, cur_avg + number * r_avg)

    search(0, count, 0.0, 0.0, 0.0)
    return dict(zip(room_types, best_counts)) if best_counts is not None else None


def _estimate_room_prices(
    equations: list[dict[str, Any]],
    room_types: list[int],
    allowed_rooms: set[int] | None = None,
) -> dict[int, float]:
    """Оценка актуальной цены ₽/м² по комнатности с учётом временного тренда
    и мягкой Ridge-регуляризацией к текущей средней цене (без перетягивания редких типов).
    """
    if not room_types or len(equations) < len(room_types):
        return {}

    ref_date = max(eq["date"] for eq in equations)
    recent_eqs = [eq for eq in equations if (ref_date - eq["date"]).days <= 180]
    recent_area = sum(eq["area"] for eq in recent_eqs)
    if recent_area <= 0:
        return {}
    ref_price = sum(eq["price"] for eq in recent_eqs) / recent_area
    if not _is_plausible_m2(ref_price):
        return {}

    span_days = (ref_date - min(eq["date"] for eq in equations)).days
    use_time = span_days >= 90 and len(equations) >= len(room_types) + 2

    matrix: list[list[float]] = []
    values: list[float] = []
    room_seen_area: dict[int, float] = defaultdict(float)

    for eq in equations:
        da = eq["area"]
        if da <= 0:
            continue
        age_days = max(0, (ref_date - eq["date"]).days)
        recency_w = math.sqrt(0.5 ** (age_days / 365.25))
        wt = math.sqrt(da) * recency_w

        row = []
        for r in room_types:
            r_area = eq["areas"].get(r, 0.0)
            room_seen_area[r] += r_area
            row.append((r_area / da) * wt)
        if use_time:
            t_yr = (eq["date"] - ref_date).days / 365.25
            row.append(t_yr * wt)

        matrix.append(row)
        values.append((eq["price"] / da - ref_price) * wt)

    if len(matrix) < len(room_types):
        return {}

    k_rooms = len(room_types)
    col_energy = [
        sum(matrix[i][j] ** 2 for i in range(len(matrix))) for j in range(k_rooms)
    ]
    mean_energy = sum(col_energy) / max(k_rooms, 1)
    ridge_diag = [0.25 * max(1.0, mean_energy) for _ in range(k_rooms)]
    if use_time:
        time_energy = sum(matrix[i][k_rooms] ** 2 for i in range(len(matrix)))
        ridge_diag.append(1e-4 * max(1.0, time_energy))

    coefficients = _solve_ols(matrix, values, ridge_diag)
    if not coefficients:
        return {}

    result: dict[int, float] = {}
    for idx, r in enumerate(room_types):
        if allowed_rooms is not None and r not in allowed_rooms:
            continue
        if room_seen_area[r] <= 0:
            continue
        price_m2 = ref_price + coefficients[idx]
        if _is_plausible_m2(price_m2) and 0.65 * ref_price <= price_m2 <= 1.45 * ref_price:
            result[r] = price_m2
    return result


def _svg_months(points: list[dict], axis_note: str = "₽/м²") -> str:
    if not points:
        return '<p class="muted">Нет данных о продажах</p>'

    width, height = 900, 340
    left, right, top, bottom = 80, 40, 30, 60
    dates = [point["date"] for point in points]
    values = [point["m2"] for point in points]
    values.extend(point["new_m2"] for point in points if point["new_m2"] is not None)
    low, high = min(values) * 0.95, max(values) * 1.05
    y_range = high - low or 1
    x_start, x_range = dates[0].toordinal(), dates[-1].toordinal() - dates[0].toordinal() or 1

    def x_pos(value: date) -> float:
        if len(dates) == 1:
            return (left + width - right) / 2
        return left + (value.toordinal() - x_start) / x_range * (width - left - right)

    def y_pos(value: float) -> float:
        return top + (high - value) / y_range * (height - top - bottom)

    parts = []
    for index in range(4):
        value = low + y_range * index / 3
        y = y_pos(value)
        parts.append(
            f'<line x1="{left}" y1="{y:.0f}" x2="{width-right}" y2="{y:.0f}" '
            'stroke="#e2e8f0" stroke-dasharray="3,4"/>'
        )
        parts.append(
            f'<text x="{left-8}" y="{y+4:.0f}" font-size="11" text-anchor="end" '
            f'fill="#718096">{int(value / 1000)}к</text>'
        )

    for idx in _x_label_indices(len(dates), 11):
        value = dates[idx]
        x = x_pos(value)
        parts.append(
            f'<text x="{x:.0f}" y="{height-bottom+20}" font-size="10" '
            f'text-anchor="middle" fill="#4a5568">{_month_label(value)}</text>'
        )

    new_points = [point for point in points if point["new_m2"] is not None]
    if len(new_points) >= 2:
        coordinates = " ".join(
            f"{x_pos(point['date']):.0f},{y_pos(point['new_m2']):.0f}"
            for point in new_points
        )
        parts.append(
            f'<polyline points="{coordinates}" fill="none" stroke="#ef8aae" '
            'stroke-width="2" stroke-dasharray="6,4"/>'
        )
    elif len(new_points) == 1:
        parts.append(
            f'<circle cx="{x_pos(new_points[0]["date"]):.0f}" '
            f'cy="{y_pos(new_points[0]["new_m2"]):.0f}" r="3.5" fill="#ef8aae"/>'
        )

    if len(points) >= 2:
        coordinates = " ".join(
            f"{x_pos(point['date']):.0f},{y_pos(point['m2']):.0f}" for point in points
        )
        parts.append(
            f'<polyline points="{coordinates}" fill="none" stroke="#d81b60" stroke-width="2.5"/>'
        )
    else:
        parts.append(
            f'<circle cx="{x_pos(points[0]["date"]):.0f}" '
            f'cy="{y_pos(points[0]["m2"]):.0f}" r="4.5" fill="#d81b60"/>'
        )

    return (
        '<div class="legend">'
        '<span><i class="dot blue"></i>Накопленная · <i class="dot red"></i>Новые ДДУ</span>'
        f'<span class="axis-note">{axis_note}</span>'
        '</div>'
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'
    )


def _svg_demand(points: list[dict]) -> str:
    if not points:
        return '<p class="muted">Нет данных по объёму сделок</p>'

    width, height = 900, 250
    left, right, top, bottom = 64, 28, 24, 52
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_ddu = max((p["ddu"] for p in points), default=0)
    if max_ddu <= 0:
        return '<p class="muted">Нет данных по объёму сделок</p>'

    high = max_ddu * 1.12
    parts = []
    for index in range(4):
        value = high * index / 3
        y = top + plot_h - (value / high * plot_h)
        parts.append(
            f'<line x1="{left}" y1="{y:.0f}" x2="{width-right}" y2="{y:.0f}" '
            'stroke="#e2e8f0" stroke-dasharray="3,4"/>'
        )
        parts.append(
            f'<text x="{left-8}" y="{y+4:.0f}" font-size="11" text-anchor="end" '
            f'fill="#718096">{int(round(value))}</text>'
        )

    n = len(points)
    slot = plot_w / max(n, 1)
    bar_w = max(3.0, min(28.0, slot * 0.68))

    for idx, point in enumerate(points):
        cx = left + slot * (idx + 0.5)
        bar_h = max(1.0, (point["ddu"] / high) * plot_h) if point["ddu"] > 0 else 0
        y = top + plot_h - bar_h
        if bar_h > 0:
            parts.append(
                f'<rect x="{cx - bar_w / 2:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
                f'height="{bar_h:.1f}" rx="3" fill="#d81b60" opacity="0.82">'
                f'<title>{_month_label(point["date"])}: {int(round(point["ddu"]))} ДДУ '
                f'({_fmt_int(point["area"])} м²)</title></rect>'
            )

    for idx in _x_label_indices(n, 11):
        cx = left + slot * (idx + 0.5)
        parts.append(
            f'<text x="{cx:.0f}" y="{height-bottom+20}" font-size="10" '
            f'text-anchor="middle" fill="#4a5568">{_month_label(points[idx]["date"])}</text>'
        )

    total_ddu = sum(p["ddu"] for p in points)
    total_area = sum(p["area"] for p in points)
    return (
        '<div class="legend">'
        f'<span>Всего за период: {_fmt_int(total_ddu)} ДДУ ({_fmt_int(total_area)} м²)</span>'
        '<span class="axis-note">ДДУ / мес.</span>'
        '</div>'
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'
    )


def _svg_rooms(
    prices: dict[int, float],
    note: str = "",
    areas_by_rooms: dict[int, list[float]] | None = None,
) -> str:
    prices = {
        rooms: price
        for rooms, price in prices.items()
        if _is_plausible_m2(price)
    }
    if not prices:
        return '<p class="muted">Недостаточно данных для оценки ₽/м² по комнатности</p>'

    width, bar_height, gap, left, right = 760, 38, 12, 120, 170
    height = (bar_height + gap) * len(prices) + 20
    max_price = max(prices.values())
    parts = []
    for index, (rooms, price) in enumerate(sorted(prices.items())):
        y = index * (bar_height + gap) + 10
        bar_width = max(6.0, price / max_price * (width - left - right))
        area_values = (areas_by_rooms or {}).get(rooms, [])
        if area_values:
            min_value = min(area_values)
            max_value = max(area_values)
            min_area = f"{min_value:.1f}".replace(".", ",")
            max_area = f"{max_value:.1f}".replace(".", ",")
            area_range = (
                f"{min_area} м²" if min_value == max_value else f"{min_area}–{max_area} м²"
            )
            room_label = (
                f'<text x="{left-12}" y="{y+bar_height/2-2}" font-size="13" '
                f'text-anchor="end" fill="#1a202c">{rooms}-комн.</text>'
                f'<text x="{left-12}" y="{y+bar_height/2+13}" font-size="10.5" '
                f'text-anchor="end" fill="#64748b">{area_range}</text>'
            )
        else:
            room_label = (
                f'<text x="{left-12}" y="{y+bar_height/2+5}" font-size="13" '
                f'text-anchor="end" fill="#1a202c">{rooms}-комн.</text>'
            )
        bar_and_price = (
            f'<rect x="{left}" y="{y}" width="{bar_width:.0f}" height="{bar_height}" '
            'fill="#d81b60" rx="5"/>'
            f'<text x="{left+bar_width+10:.0f}" y="{y+bar_height/2+5}" '
            f'font-size="13" fill="#1a202c">≈ {_fmt_int(price)} ₽/м²</text>'
        )
        parts.append(room_label + bar_and_price)
    prefix = f'<div class="legend"><span>{note}</span><span class="axis-note">₽/м²</span></div>' if note else ""
    return prefix + (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'
    )


def _svg_inventory(room_buckets: dict[str, dict[str, float]]) -> str:
    if not room_buckets:
        return '<p class="muted">Нет данных по квартирографии</p>'

    total = sum(item["count"] for item in room_buckets.values())
    if total <= 0:
        return '<p class="muted">Нет данных по квартирографии</p>'

    width, bar_height, gap, left, right = 760, 34, 12, 110, 260
    height = (bar_height + gap) * len(room_buckets) + 18
    max_count = max(item["count"] for item in room_buckets.values())
    parts = []
    for index, (label, item) in enumerate(room_buckets.items()):
        y = index * (bar_height + gap) + 9
        cnt = item["count"]
        pct = cnt / total * 100.0
        avg_area = item["area_sum"] / cnt if cnt else 0.0
        bar_width = max(6.0, cnt / max_count * (width - left - right))
        parts.append(
            f'<text x="{left-12}" y="{y+bar_height/2+5}" font-size="13" '
            f'text-anchor="end" fill="#1a202c">{label}</text>'
            f'<rect x="{left}" y="{y}" width="{bar_width:.0f}" height="{bar_height}" '
            'fill="#d81b60" rx="5"/>'
            f'<text x="{left+bar_width+10:.0f}" y="{y+bar_height/2+5}" '
            f'font-size="12.5" fill="#1a202c">{pct:.1f}% · {_fmt_int(cnt)} кв. (ср. {avg_area:.1f} м²)</text>'
        )
    return (
        f'<div class="legend"><span>Всего квартир в квартирографии: {_fmt_int(total)}</span>'
        '<span class="axis-note">Доля · кол-во · ср. площадь</span></div>'
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'
    )


def _analyze_single_object(
    sales_rows: list[dict[str, Any]],
    areas_by_rooms: dict[int, list[float]],
) -> dict[str, Any]:
    room_types = sorted(areas_by_rooms)
    average_areas = {
        rooms: sum(areas) / len(areas) for rooms, areas in areas_by_rooms.items()
    }

    valid_rows = []
    for row in sales_rows:
        decl_date = row["decl_date"]
        if not decl_date:
            continue
        ddu_count = int(row["ddu_count"] or 0)
        area = float(row["residential_area"] or 0)
        price = float(row["residential_price"] or 0)
        if ddu_count <= 0 or area <= 0 or price <= 0:
            continue
        if not _is_plausible_m2(price / area):
            continue
        valid_rows.append({
            "date": decl_date,
            "ddu_count": ddu_count,
            "area": area,
            "price": price,
        })

    monthly: dict[str, dict[str, Any]] = {}
    for item in valid_rows:
        key = item["date"].strftime("%Y-%m")
        monthly[key] = {
            "ym": key,
            "date": item["date"],
            "ddu_count": item["ddu_count"],
            "area": item["area"],
            "price": item["price"],
        }

    points = []
    monthly_deltas = []
    latest_valid_delta = None
    for point in monthly.values():
        point["m2"] = point["price"] / point["area"]
        point["new_m2"] = None
        if points:
            previous = points[-1]
            m_diff = max(1, _months_between(previous["date"], point["date"]))
            delta_count = point["ddu_count"] - previous["ddu_count"]
            delta_area = point["area"] - previous["area"]
            delta_price = point["price"] - previous["price"]
            if delta_count > 0 and delta_area >= MIN_DELTA_AREA_FOR_NEW_M2 and delta_price > 0:
                candidate_m2 = delta_price / delta_area
                if (
                    _is_plausible_m2(candidate_m2)
                    and 0.35 * point["m2"] <= candidate_m2 <= 2.5 * point["m2"]
                ):
                    point["new_m2"] = candidate_m2
                    delta_info = {
                        "prev_date": previous["date"],
                        "date": point["date"],
                        "m_diff": m_diff,
                        "delta_count": delta_count,
                        "delta_area": delta_area,
                        "delta_price": delta_price,
                        "new_m2": candidate_m2,
                        "monthly_ddu": delta_count / m_diff,
                        "monthly_area": delta_area / m_diff,
                        "monthly_price": delta_price / m_diff,
                    }
                    monthly_deltas.append(delta_info)
                    latest_valid_delta = delta_info
        points.append(point)

    ols_equations: list[dict[str, Any]] = []
    previous_item = None
    for item in valid_rows:
        if previous_item is not None and room_types:
            delta_count = item["ddu_count"] - previous_item["ddu_count"]
            delta_area = item["area"] - previous_item["area"]
            delta_price = item["price"] - previous_item["price"]
            if delta_count > 0 and delta_area > 0 and delta_price > 0:
                delta_m2 = delta_price / delta_area
                current_m2 = item["price"] / item["area"]
                if (
                    _is_plausible_m2(delta_m2)
                    and 0.35 * current_m2 <= delta_m2 <= 2.5 * current_m2
                ):
                    composition = _best_composition(delta_count, delta_area, areas_by_rooms)
                    if composition:
                        estimated_areas = {
                            rooms: count * average_areas[rooms]
                            for rooms, count in composition.items()
                        }
                        estimated_total = sum(estimated_areas.values()) or 1.0
                        scale = delta_area / estimated_total
                        scaled_by_room = {
                            rooms: estimated_areas.get(rooms, 0.0) * scale
                            for rooms in room_types
                        }
                        ols_equations.append({
                            "date": item["date"],
                            "area": delta_area,
                            "price": delta_price,
                            "areas": scaled_by_room,
                        })
        previous_item = item

    min_units = (
        MIN_UNITS_FOR_ROOM_ESTIMATE
        if any(len(v) >= MIN_UNITS_FOR_ROOM_ESTIMATE for v in areas_by_rooms.values())
        else 1
    )
    allowed_rooms = {r for r in room_types if len(areas_by_rooms[r]) >= min_units}
    prices_by_rooms = _estimate_room_prices(ols_equations, room_types, allowed_rooms)

    lp = points[-1] if points else None
    ld = latest_valid_delta
    summary = {
        "reports_count": len(points),
        "latest_period": _month_label(lp["date"]) if lp else None,
        "accumulated_m2": round(lp["m2"]) if lp else None,
        "accumulated_ddu": lp["ddu_count"] if lp else None,
        "accumulated_area": round(lp["area"], 1) if lp else None,
        "accumulated_price": round(lp["price"]) if lp else None,
        "new_m2": round(ld["new_m2"]) if ld else None,
        "sales_pace": round(ld["monthly_ddu"], 1) if ld else None,
        "delta_count": ld["delta_count"] if ld else None,
        "delta_area": round(ld["delta_area"], 1) if ld else None,
        "delta_price": round(ld["delta_price"]) if ld else None,
        "delta_months": ld["m_diff"] if ld else None,
        "delta_period": (
            f"{_month_label(ld['prev_date'])} → {_month_label(ld['date'])}"
            if ld else None
        ),
        "ols_equations_count": len(ols_equations),
    }

    return {
        "points": points,
        "monthly_deltas": monthly_deltas,
        "latest_point": lp,
        "latest_delta": ld,
        "prices_by_rooms": prices_by_rooms,
        "pooled_equations": ols_equations,
        "summary": summary,
    }


def _build_area_analytics(
    lat: float,
    lng: float,
    radius: int,
    objects_data: list[dict[str, Any]],
    sales_by_obj: dict[int, list[dict[str, Any]]],
    lots_by_obj: dict[int, dict[int, list[float]]],
) -> dict[str, Any]:
    area_acc_by_month: dict[str, dict[str, Any]] = {}
    area_new_by_month: dict[str, dict[str, float]] = defaultdict(
        lambda: {"ddu": 0.0, "area": 0.0, "price": 0.0}
    )

    obj_room_estimates: dict[int, list[float]] = defaultdict(list)
    all_pooled_equations: list[dict[str, Any]] = []
    all_room_types: set[int] = set()
    area_room_unit_counts: dict[int, int] = defaultdict(int)
    ols_object_count = 0

    inv_buckets: dict[int, dict[str, float]] = defaultdict(lambda: {"count": 0.0, "area_sum": 0.0})
    total_lots_all = 0
    total_lots_area_all = 0.0

    sell_through_sold = 0
    sell_through_total = 0
    sell_through_objects = 0

    comm_price_sum = 0.0
    comm_area_sum = 0.0
    comm_count_sum = 0
    comm_objects = 0
    park_price_sum = 0.0
    park_count_sum = 0
    park_objects = 0

    objects_building = 0
    objects_ready = 0
    delivery_years: dict[str, int] = defaultdict(int)

    objects_with_sales = 0
    latest_deltas_by_obj: list[tuple[date, float]] = []
    latest_deltas_all: list[dict[str, Any]] = []
    acc_price_sum_latest = 0.0
    acc_area_sum_latest = 0.0

    objects_table: list[dict[str, Any]] = []

    for obj in objects_data:
        oid = obj["id"]
        status = STATUS_MAP.get(obj["site_status"], obj["site_status"])
        if status == "Сдан":
            objects_ready += 1
            delivery_years["Сданы"] += 1
        elif status == "Строится":
            objects_building += 1
            if obj["ready_date"]:
                delivery_years[str(obj["ready_date"].year)] += 1
            else:
                delivery_years["Срок не указан"] += 1
        else:
            if obj["ready_date"]:
                delivery_years[str(obj["ready_date"].year)] += 1
            else:
                delivery_years["Срок не указан"] += 1

        areas_by_rooms = lots_by_obj.get(oid, {})
        obj_total_lots = sum(len(v) for v in areas_by_rooms.values())
        for r, areas in areas_by_rooms.items():
            area_room_unit_counts[r] += len(areas)
            bucket_key = r if r <= 3 else 4
            inv_buckets[bucket_key]["count"] += len(areas)
            inv_buckets[bucket_key]["area_sum"] += sum(areas)
            total_lots_all += len(areas)
            total_lots_area_all += sum(areas)

        raw_sales = sales_by_obj.get(oid, [])

        last_comm = None
        last_park = None
        for row in raw_sales:
            if not row["decl_date"]:
                continue
            c_cnt = int(row["commercial_ddu_count"] or 0)
            c_area = float(row["commercial_area"] or 0)
            c_price = float(row["commercial_price"] or 0)
            if c_cnt > 0 and c_area > 0 and c_price > 0:
                if MIN_COMMERCIAL_M2 <= (c_price / c_area) <= MAX_COMMERCIAL_M2:
                    last_comm = (c_cnt, c_area, c_price)

            p_cnt = int(row["parking_ddu_count"] or 0)
            p_price = float(row["parking_price"] or 0)
            if p_cnt > 0 and p_price > 0:
                if MIN_PARKING_UNIT <= (p_price / p_cnt) <= MAX_PARKING_UNIT:
                    last_park = (p_cnt, p_price)

        if last_comm:
            comm_count_sum += last_comm[0]
            comm_area_sum += last_comm[1]
            comm_price_sum += last_comm[2]
            comm_objects += 1
        if last_park:
            park_count_sum += last_park[0]
            park_price_sum += last_park[1]
            park_objects += 1

        res = _analyze_single_object(raw_sales, areas_by_rooms)

        if res["points"]:
            objects_with_sales += 1
            lp = res["latest_point"]
            acc_price_sum_latest += lp["price"]
            acc_area_sum_latest += lp["area"]

            for pt in res["points"]:
                ym = pt["ym"]
                if ym not in area_acc_by_month:
                    area_acc_by_month[ym] = {
                        "date": date(pt["date"].year, pt["date"].month, 1),
                        "price": 0.0,
                        "area": 0.0,
                    }
                area_acc_by_month[ym]["price"] += pt["price"]
                area_acc_by_month[ym]["area"] += pt["area"]

        for d_info in res["monthly_deltas"]:
            m_diff = d_info["m_diff"]
            if 1 <= m_diff <= 3:
                end_month = date(d_info["date"].year, d_info["date"].month, 1)
                for shift in range(m_diff):
                    m_date = _shift_month(end_month, -shift)
                    ym = m_date.strftime("%Y-%m")
                    area_new_by_month[ym]["ddu"] += d_info["monthly_ddu"]
                    area_new_by_month[ym]["area"] += d_info["monthly_area"]
                    area_new_by_month[ym]["price"] += d_info["monthly_price"]

        ld = res["latest_delta"]
        if ld:
            latest_deltas_by_obj.append((ld["date"], ld["new_m2"]))
            latest_deltas_all.append(ld)

        if res["prices_by_rooms"]:
            ols_object_count += 1
        for r, p in res["prices_by_rooms"].items():
            obj_room_estimates[r].append(p)
            all_room_types.add(r)
        for eq in res["pooled_equations"]:
            all_pooled_equations.append(eq)
            all_room_types.update(eq["areas"].keys())

        obj_sell_through = None
        if obj_total_lots > 0 and res["latest_point"]:
            sold_ddu = res["latest_point"]["ddu_count"]
            if sold_ddu <= obj_total_lots * 1.15:
                capped_sold = min(sold_ddu, obj_total_lots)
                obj_sell_through = round(capped_sold / obj_total_lots * 100.0, 1)
                sell_through_sold += capped_sold
                sell_through_total += obj_total_lots
                sell_through_objects += 1

        objects_table.append({
            "id": oid,
            "name": obj["name"] or f"Объект №{oid}",
            "site_status": status,
            "ready_date": str(obj["ready_date"]) if obj["ready_date"] else None,
            "distance_m": int(obj["distance_m"]),
            "price_m2": round(ld["new_m2"]) if ld else None,
            "accumulated_m2": round(res["latest_point"]["m2"]) if res["latest_point"] else None,
            "sales_pace": round(ld["monthly_ddu"], 1) if ld else None,
            "sell_through_pct": obj_sell_through,
            "total_lots": obj_total_lots or None,
        })

    sorted_yms = sorted(area_acc_by_month.keys())
    area_points = []
    for ym in sorted_yms:
        acc = area_acc_by_month[ym]
        acc_m2 = acc["price"] / acc["area"]
        new_m2 = None
        if ym in area_new_by_month:
            nb = area_new_by_month[ym]
            if nb["area"] >= MIN_DELTA_AREA_FOR_NEW_M2 and nb["price"] > 0:
                cand = nb["price"] / nb["area"]
                if _is_plausible_m2(cand) and 0.35 * acc_m2 <= cand <= 2.5 * acc_m2:
                    new_m2 = cand
        area_points.append({
            "date": acc["date"],
            "m2": acc_m2,
            "new_m2": new_m2,
        })

    demand_points = []
    for ym in sorted(area_new_by_month.keys()):
        nb = area_new_by_month[ym]
        if nb["ddu"] > 0:
            yr, mo = map(int, ym.split("-"))
            demand_points.append({
                "date": date(yr, mo, 1),
                "ddu": nb["ddu"],
                "area": nb["area"],
                "price": nb["price"],
            })

    sorted_rooms = sorted(all_room_types)
    area_min_units = (
        MIN_UNITS_FOR_ROOM_ESTIMATE
        if any(area_room_unit_counts[r] >= MIN_UNITS_FOR_ROOM_ESTIMATE for r in sorted_rooms)
        else 1
    )
    pooled_allowed = {
        r for r in sorted_rooms if area_room_unit_counts[r] >= area_min_units
    }
    pooled_prices = _estimate_room_prices(
        all_pooled_equations, sorted_rooms, pooled_allowed
    )

    area_rooms_prices: dict[int, float] = {}
    used_median_cnt = 0
    used_pooled_cnt = 0
    for r in sorted_rooms:
        if len(obj_room_estimates[r]) >= 2:
            area_rooms_prices[r] = statistics.median(obj_room_estimates[r])
            used_median_cnt += 1
        elif r in pooled_prices:
            area_rooms_prices[r] = pooled_prices[r]
            used_pooled_cnt += 1
        elif len(obj_room_estimates[r]) == 1:
            area_rooms_prices[r] = obj_room_estimates[r][0]

    if used_median_cnt > 0:
        if used_pooled_cnt > 0:
            rooms_note = (
                f"Медиана по {ols_object_count} ЖК + пулинг "
                f"({len(all_pooled_equations)} сделок)"
            )
        else:
            rooms_note = f"Медиана по {ols_object_count} ЖК"
    elif used_pooled_cnt > 0:
        rooms_note = f"Сводная оценка по {len(all_pooled_equations)} сделкам в локации"
    elif area_rooms_prices:
        rooms_note = f"Оценка по {ols_object_count} ЖК"
    else:
        rooms_note = ""

    recent_obj_prices: list[float] = []
    if latest_deltas_by_obj:
        latest_delta_date = max(d for d, _ in latest_deltas_by_obj)
        recent_obj_prices = [
            p for d, p in latest_deltas_by_obj
            if _months_between(d, latest_delta_date) <= 12
        ] or [p for _, p in latest_deltas_by_obj]

    avg_new_m2 = None
    monthly_ddu = None
    monthly_area = None
    monthly_revenue_mln = None
    avg_deal_price = None
    avg_deal_area = None
    demand_window_months = None
    demand_tot_ddu = None
    demand_tot_area = None
    demand_tot_price = None
    demand_period_label = None

    if demand_points:
        first_d_date = demand_points[0]["date"]
        last_d_date = demand_points[-1]["date"]
        recent_demand = [
            p for p in demand_points
            if _months_between(p["date"], last_d_date) <= 5
        ]
        if recent_demand:
            window_months = min(6, max(1, _months_between(first_d_date, last_d_date) + 1))
            tot_ddu = sum(p["ddu"] for p in recent_demand)
            tot_area = sum(p["area"] for p in recent_demand)
            tot_price = sum(p["price"] for p in recent_demand)
            demand_window_months = window_months
            demand_tot_ddu = round(tot_ddu, 1)
            demand_tot_area = round(tot_area, 1)
            demand_tot_price = round(tot_price)
            win_start = recent_demand[0]["date"]
            demand_period_label = (
                _month_label(last_d_date)
                if win_start == last_d_date
                else f"{_month_label(win_start)} — {_month_label(last_d_date)}"
            )
            if tot_area > 0:
                avg_new_m2 = round(tot_price / tot_area)
            monthly_ddu = round(tot_ddu / window_months, 1)
            monthly_area = round(tot_area / window_months)
            monthly_revenue_mln = round((tot_price / window_months) / 1_000_000, 1)
            if tot_ddu > 0:
                avg_deal_price = round(tot_price / tot_ddu)
                avg_deal_area = round(tot_area / tot_ddu, 1)

    if avg_new_m2 is None and latest_deltas_all:
        tot_area = sum(d["delta_area"] for d in latest_deltas_all)
        tot_price = sum(d["delta_price"] for d in latest_deltas_all)
        tot_ddu = sum(d["delta_count"] for d in latest_deltas_all)
        demand_tot_ddu = round(tot_ddu, 1)
        demand_tot_area = round(tot_area, 1)
        demand_tot_price = round(tot_price)
        if tot_area > 0:
            avg_new_m2 = round(tot_price / tot_area)
        if tot_ddu > 0:
            avg_deal_price = round(tot_price / tot_ddu)
            avg_deal_area = round(tot_area / tot_ddu, 1)

    yoy_change_pct = None
    yoy_recent_m2 = None
    yoy_prev_m2 = None
    yoy_mode = None
    if len(area_points) >= 6:
        latest_date = area_points[-1]["date"]
        recent_new = [
            p for p in area_points
            if p["new_m2"] is not None and _months_between(p["date"], latest_date) <= 2
        ]
        year_ago_new = [
            p for p in area_points
            if p["new_m2"] is not None and 11 <= _months_between(p["date"], latest_date) <= 14
        ]
        if recent_new and year_ago_new:
            r_avg = statistics.mean(p["new_m2"] for p in recent_new)
            y_avg = statistics.mean(p["new_m2"] for p in year_ago_new)
            if y_avg > 0:
                yoy_change_pct = round((r_avg - y_avg) / y_avg * 100.0, 1)
                yoy_recent_m2 = round(r_avg)
                yoy_prev_m2 = round(y_avg)
                yoy_mode = "new"
        else:
            year_ago_acc = [
                p for p in area_points
                if 11 <= _months_between(p["date"], latest_date) <= 13
            ]
            if year_ago_acc and year_ago_acc[-1]["m2"] > 0:
                y_prev = year_ago_acc[-1]["m2"]
                y_curr = area_points[-1]["m2"]
                yoy_change_pct = round((y_curr - y_prev) / y_prev * 100.0, 1)
                yoy_recent_m2 = round(y_curr)
                yoy_prev_m2 = round(y_prev)
                yoy_mode = "acc"

    delivery_breakdown = []
    if delivery_years.get("Сданы"):
        delivery_breakdown.append({"label": "Сданы", "count": delivery_years["Сданы"]})
    for yr in sorted(k for k in delivery_years if k.isdigit()):
        delivery_breakdown.append({"label": yr, "count": delivery_years[yr]})
    if delivery_years.get("Срок не указан"):
        delivery_breakdown.append(
            {"label": "Срок не указан", "count": delivery_years["Срок не указан"]}
        )

    labeled_inventory = {}
    for k in sorted(inv_buckets):
        label = "4+-комн." if k >= 4 else f"{k}-комн."
        labeled_inventory[label] = inv_buckets[k]

    kpis = {
        "objects_total": len(objects_data),
        "objects_building": objects_building,
        "objects_ready": objects_ready,
        "objects_with_sales": objects_with_sales,
        "avg_new_m2": avg_new_m2,
        "median_object_m2": round(statistics.median(recent_obj_prices)) if recent_obj_prices else None,
        "min_object_m2": round(min(recent_obj_prices)) if recent_obj_prices else None,
        "max_object_m2": round(max(recent_obj_prices)) if recent_obj_prices else None,
        "accumulated_m2": round(acc_price_sum_latest / acc_area_sum_latest) if acc_area_sum_latest > 0 else None,
        "yoy_change_pct": yoy_change_pct,
        "monthly_ddu": monthly_ddu,
        "monthly_area": monthly_area,
        "monthly_revenue_mln": monthly_revenue_mln,
        "avg_deal_price": avg_deal_price,
        "avg_deal_area": avg_deal_area,
        "total_lots": total_lots_all or None,
        "sold_lots": sell_through_sold or None,
        "sell_through_pct": (
            round(sell_through_sold / sell_through_total * 100.0, 1)
            if sell_through_total > 0 else None
        ),
        "avg_lot_area": round(total_lots_area_all / total_lots_all, 1) if total_lots_all > 0 else None,
        "commercial_avg_m2": round(comm_price_sum / comm_area_sum) if comm_area_sum > 0 else None,
        "commercial_sold_count": comm_count_sum or None,
        "parking_avg_unit_price": round(park_price_sum / park_count_sum) if park_count_sum > 0 else None,
        "parking_sold_count": park_count_sum or None,
    }

    formula_meta = {
        "demand_window_months": demand_window_months,
        "demand_period_label": demand_period_label,
        "demand_total_ddu": demand_tot_ddu,
        "demand_total_area": demand_tot_area,
        "demand_total_price": demand_tot_price,
        "recent_price_objects": len(recent_obj_prices),
        "yoy_recent_m2": yoy_recent_m2,
        "yoy_prev_m2": yoy_prev_m2,
        "yoy_mode": yoy_mode,
        "acc_total_price": round(acc_price_sum_latest) if acc_area_sum_latest > 0 else None,
        "acc_total_area": round(acc_area_sum_latest, 1) if acc_area_sum_latest > 0 else None,
        "sell_through_sold": sell_through_sold or None,
        "sell_through_total": sell_through_total or None,
        "sell_through_objects": sell_through_objects or None,
        "total_lots_area": round(total_lots_area_all, 1) if total_lots_all > 0 else None,
        "comm_total_price": round(comm_price_sum) if comm_area_sum > 0 else None,
        "comm_total_area": round(comm_area_sum, 1) if comm_area_sum > 0 else None,
        "comm_objects": comm_objects or None,
        "park_total_price": round(park_price_sum) if park_count_sum > 0 else None,
        "park_objects": park_objects or None,
    }

    room_labels = []
    room_prices_list = []
    room_avg_areas = []
    room_min_areas = []
    room_max_areas = []
    for r in sorted(area_rooms_prices.keys()):
        room_labels.append(f"{r}-комн.")
        room_prices_list.append(round(area_rooms_prices[r]))
        areas_all = []
        for obj_lots in lots_by_obj.values():
            areas_all.extend(obj_lots.get(r, []))
        if areas_all:
            room_avg_areas.append(round(sum(areas_all) / len(areas_all), 1))
            room_min_areas.append(round(min(areas_all), 1))
            room_max_areas.append(round(max(areas_all), 1))
        else:
            room_avg_areas.append(None)
            room_min_areas.append(None)
            room_max_areas.append(None)

    inv_labels = list(labeled_inventory.keys())
    inv_counts = [int(item["count"]) for item in labeled_inventory.values()]
    inv_areas = [round(item["area_sum"], 1) for item in labeled_inventory.values()]

    chart_data = {
        "price_dynamics": {
            "labels": [_month_label(p["date"]) for p in area_points],
            "cumulative": [round(p["m2"]) for p in area_points],
            "new_ddu": [round(p["new_m2"]) if p["new_m2"] is not None else None for p in area_points],
        },
        "sales_volume": {
            "labels": [_month_label(p["date"]) for p in demand_points],
            "ddu": [round(p["ddu"], 1) for p in demand_points],
            "area_m2": [round(p["area"], 1) for p in demand_points],
            "revenue_mln": [round(p["price"] / 1_000_000, 2) for p in demand_points],
        },
        "room_prices": {
            "labels": room_labels,
            "prices": room_prices_list,
            "avg_areas": room_avg_areas,
            "min_areas": room_min_areas,
            "max_areas": room_max_areas,
        },
        "lot_structure": {
            "labels": inv_labels,
            "counts": inv_counts,
            "areas": inv_areas,
        },
    }

    return {
        "area": {
            "lat": round(lat, 5),
            "lng": round(lng, 5),
            "radius": radius,
            "objects_total": len(objects_data),
        },
        "kpis": kpis,
        "formula_meta": formula_meta,
        "delivery_breakdown": delivery_breakdown,
        "price_svg": _svg_months(area_points, f"₽/м² · {objects_with_sales} ЖК"),
        "demand_svg": _svg_demand(demand_points),
        "rooms_svg": _svg_rooms(area_rooms_prices, rooms_note),
        "inventory_svg": _svg_inventory(labeled_inventory),
        "objects_table": objects_table,
        "chart_data": chart_data,
    }


@router.get("/api/objects/{object_id}/price-stats")
async def object_price_stats(
    object_id: int,
    session: AsyncSession = Depends(get_session),
):
    object_row = (await session.execute(
        text("SELECT id, name, address FROM objects WHERE id = :id"),
        {"id": object_id},
    )).first()
    if object_row is None:
        raise HTTPException(status_code=404, detail="Объект не найден")

    rows = (await session.execute(text("""
        SELECT d.decl_date, s.residential_ddu_count AS ddu_count,
               s.residential_area, s.residential_price
          FROM documents d
          JOIN sales_19_7 s ON s.document_id = d.id
         WHERE d.object_id = :id
           AND d.has_sales_data = TRUE
           AND d.is_valid_for_analytics = TRUE
           AND d.decl_date IS NOT NULL
         ORDER BY d.decl_date, d.id
    """), {"id": object_id})).fetchall()

    latest_inventory = (await session.execute(text("""
        SELECT l.room_count, l.area
          FROM documents d
          JOIN lots l ON l.lot_set_id = d.lot_set_id
         WHERE d.id = (
             SELECT id FROM documents
              WHERE object_id = :id AND lot_set_id IS NOT NULL
                AND is_valid_for_analytics = TRUE
              ORDER BY decl_date DESC NULLS LAST, id DESC
              LIMIT 1
         )
           AND l.room_count > 0
           AND l.area > 0
    """), {"id": object_id})).fetchall()

    sales_list = [
        {
            "decl_date": r.decl_date,
            "ddu_count": r.ddu_count,
            "residential_area": r.residential_area,
            "residential_price": r.residential_price,
        }
        for r in rows
    ]
    areas_by_rooms: dict[int, list[float]] = defaultdict(list)
    for r in latest_inventory:
        areas_by_rooms[int(r.room_count)].append(float(r.area))

    result = await asyncio.to_thread(_analyze_single_object, sales_list, areas_by_rooms)

    points = result["points"]
    monthly_deltas = result["monthly_deltas"]
    monthly_sales: dict[str, dict[str, Any]] = {}
    for d_info in monthly_deltas:
        m_diff = d_info["m_diff"]
        if 1 <= m_diff <= 3:
            end_month = date(d_info["date"].year, d_info["date"].month, 1)
            for shift in range(m_diff):
                m_date = _shift_month(end_month, -shift)
                ym = m_date.strftime("%Y-%m")
                if ym not in monthly_sales:
                    monthly_sales[ym] = {"date": m_date, "ddu": 0.0, "area": 0.0, "price": 0.0}
                monthly_sales[ym]["ddu"] += d_info["monthly_ddu"]
                monthly_sales[ym]["area"] += d_info["monthly_area"]
                monthly_sales[ym]["price"] += d_info["monthly_price"]

    sales_points = [monthly_sales[ym] for ym in sorted(monthly_sales.keys()) if monthly_sales[ym]["ddu"] > 0]

    room_prices = result["prices_by_rooms"]
    room_labels = [f"{r}-комн." for r in sorted(room_prices.keys())]
    room_price_values = [round(room_prices[r]) for r in sorted(room_prices.keys())]
    room_avg_areas = []
    room_min_areas = []
    room_max_areas = []
    for r in sorted(room_prices.keys()):
        vals = areas_by_rooms.get(r, [])
        if vals:
            room_avg_areas.append(round(sum(vals) / len(vals), 1))
            room_min_areas.append(round(min(vals), 1))
            room_max_areas.append(round(max(vals), 1))
        else:
            room_avg_areas.append(None)
            room_min_areas.append(None)
            room_max_areas.append(None)

    inv_labels = []
    inv_counts = []
    inv_areas = []
    inv_buckets: dict[int, dict[str, float]] = defaultdict(lambda: {"count": 0.0, "area_sum": 0.0})
    for r, vals in areas_by_rooms.items():
        bucket_key = r if r <= 3 else 4
        inv_buckets[bucket_key]["count"] += len(vals)
        inv_buckets[bucket_key]["area_sum"] += sum(vals)
    for k in sorted(inv_buckets):
        inv_labels.append("4+-комн." if k >= 4 else f"{k}-комн.")
        inv_counts.append(int(inv_buckets[k]["count"]))
        inv_areas.append(round(inv_buckets[k]["area_sum"], 1))

    chart_data = {
        "price_dynamics": {
            "labels": [_month_label(p["date"]) for p in points],
            "cumulative": [round(p["m2"]) for p in points],
            "new_ddu": [round(p["new_m2"]) if p.get("new_m2") is not None else None for p in points],
        },
        "sales_volume": {
            "labels": [_month_label(p["date"]) for p in sales_points],
            "ddu": [round(p["ddu"], 1) for p in sales_points],
            "area_m2": [round(p["area"], 1) for p in sales_points],
            "revenue_mln": [round(p["price"] / 1_000_000, 2) for p in sales_points],
        },
        "room_prices": {
            "labels": room_labels,
            "prices": room_price_values,
            "avg_areas": room_avg_areas,
            "min_areas": room_min_areas,
            "max_areas": room_max_areas,
        },
        "lot_structure": {
            "labels": inv_labels,
            "counts": inv_counts,
            "areas": inv_areas,
        },
    }

    return {
        "object": {
            "id": object_row.id,
            "name": object_row.name,
            "address": object_row.address,
        },
        "summary": result["summary"],
        "price_svg": _svg_months(result["points"], "₽/м²"),
        "rooms_svg": _svg_rooms(
            result["prices_by_rooms"],
            areas_by_rooms=areas_by_rooms,
        ),
        "chart_data": chart_data,
    }


@router.get("/api/area/price-stats")
async def area_price_stats(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    radius: int = Query(default=1000, ge=100, le=5000),
    session: AsyncSession = Depends(get_session),
):
    object_rows = (await session.execute(text("""
        WITH ObjectsWithDistance AS (
            SELECT
                o.id, o.name, o.site_status, o.ready_date,
                ROUND(6371000 * acos(
                    LEAST(1.0, GREATEST(-1.0,
                        cos(radians(:lat)) * cos(radians(o.lat)) *
                        cos(radians(o.lon) - radians(:lng)) +
                        sin(radians(:lat)) * sin(radians(o.lat))
                    ))
                )) AS distance_m
            FROM objects o
            WHERE o.lat IS NOT NULL AND o.lon IS NOT NULL
        )
        SELECT id, name, site_status, ready_date, distance_m
          FROM ObjectsWithDistance
         WHERE distance_m <= :radius
         ORDER BY distance_m ASC, id ASC
    """), {"lat": lat, "lng": lng, "radius": radius})).fetchall()

    if not object_rows:
        return _build_area_analytics(lat, lng, radius, [], {}, {})

    object_ids = [int(r.id) for r in object_rows]
    objects_data = [
        {
            "id": int(r.id),
            "name": r.name,
            "site_status": r.site_status,
            "ready_date": r.ready_date,
            "distance_m": int(r.distance_m),
        }
        for r in object_rows
    ]

    sales_stmt = text("""
        SELECT d.object_id, d.decl_date,
               s.residential_ddu_count AS ddu_count,
               s.residential_area, s.residential_price,
               s.commercial_ddu_count, s.commercial_area, s.commercial_price,
               s.parking_ddu_count, s.parking_price
          FROM documents d
          JOIN sales_19_7 s ON s.document_id = d.id
         WHERE d.object_id IN :ids
           AND d.has_sales_data = TRUE
           AND d.is_valid_for_analytics = TRUE
           AND d.decl_date IS NOT NULL
         ORDER BY d.object_id, d.decl_date, d.id
    """).bindparams(bindparam("ids", expanding=True))
    sales_rows = (await session.execute(sales_stmt, {"ids": object_ids})).fetchall()

    lots_stmt = text("""
        WITH LatestLotDocs AS (
            SELECT DISTINCT ON (object_id) object_id, lot_set_id
              FROM documents
             WHERE object_id IN :ids
               AND lot_set_id IS NOT NULL
               AND is_valid_for_analytics = TRUE
             ORDER BY object_id, decl_date DESC NULLS LAST, id DESC
        )
        SELECT lld.object_id, l.room_count, l.area
          FROM LatestLotDocs lld
          JOIN lots l ON l.lot_set_id = lld.lot_set_id
         WHERE l.room_count > 0
           AND l.area > 0
    """).bindparams(bindparam("ids", expanding=True))
    lot_rows = (await session.execute(lots_stmt, {"ids": object_ids})).fetchall()

    sales_by_obj: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in sales_rows:
        sales_by_obj[int(r.object_id)].append({
            "decl_date": r.decl_date,
            "ddu_count": r.ddu_count,
            "residential_area": r.residential_area,
            "residential_price": r.residential_price,
            "commercial_ddu_count": r.commercial_ddu_count,
            "commercial_area": r.commercial_area,
            "commercial_price": r.commercial_price,
            "parking_ddu_count": r.parking_ddu_count,
            "parking_price": r.parking_price,
        })

    lots_by_obj: dict[int, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in lot_rows:
        lots_by_obj[int(r.object_id)][int(r.room_count)].append(float(r.area))

    return await asyncio.to_thread(
        _build_area_analytics,
        lat,
        lng,
        radius,
        objects_data,
        sales_by_obj,
        lots_by_obj,
    )