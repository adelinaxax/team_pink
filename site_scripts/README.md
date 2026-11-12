# Загрузка деклараций новостроек

Один скрипт выполняет весь процесс; команды запускаются из корня репозитория:

```powershell
.\.venv\Scripts\python.exe .\site_scripts\download_declarations.py refresh-db
.\.venv\Scripts\python.exe .\site_scripts\download_declarations.py compare
.\.venv\Scripts\python.exe .\site_scripts\download_declarations.py open-pages
```

1. `refresh-db` читает таблицу `objects` из Neon через `DATABASE_URL` в `.env` и обновляет локальный кэш `data/db_objects_cache.json`. Команда работает только с чтением.
2. `compare` сравнивает ID из `data/kazan_objects.json` с кэшем и обновляет `data/kazan_objects_missing_from_db.json`.
3. `open-pages` открывает до 6 страниц из списка отсутствующих. После сохранения HTML-страниц в `site_scripts/object_pages/` под именами `<object_id>.html` продолжай следующими партиями, используя напечатанный `--offset`.
4. `queue` извлекает ссылки деклараций из сохранённых HTML и создаёт очередь в `site_scripts/.state/download_queue.json`.
5. `download` открывает до 6 ссылок `pending` в Яндекс.Браузере. После проверки загрузки статус можно вручную поменять с `opened` на `confirmed` в файле очереди.

Чтобы обновить список ID из нового HTML-снимка каталога:

```powershell
.\.venv\Scripts\python.exe .\site_scripts\download_declarations.py extract-ids --html "путь\к\снимку.html"
```

Файл очереди сохраняет статусы при повторном построении для тех же ссылок. Скачивание выполняется браузером; `opened` не подтверждает, что файл действительно скачался. Скрипт не обходит блокировки и не управляет настройками загрузок браузера.
