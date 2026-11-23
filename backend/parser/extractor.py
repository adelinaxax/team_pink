import math
import re
from datetime import datetime
from typing import NamedTuple
import pymupdf as fitz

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
    
    m_ecp = re.search(r"действителен:\s*с\s*(\d{1,2}\.\d{1,2}\.\d{4})", text, re.I)
    if m_ecp: return m_ecp.group(1)

    m_num = re.search(r"№\s*[0-9][\w\-/]+", text)
    if m_num:
        around = text[m_num.start(): m_num.start() + 200]
        m_date = re.search(r"(\d{1,2}\.\d{1,2}\.\d{4})", around)
        if m_date: return m_date.group(1)
        
    return None

def extract_meta(pdf_path: str) -> dict:
    meta = {"number": None, "date": None, "address": None}
    with fitz.open(pdf_path) as doc:
        text_first = doc[0].get_text("text")
        text_last = doc[-1].get_text("text") if len(doc) > 1 else ""
        text_full = text_first + "\n" + text_last
        
        text_clean = _strip_first_placement(text_full.replace("\u00ad", ""))

        m_num = re.search(r"№\s*([^\s]+)", text_clean)
        if m_num: meta["number"] = m_num.group(1)

        raw_date = _find_decl_date(text_clean)
        if raw_date:
            parsed = parse_date(raw_date)
            if parsed: meta["date"] = datetime.strptime(parsed, "%Y-%m-%d").date()

        if not meta["date"]:
            c_date = doc.metadata.get("creationDate")
            if c_date and c_date.startswith("D:"):
                try: meta["date"] = datetime.strptime(c_date[2:10], "%Y%m%d").date()
                except ValueError: pass

        m_addr = re.search(r"по адресу:\s*(.+?)(?:\s+Дата первичного|(?=\n))", text_clean, re.I)
        if m_addr:
            meta["address"] = m_addr.group(1).strip()[:500]
    return meta

# =====================================================================
# 2. КООРДИНАТНЫЙ ПАРСЕР
# =====================================================================
CODE_WORD = re.compile(r"^[1-9]\d?(?:\.\d{1,2}){1,6}$")
VALUE_RE = re.compile(r"^(-?\d[\d ]*(?:[.,]\d+)?)\s*(?:кв\.?\s?м\.?|м2|м²|руб(?:\.|лей|ля)?|шт\.?|%)?$", re.I)
TARGET_PREFIXES = ("19.7",)
STOP_PHRASES = (
    "о фактах внесения",
    "сведения об электронной подписи",
)
SECTION_20_PLUS_RE = re.compile(r"^1?2[0-6]\s+[А-ЯЁ]")
MAX_VALUE = 1e14

class W(NamedTuple):
    text: str; x0: float; x1: float; y: float

def clean(s: str) -> str:
    s = s.replace("\u00ad", "")
    return re.sub(r"\s+", " ", re.sub(r"[\u2010\u2011]\s*", "", s)).strip()

