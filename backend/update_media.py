import asyncio
import urllib.request
import urllib.parse
import urllib.error
import json
from sqlalchemy import select
from backend.database import _get_session_factory
from backend.models import Object

DOMRF_HOST = "xn--80az8a.xn--d1aqf.xn--p1ai"
BASE_URL = f"https://{DOMRF_HOST}"
COMPARE_PATH = "/сервисы/api/kn/compare"

class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None

async def update_media():
    session_factory = _get_session_factory()
    
    # 1. Сначала просто забираем список ID в память и сразу закрываем сессию
    async with session_factory() as session:
        result = await session.execute(select(Object.id).where(Object.miniature_url.is_(None)))
        object_ids = result.scalars().all()

    if not object_ids:
        print("У всех объектов в базе уже есть картинки!")
        return

    print(f"Начинаем загрузку картинок для {len(object_ids)} объектов...\n")
    
    opener = urllib.request.build_opener(NoRedirectHandler())
    success_count = 0

    # 2. Крутим цикл и для каждого объекта открываем свою короткую сессию
    for i, obj_id in enumerate(object_ids, 1):
        query = urllib.parse.urlencode({"objectId": str(obj_id)})
        path = urllib.parse.quote(COMPARE_PATH, safe="/")
        url = f"{BASE_URL}{path}?{query}"
        
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "team_pink-domrf-diagnostic/1.0",
                "Accept": "application/json",
            }
        )

        try:
            response = await asyncio.to_thread(opener.open, request, timeout=20)
            data = json.loads(response.read().decode("utf-8"))
            
            payload = data.get("data", data)
            if isinstance(payload, list) and payload:
                payload = payload[0]
                
            miniature_url = payload.get("objMiniatureUrl")

            if miniature_url:
                resolved_url = urllib.parse.urljoin(BASE_URL, miniature_url)
                
                async with session_factory() as single_session:
                    obj = await single_session.get(Object, obj_id)
                    if obj:
                        obj.miniature_url = resolved_url
                        await single_session.commit()
                        
                success_count += 1
                print(f"[{i}/{len(object_ids)}] [УСПЕХ] ID {obj_id} сохранен")
            else:
                print(f"[{i}/{len(object_ids)}] [ПУСТО] ID {obj_id}")

        except urllib.error.HTTPError as e:
            print(f"[{i}/{len(object_ids)}] [HTTP {e.code}] ID {obj_id}: {e.reason}")
            if e.code in (403, 429):
                print("\n[БЛОКИРОВКА] Дом.РФ закрыл доступ.")
                break
        except Exception as e:
            print(f"[{i}/{len(object_ids)}] [ОШИБКА] ID {obj_id}: {str(e)}")

        await asyncio.sleep(1.0)

    print(f"\nГотово! Успешно обновлено записей: {success_count}.")

if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(update_media())