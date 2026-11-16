# backend/utils/hashing.py
import hashlib
import json

def generate_lot_set_hash(lots: list[dict]) -> str:
    """
    Генерирует MD5 хеш для набора квартир (п. 15.2).
    
    Ожидается список словарей вида: [{"room_count": 2, "area": 55.4}, ...]
    Сортировка гарантирует, что одинаковый состав квартир в разном порядке 
    даст одинаковый хеш.
    
    Это ключевой механизм для удержания БД в пределах 1 ГБ: 
    если в новой декларации не изменились площади или планировки (БТИ не вносило правок), 
    будет возвращен существующий хеш, и новые 500-1000 строк в БД записаны не будут.
    """
    if not lots:
        return hashlib.md5(b"empty").hexdigest()
        
    # Сортируем сначала по площади, затем по комнатности для жесткой детерминированности
    sorted_lots = sorted(lots, key=lambda x: (float(x["area"]), int(x["room_count"])))
    
    # Формируем компактную строку для хеширования (например: "1:35.5|2:55.4|...")
    compact_string = "|".join(f"{lot['room_count']}:{lot['area']}" for lot in sorted_lots)
    
    return hashlib.md5(compact_string.encode("utf-8")).hexdigest()