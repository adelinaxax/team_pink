# backend/utils/cleaners.py
import re


def normalize_object_name(raw_name: str | None) -> str | None:
    if not raw_name or not raw_name.strip():
        return None

    name = raw_name.strip()

    brackets_match = re.search(r'\((ЖК.*?)\)', name)
    if brackets_match:
        name = brackets_match.group(1).split(',')[0]
    else:
        name = name.split(',')[0]

    name = re.sub(r'\s+', ' ', name).strip()

    name = re.sub(r'(?i)^жилой\s+комплекс\b', 'ЖК', name)
    name = re.sub(r'(?i)^жилой\s+дом\b', 'ЖД', name)

    name = re.sub(r"(?:''|[\"«»“”„‟‹›])+", '"', name)
    name = re.sub(r'"\s*([^\s"«»](?:[^"«»]*[^\s"«»])?)\s*"', r'«\1»', name)
    name = re.sub(r'"\s*([^\s"«»][^"«»]*)$', r'«\1»', name)
    name = name.replace('"', '')
    name = re.sub(r'\b(ЖК|ЖД)(?=«)', r'\1 ', name)

    name = re.sub(r'(«[^»]+»[^()]*)\s*\([^)]*«[^»]+»[^)]*\)', r'\1', name)
    name = re.sub(r'((?:(?:ЖК|ЖД)\s+)?«[^»]+»)(?:\s+\1)+', r'\1', name, flags=re.IGNORECASE)
    name = re.sub(r'^(.+?)(?:\s+\1)+$', r'\1', name, flags=re.IGNORECASE)

    def title_case_match(m):
        word = m.group(1)
        if re.match(r'^[А-ЯЁ\s\-]+$', word):
            return f"«{word.title()}»"
        return f"«{word}»"

    name = re.sub(r'«([^»]+)»', title_case_match, name)

    name = re.sub(r'\s+', ' ', name).strip()

    return name or None


def pick_best_address(
    nspd_addr: str | None,
    api_addr: str | None,
    osm_addr: str | None,
) -> tuple[str | None, str | None]:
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