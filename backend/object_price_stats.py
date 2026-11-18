"""GET /api/objects/{object_id}/price-stats
Возвращает динамику средней цены м² и модельную оценку цены м² по комнатности.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session

router = APIRouter()
MONTHS_RU = ["янв", "фев", "мар", "апр", "май", "июн",
             "июл", "авг", "сен", "окт", "ноя", "дек"]


def _fmt_int(value: float) -> str:
    return f"{int(round(value)):,}".replace(",", " ")


def _month_label(value: date) -> str:
    return f"{MONTHS_RU[value.month - 1]} {str(value.year)[2:]}"


def _solve_ols(matrix: list[list[float]], values: list[float]) -> list[float] | None:
    if not matrix:
        return None

    n, k = len(matrix), len(matrix[0])
    normal = [
        [sum(matrix[i][a] * matrix[i][b] for i in range(n)) for b in range(k)]
        for a in range(k)
    ]
    target = [sum(matrix[i][a] * values[i] for i in range(n)) for a in range(k)]
    for i in range(k):
        normal[i][i] += 1e-6 * max(1.0, normal[i][i])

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
    average = {rooms: sum(values) / len(values) for rooms, values in inventory.items()}
    minimum = {rooms: min(values) for rooms, values in inventory.items()}
    maximum = {rooms: max(values) for rooms, values in inventory.items()}
    best: tuple[float, dict[int, int]] | None = None

    def search(index: int, remaining: int, counts: list[int]) -> None:
        nonlocal best
        if index == len(room_types) - 1:
            candidate = counts + [remaining]
            estimated_area = sum(
                number * average[rooms]
                for number, rooms in zip(candidate, room_types)
            )
            area_min = sum(
                number * minimum[rooms]
                for number, rooms in zip(candidate, room_types)
            )
            area_max = sum(
                number * maximum[rooms]
                for number, rooms in zip(candidate, room_types)
            )
            if area_min - 2 <= area <= area_max + 2:
                error = abs(estimated_area - area) / area
                if error <= 0.20 and (best is None or error < best[0]):
                    best = (error, dict(zip(room_types, candidate)))
            return

        for number in range(remaining + 1):
            search(index + 1, remaining - number, counts + [number])

    search(0, count, [])
    return best[1] if best else None


def _svg_months(points: list[dict]) -> str:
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
    for value in dates:
        x = x_pos(value)
        parts.append(
            f'<text x="{x:.0f}" y="{height-bottom+20}" font-size="10" '
            f'text-anchor="middle" fill="#4a5568">{_month_label(value)}</text>'
        )

    new_points = [point for point in points if point["new_m2"] is not None]
    if new_points:
        coordinates = " ".join(
            f"{x_pos(point['date']):.0f},{y_pos(point['new_m2']):.0f}"
            for point in new_points
        )
        parts.append(
            f'<polyline points="{coordinates}" fill="none" stroke="#ef8aae" '
            'stroke-width="2" stroke-dasharray="6,4"/>'
        )
    coordinates = " ".join(
        f"{x_pos(point['date']):.0f},{y_pos(point['m2']):.0f}" for point in points
    )
    parts.append(
        f'<polyline points="{coordinates}" fill="none" stroke="#d81b60" stroke-width="2.5"/>'
    )
    return '<div class="legend"><span>Накопленная средняя · новые ДДУ</span><span class="axis-note">₽/м²</span></div>' + (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'
    )


def _svg_rooms(prices: dict[int, float]) -> str:
    prices = {rooms: price for rooms, price in prices.items() if price > 0}
    if not prices:
        return '<p class="muted">Недостаточно данных для оценки ₽/м² по комнатности</p>'

    width, bar_height, gap, left, right = 760, 40, 14, 130, 160
    height = (bar_height + gap) * len(prices) + 20
    max_price = max(prices.values())
    parts = []
    for index, (rooms, price) in enumerate(sorted(prices.items())):
        y = index * (bar_height + gap) + 10
        bar_width = price / max_price * (width - left - right)
        parts.append(
            f'<text x="{left-12}" y="{y+bar_height/2+5}" font-size="13" '
            f'text-anchor="end" fill="#1a202c">{rooms}-комн.</text>'
            f'<rect x="{left}" y="{y}" width="{bar_width:.0f}" height="{bar_height}" '
            'fill="#d81b60" rx="5"/>'
            f'<text x="{left+bar_width+10:.0f}" y="{y+bar_height/2+5}" '
            f'font-size="13" fill="#1a202c">≈ {_fmt_int(price)} ₽/м²</text>'
        )
    return f'<svg viewBox="0 0 {width} {height}" width="100%" preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'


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
        SELECT d.id, d.decl_date, s.residential_ddu_count AS ddu_count,
               s.residential_area, s.residential_price
          FROM documents d
          JOIN sales_19_7 s ON s.document_id = d.id
         WHERE d.object_id = :id
           AND d.has_sales_data = TRUE
           AND d.is_valid_for_analytics = TRUE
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
    """), {"id": object_id})).fetchall()

    areas_by_rooms: dict[int, list[float]] = defaultdict(list)
    for row in latest_inventory:
        areas_by_rooms[int(row.room_count)].append(float(row.area))
    room_types = sorted(areas_by_rooms)
    average_areas = {
        rooms: sum(areas) / len(areas) for rooms, areas in areas_by_rooms.items()
    }

    monthly: dict[str, dict] = {}
    for row in rows:
        if not row.decl_date or row.residential_area <= 0 or row.residential_price <= 0:
            continue
        key = row.decl_date.strftime("%Y-%m")
        monthly[key] = {
            "date": row.decl_date,
            "area": float(row.residential_area),
            "price": float(row.residential_price),
        }
    points = []
    for point in monthly.values():
        point["m2"] = point["price"] / point["area"]
        point["new_m2"] = None
        if points:
            previous = points[-1]
            delta_area = point["area"] - previous["area"]
            delta_price = point["price"] - previous["price"]
            if delta_area > 0 and delta_price > 0:
                point["new_m2"] = delta_price / delta_area
        points.append(point)

    matrix, prices = [], []
    previous_row = None
    for row in rows:
        if previous_row is not None and room_types:
            delta_count = int(row.ddu_count or 0) - int(previous_row.ddu_count or 0)
            delta_area = float(row.residential_area or 0) - float(previous_row.residential_area or 0)
            delta_price = float(row.residential_price or 0) - float(previous_row.residential_price or 0)
            composition = _best_composition(delta_count, delta_area, areas_by_rooms)
            if composition and delta_price > 0:
                estimated_areas = {
                    rooms: count * average_areas[rooms]
                    for rooms, count in composition.items()
                }
                estimated_total = sum(estimated_areas.values()) or 1
                scale = delta_area / estimated_total
                matrix.append([
                    estimated_areas.get(rooms, 0) * scale for rooms in room_types
                ])
                prices.append(delta_price)
        previous_row = row

    prices_by_rooms = {}
    if room_types and len(matrix) >= len(room_types):
        coefficients = _solve_ols(matrix, prices)
        if coefficients:
            prices_by_rooms = dict(zip(room_types, coefficients))

    return {
        "object": {
            "id": object_row.id,
            "name": object_row.name,
            "address": object_row.address,
        },
        "price_svg": _svg_months(points),
        "rooms_svg": _svg_rooms(prices_by_rooms),
    }
