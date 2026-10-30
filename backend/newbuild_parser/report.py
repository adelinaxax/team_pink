import sqlite3
from datetime import datetime
from pathlib import Path
from html import escape

DB_PATH = Path(__file__).resolve().parent / "data" / "novostroyki.db"
OUT_PATH = Path(__file__).resolve().parent / "report.html"


def fmt(v, digits=0):
    if v is None:
        return "—"
    if digits == 0:
        return f"{int(v):,}".replace(",", " ")
    return f"{v:,.{digits}f}".replace(",", " ")


def ru_date(iso):
    if not iso:
        return "—"
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return iso


def chart(points):
    """Простой SVG-график: ДДУ по квартирам по датам деклараций."""
    if len(points) < 2:
        return ""
    w, h, pad = 500, 150, 35
    xs = [datetime.strptime(d, "%Y-%m-%d").toordinal() for d, _ in points]
    ys = [v for _, v in points]
    x0, x1 = min(xs), max(xs)
    y1 = max(ys) or 1

    def px(x): return pad + (x - x0) / ((x1 - x0) or 1) * (w - 2 * pad)
    def py(y): return h - pad - y / y1 * (h - 2 * pad)

    poly = " ".join(f"{px(x):.0f},{py(y):.0f}" for x, y in zip(xs, ys))
    dots = "".join(
        f'<circle cx="{px(x):.0f}" cy="{py(y):.0f}" r="4" fill="#2b6cb0"/>'
        f'<text x="{px(x):.0f}" y="{py(y)-10:.0f}" font-size="11" text-anchor="middle">{fmt(y)}</text>'
        for x, y in zip(xs, ys)
    )
    labels = (
        f'<text x="{pad}" y="{h-10}" font-size="10">{ru_date(points[0][0])}</text>'
        f'<text x="{w-pad}" y="{h-10}" font-size="10" text-anchor="end">{ru_date(points[-1][0])}</text>'
    )
    return (
        f'<div class="cap">Договоры долевого участия (квартиры), шт.</div>'
        f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
        f'<polyline points="{poly}" fill="none" stroke="#2b6cb0" stroke-width="2"/>'
        f'{dots}{labels}</svg>'
    )


def nspd_link(cad: str) -> str:
    return f"https://nspd.gov.ru/map?thematic=PKK&query={cad}"


def plot_badge(status: str) -> tuple[str, str]:
    return {
        "ok": ("ok", "в НСПД"),
        "not_found": ("warn", "не найден"),
        "error": ("err", "ошибка"),
        "new": ("muted", "не проверен"),
    }.get(status or "", ("muted", status or ""))


def osm_badge(osm_type: str | None) -> str:
    """Маленькая подпись, что за тип объекта в OSM."""
    if not osm_type:
        return ""
    pretty = {
        "apartments": "многоэтажка",
        "residential": "жилой дом",
        "construction": "стройка",
        "house": "частный дом",
    }.get(osm_type, osm_type)
    return f' <span class="osm-type">{escape(pretty)}</span>'


