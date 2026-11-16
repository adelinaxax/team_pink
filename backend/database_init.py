# backend/database_init.py
import asyncio
import os
import selectors  # <--- Добавили импорт селектора
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import create_async_engine
from backend.models import Base

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

async def init_db():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL не найден в .env")
        
    if db_url.startswith("postgres://") or db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgres://", "postgresql+psycopg://", 1)
        db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)
        
    if "sslmode=require" not in db_url:
        db_url += "?sslmode=require" if "?" not in db_url else "&sslmode=require"

    engine = create_async_engine(db_url, echo=True)

    async with engine.begin() as conn:
        print("Создание таблиц...")
        # await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        
    await engine.dispose()
    print("Структура БД успешно создана в Neon.")

if __name__ == "__main__":
    asyncio.run(
        init_db(), 
        loop_factory=asyncio.SelectorEventLoop
    )