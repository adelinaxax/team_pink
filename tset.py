# tset.py
import asyncio
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from backend.database import _get_session_factory
from backend.models import Document, Sales197, LotSet, Lot, Object

async def verify():
    session_factory = _get_session_factory()
    async with session_factory() as session:
        docs = (await session.scalars(select(Document))).all()
        print(f"Всего документов в базе: {len(docs)}")
        for d in docs:
            obj = await session.get(Object, d.object_id)
            print(f"---")
            print(f"Файл: {d.file_name}")
            print(f"Объект: {obj.name} (ID: {d.object_id})")
            print(f"Дата декларации: {d.decl_date}")
            print(f"Есть данные о продажах (п. 19.7): {d.has_sales_data}")
            
            if d.has_sales_data:
                sales = await session.scalar(select(Sales197).where(Sales197.document_id == d.id))
                if sales:
                    print(f"  -> ДДУ (жилье): {sales.residential_ddu_count} шт.")
                    print(f"  -> Площадь (жилье): {sales.residential_area} м²")
                    print(f"  -> Сумма (жилье): {sales.residential_price} руб.")
            
            if d.lot_set_id:
                stmt = select(LotSet).where(LotSet.id == d.lot_set_id).options(selectinload(LotSet.lots))
                ls = await session.scalar(stmt)
                if ls:
                    print(f"  -> Уникальный набор лотов (LotSet ID: {d.lot_set_id}), всего квартир в таблице: {len(ls.lots)}")

if __name__ == "__main__":
    asyncio.run(verify(), loop_factory=asyncio.SelectorEventLoop)