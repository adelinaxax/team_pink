Парсер проектных деклараций новостроек Казани (наш.дом.рф) → SQLite → HTML-отчет.

## Куда класть файлы

PDF-декларации кладутся в папку `pdf_files/`

Правило имени файла: `obj<ID>_любое_название.pdf` (пока не решим вопрос с адресами - так, для этого файл с сайта скачиваем по кнопке скачать, не открывая его сразу)

`<ID>` — это ID объекта на наш.дом.рф (в URL карточки ЖК). Он нужен, чтобы несколько деклараций одного ЖК склеились в один объект в отчете. К тому же, удобно искать недостающие файлы по сайту: https://наш.дом.рф/сервисы/каталог-новостроек/объект/21645 - где последние цифры - номер нашего объекта.

## Порядок работы

Полный цикл — пять шагов, по порядку:

1. **Загрузить PDF в базу** → `python crawler.py ingest pdf_files`
   Парсит декларации, складывает в `data/novostroyki.db`.
2. **Найти кадастровые номера в PDF** → `python geo.py scan`
   Извлекает п. 12.3.1 (кадастровый номер участка) из каждого PDF.
3. **Запросить НСПД по найденным участкам** → `python geo.py resolve`
   Записывает адрес, координаты центра и полигон участка.
4. *(опционально)* **Подтянуть названия ЖК из OSM** → `python geo_osm.py run`
   Работает по координатам из шага 3. Только если хочется видеть название ЖК, а не только адрес.
5. **Собрать отчёт** → `python report.py`
   Читает всё из базы, генерирует `report.html`.

Для обновления набора объектов на карте из корня проекта запустите `python backend/newbuild_parser/export_map.py`. Скрипт читает координаты из `object_geo`, названия из OSM (если они есть), убирает из адреса префикс до Казани и обновляет `data/objects.json`, не изменяя SQLite-базу.

Повторные прогоны: `geo.py resolve --force` обновляет уже найденные участки, `--retry` — повторяет `not_found`. `crawler.py ingest` пропускает PDF, которые уже в базе (по SHA-256).

## Команды

python crawler.py init                    # создать пустую базу
python crawler.py ingest pdf_files        # загрузить все PDF из папки
python crawler.py stats                   # сколько объектов/документов/значений в базе
python crawler.py list                    # список ЖК с их id и числом деклараций
python crawler.py delete --object <id>    # удалить ЖК целиком (все его декларации)
python crawler.py delete --doc <id>       # удалить один документ
python crawler.py delete --all            # очистить базу полностью

python report.py                          # собрать report.html

python geo.py scan                        # найти кадастровые номера в PDF (п. 12.3.1)
python geo.py resolve                     # запросить НСПД: адрес, координаты, полигон
python geo.py resolve --retry             # + повторить not_found
python geo.py resolve --force             # + перезаписать уже ok (обновить)
python geo.py resolve --object <id>       # только один объект
python geo.py show                        # что записалось (все участки)
python geo.py plot list <id>              # участки одного объекта
python geo.py debug файл.pdf              # диагностика: что видно вокруг п. 12.3.1

(Названия ЖК из OpenStreetMap)
python geo_osm.py run                     # все ok-участки без названия
python geo_osm.py run --force             # перезапросить уже заполненные
python geo_osm.py show                    # что записалось

(Вручную)
python geo.py plot add <id> <кад.номер>            # добавить участок
python geo.py plot remove <id> <кад.номер>         # удалить участок
python geo.py address <id> "Казань, ул. ..."       # адрес вручную
python geo.py address <id> --clear                 # сбросить ручной адрес
python geo.py set <id> 55.78 49.12                 # координаты вручную

## Заметки

- `geo.py resolve` запускать **без VPN**, только российйское IP