def build_report():
    if not DB_PATH.exists():
        print(f"База не найдена: {DB_PATH}")
        return
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    # Координаты и адрес из geo.py / geo_nspd.py: таблица object_geo
    has_geo = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='object_geo'").fetchone() is not None
    geo_cols = ("g.lat AS lat, g.lon AS lon, g.address AS geo_address, g.source AS geo_source"
                if has_geo else "NULL AS lat, NULL AS lon, NULL AS geo_address, NULL AS geo_source")
    geo_join = "LEFT JOIN object_geo g ON g.object_id = o.id" if has_geo else ""

    # Кадастровые номера и адрес участков из geo_nspd.py
    has_plots = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='object_plots'").fetchone() is not None

    # Названия ЖК из OSM (geo_osm.py). Колонки может не быть - тогда NULL.
    plots_cols = {r["name"] for r in cur.execute("PRAGMA table_info(object_plots)")} if has_plots else set()
    has_osm = "osm_name" in plots_cols
    has_osm_type = "osm_type" in plots_cols

    # Все объекты, у которых есть декларации
    objs = cur.execute(f"""
        SELECT o.id, o.name, o.address, {geo_cols},
               COUNT(d.id) AS n,
               MIN(d.doc_date) AS d0,
               MAX(d.doc_date) AS d1
        FROM objects o
        JOIN documents d ON d.object_id = o.id AND d.status = 'parsed'
        {geo_join}
        GROUP BY o.id
        ORDER BY o.name
    """).fetchall()

    total_docs = cur.execute("SELECT COUNT(*) FROM documents WHERE status='parsed'").fetchone()[0]
    total_items = cur.execute("SELECT COUNT(*) FROM declaration_items").fetchone()[0]
    last_date = cur.execute("SELECT MAX(doc_date) FROM documents").fetchone()[0]

    total_with_plot = (cur.execute(
        "SELECT COUNT(DISTINCT object_id) FROM object_plots WHERE status='ok'"
    ).fetchone()[0] if has_plots else 0)

    total_with_osm = (cur.execute(
        "SELECT COUNT(DISTINCT object_id) FROM object_plots WHERE osm_name IS NOT NULL"
    ).fetchone()[0] if has_osm else 0)

    blocks = []
    for o in objs:
        # Декларации объекта с ключевыми показателями
        rows = cur.execute("""
            SELECT d.doc_date, d.decl_number,
                   MAX(CASE WHEN i.code='15.1.1' THEN i.value_num END) AS flats,
                   MAX(CASE WHEN i.code='15.1.2' THEN i.value_num END) AS nonres,
                   MAX(CASE WHEN i.code='15.1.2.1' THEN i.value_num END) AS parking,
                   SUM(CASE WHEN i.code LIKE '19.7.1.1.1.%' THEN i.value_num END) AS ddu_flats,
                   SUM(CASE WHEN i.code LIKE '19.7.2.1.1.%' THEN i.value_num END) AS ddu_m2,
                   SUM(CASE WHEN i.code LIKE '19.7.3.1.1.%' THEN i.value_num END) AS ddu_rub
            FROM documents d
            LEFT JOIN declaration_items i ON i.document_id = d.id
            WHERE d.object_id = ? AND d.status = 'parsed'
            GROUP BY d.id
            ORDER BY d.doc_date DESC
        """, (o["id"],)).fetchall()

        points = [(r["doc_date"], r["ddu_flats"]) for r in rows
                  if r["doc_date"] and r["ddu_flats"]]
        points.sort()

        table_rows = "".join(
            "<tr>"
            f"<td>{ru_date(r['doc_date'])}</td>"
            f"<td>{escape(str(r['decl_number'] or '—'))}</td>"
            f"<td>{fmt(r['flats'])}</td>"
            f"<td>{fmt(r['nonres'])}</td>"
            f"<td>{fmt(r['parking'])}</td>"
            f"<td>{fmt(r['ddu_flats'])}</td>"
            f"<td>{fmt(r['ddu_m2'], 1)}</td>"
            f"<td>{fmt(r['ddu_rub'])}</td>"
            "</tr>"
            for r in rows
        )

        name = o["name"] or o["id"]
        address = o["geo_address"] or o["address"] or "адрес не указан"

        # ---- участки: кадастровый номер + статус + название из OSM ----
        if has_plots:
            select_cols = ["cadastral", "status"]
            if has_osm:
                select_cols.append("osm_name")
            if has_osm_type:
                select_cols.append("osm_type")
            plot_rows = cur.execute(
                f"SELECT {', '.join(select_cols)} FROM object_plots "
                f"WHERE object_id = ? ORDER BY cadastral",
                (o["id"],)).fetchall()
        else:
            plot_rows = []

        # Собираем кадастровые бейджи
        if plot_rows:
            parts = []
            for pr in plot_rows:
                cad = pr["cadastral"]
                badge_class, badge_text = plot_badge(pr["status"])
                parts.append(
                    f'<a href="{nspd_link(cad)}" target="_blank" rel="noopener">{escape(cad)}</a> '
                    f'<span class="badge badge-{badge_class}">{badge_text}</span>'
                )
            cadastral_html = " · участок: " + " · ".join(parts)
        else:
            cadastral_html = ' · участок: <span class="muted">не найден в PDF</span>'

        # Название из OSM (первое непустое по участкам)
        osm_name = None
        osm_type = None
        for pr in plot_rows:
            if has_osm and pr["osm_name"]:
                osm_name = pr["osm_name"]
                if has_osm_type:
                    osm_type = pr["osm_type"]
                break

        osm_html = ""
        if osm_name:
            osm_html = (f' · <span class="osm-name">ЖК:</span> '
                        f'<b>{escape(osm_name)}</b>{osm_badge(osm_type)}')

        # Координаты и ссылка на OSM
        geo_html = ""
        if o["lat"] is not None:
            src = {"nspd_plot": "центр участка по кадастровому номеру",
                   "nominatim": "по адресу, приблизительно",
                   "manual": "вручную"}.get(o["geo_source"], o["geo_source"] or "")
            geo_html = (f' · <a href="https://www.openstreetmap.org/?mlat={o["lat"]}&mlon={o["lon"]}'
                        f'#map=17/{o["lat"]}/{o["lon"]}" target="_blank" rel="noopener">на карте</a> '
                        f'({o["lat"]:.5f}, {o["lon"]:.5f}; {src})')

        # Заголовок: если есть osm_name - он в h2 рядом с официальным name
        title_html = escape(name)
        if osm_name and osm_name not in name:
            title_html += f' <span class="h2-osm">· {escape(osm_name)}</span>'

        blocks.append(f"""
        <section>
            <h2>{title_html}</h2>
            <p class="meta">
                {escape(address)}{geo_html}{cadastral_html}{osm_html} · id: {escape(str(o['id']))} ·
                деклараций: {o['n']} ({ru_date(o['d0'])} — {ru_date(o['d1'])})
            </p>
            {chart(points)}
            <table>
                <thead><tr>
                    <th>Дата</th><th>№</th>
                    <th>Квартир<br><small>(15.1.1)</small></th>
                    <th>Нежилых<br><small>(15.1.2)</small></th>
                    <th>Паркинг<br><small>(15.1.2.1)</small></th>
                    <th>ДДУ кв., шт.<br><small>(19.7.1)</small></th>
                    <th>ДДУ кв., м²<br><small>(19.7.2)</small></th>
                    <th>ДДУ кв., руб.<br><small>(19.7.3)</small></th>
                </tr></thead>
                <tbody>{table_rows}</tbody>
            </table>
        </section>
        """)

    if not blocks:
        blocks.append("<p>В базе нет деклараций. Загрузите PDF через <code>python crawler.py ingest ...</code></p>")

    html = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>Сводка по новостройкам</title>
