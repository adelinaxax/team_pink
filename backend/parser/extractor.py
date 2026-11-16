# backend/parser/extractor.py
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pdfplumber
import pymupdf as fitz

FIRST_PLACEMENT_RE = re.compile(
    r"(?i)(?:Дат[аы][\s\S]{0,40}?)?первичн\w*[\s\S]{0,40}?размещени\w*[\s\S]{0,30}?\d{1,2}\.\d{1,2}\.\d{4}"
)

def clean_float(value: str) -> float:
    if not value: return 0.0
    cleaned = re.sub(r'[^\d.,-]', '', str(value).replace(',', '.'))
    try:
        return float(Decimal(cleaned))
    except InvalidOperation:
        return 0.0

def extract_meta(pdf_path: str) -> dict:
    meta = {"number": None, "date": None}
    with fitz.open(pdf_path) as doc:
        text = doc[0].get_text("text")
        text_clean = FIRST_PLACEMENT_RE.sub(" ", text)
        
        m_num = re.search(r"№\s*([^\s]+)", text_clean)
        if m_num: meta["number"] = m_num.group(1)
            
        m_date = re.search(r"(?:от|на|по\s+состоянию\s+на)[\s\S]{0,40}?(\d{1,2}\.\d{1,2}\.\d{4})", text_clean, re.I)
        if m_date:
            try:
                meta["date"] = datetime.strptime(m_date.group(1), "%d.%m.%Y").date()
            except ValueError:
                pass
    return meta

def extract_tables(pdf_path: str) -> dict:
    lots = []
    sales = {
        "res_ddu": 0, "res_area": 0.0, "res_price": 0.0,
        "com_ddu": 0, "com_area": 0.0, "com_price": 0.0,
        "park_ddu": 0, "park_area": 0.0, "park_price": 0.0,
    }
    
    in_15_2 = False
    has_19_7 = False
    area_idx, room_idx = None, None
    
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            
            if "15.2 О характеристиках" in text: in_15_2 = True
            if "15.3 О характеристиках нежилых" in text or "16 О составе общего" in text: in_15_2 = False
            if "19.7 О количестве заключенных" in text: has_19_7 = True

            tables = page.extract_tables()
            for table in tables:
                if not table: continue
                
                if in_15_2:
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
                                
                if has_19_7:
                    for row in table:
                        row_texts = [str(c).strip() for c in row if c]
                        if len(row_texts) < 2: continue
                        code = row_texts[0]
                        try:
                            val = float(re.sub(r'[^\d.,]', '', row_texts[-1].replace(',', '.')))
                        except ValueError:
                            val = 0.0
                            
                        if code.startswith("19.7.1.1.1."): sales["res_ddu"] += int(val)
                        elif code.startswith("19.7.1.1.2."): sales["com_ddu"] += int(val)
                        elif code.startswith("19.7.1.1.3."): sales["park_ddu"] += int(val)
                        elif code.startswith("19.7.2.1.1."): sales["res_area"] += val
                        elif code.startswith("19.7.2.1.2."): sales["com_area"] += val
                        elif code.startswith("19.7.2.1.3."): sales["park_area"] += val
                        elif code.startswith("19.7.3.1.1."): sales["res_price"] += val
                        elif code.startswith("19.7.3.1.2."): sales["com_price"] += val
                        elif code.startswith("19.7.3.1.3."): sales["park_price"] += val

    return {"lots": lots, "sales": sales if has_19_7 else None, "has_sales_data": has_19_7}