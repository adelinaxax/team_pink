# backend/utils/cleaners.py
import re

def normalize_object_name(raw_name: str | None) -> str | None:
    """
    Очищает название от мусора, капслока и дублирований, приводя к формату:
    ЖК «Название» или Жилой дом «Название».
    """
    if not raw_name:
        return None
        
    name = raw_name.strip()
    
    # 1. Убираем адские дублирования (как в объекте 1555: ЖК Грин, ЖК Грин, ЖК Грин...)
    # Оставляем только то, что в скобках, если оно там есть
    brackets_match = re.search(r'\((ЖК.*?)\)', name)
    if brackets_match:
        name = brackets_match.group(1).split(',')[0] # Берем первое из списка в скобках
    else:
        name = name.split(',')[0] # Отрезаем перечисления
        
    # 2. Нормализуем приставки
    name = re.sub(r'(?i)^жилой\s+комплекс', 'ЖК', name)
    name = re.sub(r'(?i)^жилой\s+дом', 'ЖД', name)
    
    # 3. Приводим кавычки к единому виду («»)
    name = name.replace('"', '«').replace('”', '»').replace("''", '«')
    
    # Если кавычка открыта, но не закрыта (или наоборот), пытаемся починить
    if name.count('«') > name.count('»'):
        name += '»'
        
    # 4. Исправляем КАПСЛОК внутри кавычек, если это русское слово (ОСТРОВА -> Острова)
    def title_case_match(m):
        word = m.group(1)
        # Оставляем аббревиатуры английские (GREEN, XXI), русские капитализируем
        if re.match(r'^[А-ЯЁ\s\-]+$', word):
            return f"«{word.title()}»"
        return f"«{word}»"
        
    name = re.sub(r'«([^»]+)»', title_case_match, name)
    
    # 5. Очистка от пробелов
    name = re.sub(r'\s+', ' ', name).strip()
    
    return name

def pick_best_address(nspd_addr: str | None, api_addr: str | None, osm_addr: str | None) -> tuple[str | None, str | None]:
    """
    Каскадный выбор лучшего адреса по приоритету.
    Возвращает кортеж: (Выбранный_адрес, Источник).
    """
    if nspd_addr and "установлено относительно ориентира" not in nspd_addr.lower():
        return nspd_addr, "nspd"
        
    if api_addr:
        return api_addr, "domrf_api"
        
    if osm_addr:
        return osm_addr, "osm"
        
    return None, None