def to_num(s: str) -> float | None:
    m = VALUE_RE.match(s.replace("\u00a0", " ").strip())
    if not m:
        return None
    val = float(m.group(1).replace(" ", "").replace(",", "."))
    return val if math.isfinite(val) and abs(val) < MAX_VALUE else None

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
        self.stopped = False

    def add_page(self, words: list[W], width: float) -> None:
        if self.stopped:
            return
        words = split_glued([w for w in words if clean(w.text)])
        if not words:
            return
        min_x = min(w.x0 for w in words)
        codes = sorted(
            (w for w in words if CODE_WORD.match(w.text) and int(w.text.split(".")[0]) <= 25 and (w.x0 - min_x) / width <= self.max_dx),
            key=lambda w: (w.y, w.x0),
        )
        code_ids = {id(c) for c in codes}
        rows = group_rows([w for w in words if id(w) not in code_ids])

        stop_y = None
        for c in codes:
            if c.text == "24.1.1":
                stop_y = c.y - 3.0 if stop_y is None else min(stop_y, c.y - 3.0)
        for y, ws in rows:
            row_txt = clean(" ".join(w.text for w in ws)).lower()
            if any(phrase in row_txt for phrase in STOP_PHRASES):
                stop_y = y - 3.0 if stop_y is None else min(stop_y, y - 3.0)

        if stop_y is not None:
            codes = [c for c in codes if c.y < stop_y]
            rows = [(y, ws) for y, ws in rows if y < stop_y]

        if self.pending:
            item, col_x = self.pending
            limit = codes[0].y - 3.0 if codes else float("inf")
            for y, ws in rows:
                if y >= limit:
                    break
                if SECTION_20_PLUS_RE.match(clean(" ".join(w.text for w in ws))):
                    break
                txt = clean(" ".join(w.text for w in ws if w.x0 >= col_x))
                num = to_num(txt)
                if num is not None:
                    item["value_text"], item["value_num"] = txt, num
                    break
            self.pending = None

        for i, c in enumerate(codes):
            if not is_target(c.text):
                continue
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
            item = {
                "code": c.text,
                "seq": self.counters[c.text],
                "label": label,
                "value_text": value_text,
                "value_num": value_num,
                "raw_text": " | ".join(filter(None, label_rows + [value_text or ""]))[:2000],
            }
            self.items.append(item)
            if value_text is None and y_next is None and len(band) <= 12:
                self.pending = (item, col_x)

        if stop_y is not None:
            self.pending = None
            self.stopped = True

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
    in_15_2 = False
    
    p = Parser()
    with fitz.open(pdf_path) as doc:
        for page in doc:
            words = [W(t, x0, x1, (y0 + y1) / 2) for x0, y0, x1, y1, t, *_ in page.get_text("words")]
            
            row_groups = []
            for w in sorted(words, key=lambda w: (w.y, w.x0)):
                if row_groups and abs(row_groups[-1][0].y - w.y) <= 8.0:
                    row_groups[-1].append(w)
                else:
                    row_groups.append([w])
                    
            for ws in row_groups:
                line = " ".join(w.text for w in sorted(ws, key=lambda w: w.x0))
                
                if re.search(r"15\.2\.?\s*[ОO]", line, re.IGNORECASE):
                    in_15_2 = True
                elif re.search(r"(?:15\.3|16)\.?\s*[ОO]", line, re.IGNORECASE):
                    in_15_2 = False
                    
                if in_15_2:
                    parts = line.split()
                    if parts and parts[0].isdigit():
                        nums_str = re.findall(r"\d+(?:[\.,]\d+)?", line)
                        if not nums_str:
                            continue
                            
                        nums = [float(n.replace(',', '.')) for n in nums_str]
                        
                        if len(nums) >= 2:
                            if len(nums) >= 4:
                                area_m, rooms_m, living_m, height_m = nums[-4], nums[-3], nums[-2], nums[-1]
                                if rooms_m.is_integer() and 1 <= rooms_m <= 10 and area_m >= living_m and 2.0 <= height_m <= 6.0:
                                    lots.append({"room_count": int(rooms_m), "area": area_m})
                                    continue 
                            
                            area_o, rooms_o = nums[-2], nums[-1]
                            if rooms_o.is_integer() and 1 <= rooms_o <= 10 and area_o > 10.0:
                                if area_o > rooms_o: 
                                    lots.append({"room_count": int(rooms_o), "area": area_o})
                                    
            p.add_page(words, page.rect.width or 1.0)
            
    for item in p.items:
        code = item["code"]
        val = item["value_num"] or 0.0
        
        if code.startswith("19.7"):
            has_19_7 = True
            if code.startswith("19.7.1.1.1"): sales["res_ddu"] += int(val)
            elif code.startswith("19.7.1.1.2"): sales["com_ddu"] += int(val)
            elif code.startswith("19.7.1.1.3"): sales["park_ddu"] += int(val)
            elif code.startswith("19.7.2.1.1"): sales["res_area"] += val
            elif code.startswith("19.7.2.1.2"): sales["com_area"] += val
            elif code.startswith("19.7.2.1.3"): sales["park_area"] += val
            elif code.startswith("19.7.3.1.1"): sales["res_price"] += val
            elif code.startswith("19.7.3.1.2"): sales["com_price"] += val
            elif code.startswith("19.7.3.1.3"): sales["park_price"] += val

    for k in ("res_area", "res_price", "com_area", "com_price", "park_area", "park_price"):
        sales[k] = round(sales[k], 2)

    return {"lots": lots, "sales": sales if has_19_7 else None, "has_sales_data": has_19_7}