<style>
body {{ font-family: Segoe UI, Arial, sans-serif; background: #f5f7fa; margin: 0; color: #1a202c; }}
main {{ max-width: 1150px; margin: 0 auto; padding: 24px; }}
h1 {{ margin: 0 0 4px; }}
.sub {{ color: #4a5568; margin-bottom: 20px; }}
.cards {{ display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 24px; }}
.card {{ background: #fff; border-radius: 10px; padding: 14px 22px; box-shadow: 0 1px 3px #0002; min-width: 160px; }}
.card b {{ display: block; font-size: 26px; color: #2b6cb0; }}
.card span {{ color: #4a5568; font-size: 13px; }}
section {{ background: #fff; border-radius: 10px; padding: 18px 22px; margin-bottom: 20px; box-shadow: 0 1px 3px #0002; }}
h2 {{ margin: 0 0 4px; font-size: 19px; }}
h2 .h2-osm {{ color: #4a5568; font-weight: 400; }}
.meta {{ color: #4a5568; font-size: 13px; margin: 0 0 12px; }}
.cap {{ font-size: 12px; color: #4a5568; margin-bottom: 4px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; margin-top: 10px; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid #e2e8f0; text-align: right; white-space: nowrap; }}
th {{ background: #edf2f7; font-weight: 600; }}
th small {{ color: #718096; font-weight: 400; }}
td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) {{ text-align: left; }}
a {{ color: #2b6cb0; }}
code {{ background: #edf2f7; padding: 2px 6px; border-radius: 4px; }}
.muted {{ color: #a0aec0; }}
.badge {{ font-size: 11px; padding: 1px 6px; border-radius: 4px; }}
.badge-ok {{ background: #c6f6d5; color: #22543d; }}
.badge-warn {{ background: #fefcbf; color: #744210; }}
.badge-err {{ background: #fed7d7; color: #742a2a; }}
.badge-muted {{ background: #edf2f7; color: #4a5568; }}
.osm-name {{ color: #4a5568; }}
.osm-type {{ font-size: 11px; color: #718096; font-style: italic; }}
</style></head><body><main>
<h1>Сводка по новостройкам</h1>
<div class="sub">Данные из проектных деклараций (наш.дом.рф)</div>
<div class="cards">
    <div class="card"><b>{len(objs)}</b><span>объектов (ЖК)</span></div>
    <div class="card"><b>{total_docs}</b><span>деклараций разобрано</span></div>
    <div class="card"><b>{fmt(total_items)}</b><span>значений в базе</span></div>
    <div class="card"><b>{total_with_plot}</b><span>объектов с участком в НСПД</span></div>
    <div class="card"><b>{total_with_osm}</b><span>объектов с названием в OSM</span></div>
    <div class="card"><b>{ru_date(last_date)}</b><span>самая свежая декларация</span></div>
</div>
{''.join(blocks)}
</main></body></html>"""

    OUT_PATH.write_text(html, encoding="utf-8")
    print(f"Отчет сохранен: {OUT_PATH}")


if __name__ == "__main__":
    build_report()
