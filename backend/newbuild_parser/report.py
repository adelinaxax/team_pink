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


def build_report():
    if not DB_PATH.exists():
        print(f"База не найдена: {DB_PATH}")
        return
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    # Все объекты, у которых есть декларации
    objs = cur.execute("""
        SELECT o.id, o.name, o.address,
               COUNT(d.id) AS n,
               MIN(d.doc_date) AS d0,
               MAX(d.doc_date) AS d1
        FROM objects o
        JOIN documents d ON d.object_id = o.id AND d.status = 'parsed'
        GROUP BY o.id
        ORDER BY o.name
    """).fetchall()

    total_docs = cur.execute("SELECT COUNT(*) FROM documents WHERE status='parsed'").fetchone()[0]
    total_items = cur.execute("SELECT COUNT(*) FROM declaration_items").fetchone()[0]
    last_date = cur.execute("SELECT MAX(doc_date) FROM documents").fetchone()[0]

    blocks = []
    for o in objs:
        # Все декларации объекта с ключевыми показателями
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

        # Точки для графика (только там где есть и дата и число ДДУ)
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
        blocks.append(f"""
        <section>
            <h2>{escape(name)}</h2>
            <p class="meta">
                {escape(o['address'] or 'адрес не указан')} · id: {escape(str(o['id']))} ·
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
.meta {{ color: #4a5568; font-size: 13px; margin: 0 0 12px; }}
.cap {{ font-size: 12px; color: #4a5568; margin-bottom: 4px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; margin-top: 10px; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid #e2e8f0; text-align: right; white-space: nowrap; }}
th {{ background: #edf2f7; font-weight: 600; }}
th small {{ color: #718096; font-weight: 400; }}
td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) {{ text-align: left; }}
code {{ background: #edf2f7; padding: 2px 6px; border-radius: 4px; }}
</style></head><body><main>
<h1>Сводка по новостройкам</h1>
<div class="sub">Данные из проектных деклараций (наш.дом.рф)</div>
<div class="cards">
    <div class="card"><b>{len(objs)}</b><span>объектов (ЖК)</span></div>
    <div class="card"><b>{total_docs}</b><span>деклараций разобрано</span></div>
    <div class="card"><b>{fmt(total_items)}</b><span>значений в базе</span></div>
    <div class="card"><b>{ru_date(last_date)}</b><span>самая свежая декларация</span></div>
</div>
{''.join(blocks)}
</main></body></html>"""

    OUT_PATH.write_text(html, encoding="utf-8")
    print(f"Отчет сохранен: {OUT_PATH}")


if __name__ == "__main__":
    build_report()
