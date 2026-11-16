# backend/parser/loader.py
import asyncio
import hashlib
import re
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.database import _get_session_factory
# ВАЖНО: Добавлен Object в импорты!
from backend.models import Document, LotSet, Lot, Sales197, Object
from backend.utils.hashing import generate_lot_set_hash
from backend.parser.extractor import extract_meta, extract_tables

PDF_DIR = Path("data/pdf_files")

async def process_pdf(pdf_path: Path, session: AsyncSession):
    obj_match = re.search(r"obj(\d+)", pdf_path.name)
    if not obj_match: return
    object_id = int(obj_match.group(1))

    try:
        with open(pdf_path, "rb") as f:
            file_hash = hashlib.sha256(f.read()).hexdigest()
            
        doc_exists = await session.scalar(select(Document).where(Document.sha256 == file_hash))
        if doc_exists: return

        meta = extract_meta(str(pdf_path))
        data = extract_tables(str(pdf_path))
        
        if not meta["date"]: 
            print(f"[ОШИБКА] Не найдена дата: {pdf_path.name}")
            return

        obj = await session.get(Object, object_id)
        if not obj:
            print(f"[*] Создаю отсутствующий объект {object_id} из данных PDF")
            new_obj = Object(
                id=object_id,
                address=meta.get("address") or f"Неизвестный адрес (Извлечено из PDF {object_id})",
                address_source="pdf"
            )
            session.add(new_obj)
            await session.flush() # Фиксируем объект, чтобы к нему привязался документ
            
            # Запись в лог-файл
            with open("data/new_objects_from_pdf.log", "a", encoding="utf-8") as log_f:
                log_f.write(f"Новый объект ID: {object_id} | Файл: {pdf_path.name} | Адрес: {new_obj.address}\n")
        # =====================================================================

        lot_set_id = None
        if data["lots"]:
            lots_hash = generate_lot_set_hash(data["lots"])
            ls_record = await session.scalar(
                select(LotSet).where(LotSet.object_id == object_id, LotSet.hash == lots_hash)
            )
            
            if ls_record:
                lot_set_id = ls_record.id
            else:
                new_ls = LotSet(object_id=object_id, hash=lots_hash)
                session.add(new_ls)
                await session.flush()
                lot_set_id = new_ls.id
                session.add_all([
                    Lot(lot_set_id=lot_set_id, room_count=l["room_count"], area=l["area"]) 
                    for l in data["lots"]
                ])

        doc = Document(
            object_id=object_id, decl_number=meta["number"], decl_date=meta["date"],
            file_name=pdf_path.name, sha256=file_hash, lot_set_id=lot_set_id,
            has_sales_data=data["has_sales_data"], is_valid_for_analytics=True
        )
        session.add(doc)
        await session.flush()

        if data["has_sales_data"] and data["sales"]:
            s = data["sales"]
            session.add(Sales197(
                document_id=doc.id, 
                residential_ddu_count=s["res_ddu"], residential_area=s["res_area"], residential_price=s["res_price"],
                commercial_ddu_count=s["com_ddu"], commercial_area=s["com_area"], commercial_price=s["com_price"],
                parking_ddu_count=s["park_ddu"], parking_area=s["park_area"], parking_price=s["park_price"]
            ))
            
        await session.commit()
        print(f"[УСПЕХ] Загружено: {pdf_path.name}")
        
    except Exception as exc:
        # Откат транзакции при ошибке
        await session.rollback()
        print(f"[КРИТ. ОШИБКА] Сбой файла {pdf_path.name}: {exc}")

async def run_loader():
    session_factory = _get_session_factory()
    async with session_factory() as session:
        if not PDF_DIR.exists():
            print(f"Папка {PDF_DIR} не найдена.")
            return
        for pdf_file in PDF_DIR.glob("*.pdf"):
            await process_pdf(pdf_file, session)

if __name__ == "__main__":
    asyncio.run(
        run_loader(),
        loop_factory=asyncio.SelectorEventLoop
    )