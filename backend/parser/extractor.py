# backend/parser/extractor.py
import re
from datetime import datetime
from typing import NamedTuple
import pymupdf as fitz
import pdfplumber

# =====================================================================
# 1. ИЗВЛЕЧЕНИЕ МЕТАДАННЫХ (Даты и Адреса)
# =====================================================================
FIRST_PLACEMENT_RE = re.compile(
    r"(?:Дат[аы][\s\S]{0,40}?)?первичн\w*[\s\S]{0,40}?размещени\w*[\s\S]{0,30}?\d{1,2}\.\d{1,2}\.\d{4}",
    re.I,
)

def _strip_first_placement(text: str) -> str:
    return FIRST_PLACEMENT_RE.sub(" ", text)

def parse_date(value) -> str | None:
    if not value: return None
    s = str(value)[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try: return datetime.strptime(s, fmt).date().isoformat()
        except ValueError: pass
    return None

def _find_decl_date(text: str) -> str | None:
    m = re.search(r"№\s*[^\s]+\s+(?:от|на|по\s+состоянию\s+на)\s+(\d{1,2}\.\d{1,2}\.\d{4})", text, re.I)
    if m: return m.group(1)
    m = re.search(r"Дат[аы][\s\S]{0,40}?(?:подачи|декларации)[\s\S]{0,40}?(\d{1,2}\.\d{1,2}\.\d{4})", text, re.I)
    if m: return m.group(1)
    m = re.search(r"деклараци[\s\S]{0,80}?(\d{1,2}\.\d{1,2}\.\d{4})", text, re.I)
    if m: return m.group(1)
    m_num = re.search(r"№\s*[0-9][\w\-/]+", text)
    if m_num:
        around = text[m_num.start(): m_num.start() + 200]
        m_date = re.search(r"(\d{1,2}\.\d{1,2}\.\d{4})", around)
        if m_date: return m_date.group(1)
    return None

def extract_meta(pdf_path: str) -> dict:
    meta = {"number": None, "date": None, "address": None}
    with fitz.open(pdf_path) as doc:
        text = doc[0].get_text("text")
        text_clean = _strip_first_placement(text.replace("\u00ad", ""))

        m_num = re.search(r"№\s*([^\s]+)", text_clean)
        if m_num: meta["number"] = m_num.group(1)

        raw_date = _find_decl_date(text_clean)
        if raw_date:
            parsed = parse_date(raw_date)
            if parsed: meta["date"] = datetime.strptime(parsed, "%Y-%m-%d").date()

        m_addr = re.search(r"по адресу:\s*(.+?)(?:\s+Дата первичного|(?=\n))", text_clean, re.I)
        if m_addr:
            meta["address"] = m_addr.group(1).strip()[:500]
    return meta


# =====================================================================
# 2. КООРДИНАТНЫЙ ПАРСЕР (Только для финансов - Раздел 19.7)
# =====================================================================
CODE_WORD = re.compile(r"^[1-9]\d?(?:\.\d{1,2}){1,6}$")
VALUE_RE = re.compile(r"^(-?\d[\d ]*(?:[.,]\d+)?)\s*(?:кв\.?\s?м\.?|м2|м²|руб(?:\.|лей|ля)?|шт\.?|%)?$", re.I)
TARGET_PREFIXES = ("19.7",)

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
    out = []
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
    rows = []
    for w in sorted(words, key=lambda w: (w.y, w.x0)):
        if rows and abs(rows[-1][0] - w.y) <= 3.0:
            rows[-1][1].append(w)
        else:
            rows.append((w.y, [w]))
    return [(y, sorted(ws, key=lambda w: w.x0)) for y, ws in rows]

class Parser:
    def __init__(self, max_dx: float = 0.30):
        self.max_dx = max_dx
        self.items = []
        self.counters = {}
        self.pending = None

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


# =====================================================================
# 3. ОСНОВНАЯ ФУНКЦИЯ (Сборка 15.2 и 19.7)
# =====================================================================
def extract_tables(pdf_path: str) -> dict:
    lots = []
    sales = {
        "res_ddu": 0, "res_area": 0.0, "res_price": 0.0,
        "com_ddu": 0, "com_area": 0.0, "com_price": 0.0,
        "park_ddu": 0, "park_area": 0.0, "park_price": 0.0,
    }
    has_19_7 = False
    
    # --- ЭТАП 1: Парсинг финансов (Координатный движок) ---
    p = Parser()
    with fitz.open(pdf_path) as doc:
        for page in doc:
            words = [W(t, x0, x1, (y0 + y1) / 2) for x0, y0, x1, y1, t, *_ in page.get_text("words")]
            p.add_page(words, page.rect.width or 1.0)
            
    for item in p.items:
        code = item["code"]
        val = item["value_num"] or 0.0
        
        if code.startswith("19.7"):
            has_19_7 = True
            # Используем startswith для захвата 19.7.1.1.1.1 и подобных кодов
            if code.startswith("19.7.1.1.1"): sales["res_ddu"] += int(val)
            elif code.startswith("19.7.1.1.2"): sales["com_ddu"] += int(val)
            elif code.startswith("19.7.1.1.3"): sales["park_ddu"] += int(val)
            elif code.startswith("19.7.2.1.1"): sales["res_area"] += val
            elif code.startswith("19.7.2.1.2"): sales["com_area"] += val
            elif code.startswith("19.7.2.1.3"): sales["park_area"] += val
            elif code.startswith("19.7.3.1.1"): sales["res_price"] += val
            elif code.startswith("19.7.3.1.2"): sales["com_price"] += val
            elif code.startswith("19.7.3.1.3"): sales["park_price"] += val

    # --- ЭТАП 2: Парсинг квартирографии (pdfplumber со стратегией текста) ---
    in_15_2 = False
    area_idx, room_idx = None, None
    
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            
            # Детектор начала 15.2 и конца (15.3 или 16)
            if re.search(r"15\.2\.?\s*[ОO]", text, re.IGNORECASE): in_15_2 = True
            if re.search(r"(?:15\.3|16)\.?\s*[ОO]", text, re.IGNORECASE): in_15_2 = False
            
            if not in_15_2:
                continue
                
            # Парсим "невидимые" таблицы с помощью выравнивания текста
            tables = page.extract_tables({
                "vertical_strategy": "text", 
                "horizontal_strategy": "text"
            })
            
            for table in tables:
                if not table: continue
                
                header = [str(c).lower().replace('\n', ' ') for c in table[0] if c]
                if any("площадь" in h for h in header):
                    try:
                        area_idx = next(i for i, h in enumerate(header) if "общая" in h and "площадь" in h)
                        room_idx = next(i for i, h in enumerate(header) if "комнат" in h)
                    except StopIteration:
                        area_idx, room_idx = 4, 5
                    table = table[1:]
                    
                for row in table:
                    if area_idx is not None and len(row) > max(area_idx, room_idx) and str(row[0]).strip().isdigit():
                        try:
                            area = float(re.sub(r'[^\d.,]', '', str(row[area_idx]).replace(',', '.')))
                            rooms = int(re.sub(r'[^\d]', '', str(row[room_idx])))
                            if area > 0: 
                                lots.append({"room_count": rooms, "area": area})
                        except ValueError:
                            continue

    return {"lots": lots, "sales": sales if has_19_7 else None, "has_sales_data": has_19_7}