# backend/models.py
from datetime import date
from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Numeric, String, Integer, UniqueConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.ext.asyncio import AsyncAttrs

class Base(AsyncAttrs, DeclarativeBase):
    pass

class Object(Base):
    __tablename__ = "objects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False) # objId из API Дом.РФ
    
    # Нормализованное красивое название (вычисляется при вставке)
    name: Mapped[str | None] = mapped_column(String(255))
    
    # Адрес для выдачи на фронт (лучший из доступных: НСПД -> API -> OSM -> PDF)
    address: Mapped[str | None] = mapped_column(String(500))
    address_source: Mapped[str | None] = mapped_column(String(50)) # 'nspd', 'api', 'osm', 'pdf'
    
    # Координаты (строго из API Дом.РФ)
    lat: Mapped[float | None] = mapped_column(Numeric(9, 6))
    lon: Mapped[float | None] = mapped_column(Numeric(9, 6))
    
    # Статус и сроки
    site_status: Mapped[str | None] = mapped_column(String(100)) # "Сдан", "Строится" и т.д.
    ready_date: Mapped[date | None] = mapped_column(Date) # objReady100PercDt
    
    # Медиа
    miniature_url: Mapped[str | None] = mapped_column(String(1000)) # Оригинальный URL с Дом.РФ

    # Связи
    documents: Mapped[list["Document"]] = relationship(back_populates="obj", cascade="all, delete-orphan")
    plots: Mapped[list["Plot"]] = relationship(back_populates="obj", cascade="all, delete-orphan")
    lot_sets: Mapped[list["LotSet"]] = relationship(back_populates="obj", cascade="all, delete-orphan")


class Plot(Base):
    __tablename__ = "plots"
    # Таблица для хранения кадастровых номеров и их координат из НСПД
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    object_id: Mapped[int] = mapped_column(ForeignKey("objects.id", ondelete="CASCADE"))
    cadastral_number: Mapped[str] = mapped_column(String(50), index=True)
    nspd_address: Mapped[str | None] = mapped_column(String(500)) # Фактический адрес от Росреестра

    obj: Mapped["Object"] = relationship(back_populates="plots")


class LotSet(Base):
    __tablename__ = "lot_sets"
    # Защита от раздувания БД: один и тот же набор квартир хранится 1 раз для объекта
    __table_args__ = (
        UniqueConstraint("object_id", "hash", name="uq_object_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    object_id: Mapped[int] = mapped_column(ForeignKey("objects.id", ondelete="CASCADE"))
    hash: Mapped[str] = mapped_column(String(32), index=True) # MD5 состава квартир (п.15.2)

    obj: Mapped["Object"] = relationship(back_populates="lot_sets")
    lots: Mapped[list["Lot"]] = relationship(back_populates="lot_set", cascade="all, delete-orphan")
    documents: Mapped[list["Document"]] = relationship(back_populates="lot_set")


class Lot(Base):
    __tablename__ = "lots"
    # Для аналитики комнатности нам нужны только площадь и кол-во комнат
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    lot_set_id: Mapped[int] = mapped_column(ForeignKey("lot_sets.id", ondelete="CASCADE"), index=True)
    room_count: Mapped[int] = mapped_column(Integer)
    area: Mapped[float] = mapped_column(Numeric(10, 2))

    lot_set: Mapped["LotSet"] = relationship(back_populates="lots")


class Document(Base):
    __tablename__ = "documents"
    # Индекс для быстрого оконного расчета динамики по датам
    __table_args__ = (
        Index("ix_documents_obj_date", "object_id", "decl_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    object_id: Mapped[int] = mapped_column(ForeignKey("objects.id", ondelete="CASCADE"))
    
    decl_number: Mapped[str | None] = mapped_column(String(100))
    decl_date: Mapped[date | None] = mapped_column(Date) # Дата конкретной версии PDF
    
    file_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    
    lot_set_id: Mapped[int | None] = mapped_column(ForeignKey("lot_sets.id", ondelete="SET NULL"))
    
    has_sales_data: Mapped[bool] = mapped_column(Boolean, default=True) # False для старых деклараций 2018г
    is_valid_for_analytics: Mapped[bool] = mapped_column(Boolean, default=True) # False при расторжениях

    obj: Mapped["Object"] = relationship(back_populates="documents")
    lot_set: Mapped["LotSet"] = relationship(back_populates="documents")
    sales: Mapped["Sales197"] = relationship(back_populates="document", uselist=False, cascade="all, delete-orphan")


class Sales197(Base):
    __tablename__ = "sales_19_7"
    # Накопительные итоги из раздела 19.7 PDF. PK=FK (Связь 1 к 1 с Document)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    
    residential_ddu_count: Mapped[int] = mapped_column(Integer, default=0)
    residential_area: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    residential_price: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    
    commercial_ddu_count: Mapped[int] = mapped_column(Integer, default=0)
    commercial_area: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    commercial_price: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    
    parking_ddu_count: Mapped[int] = mapped_column(Integer, default=0)
    parking_area: Mapped[float] = mapped_column(Numeric(15, 2), default=0)
    parking_price: Mapped[float] = mapped_column(Numeric(20, 2), default=0)

    document: Mapped["Document"] = relationship(back_populates="sales")