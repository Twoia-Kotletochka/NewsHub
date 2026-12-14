# Компоненты

Сервер использует Python, FastAPI, Uvicorn и Jinja. Данные хранятся в SQLite WAL. Миграции выполняет модуль `app.db`. Для сборки интерфейса используются TypeScript и Vite. В рабочем образе Node.js не требуется.

- Inter — The Inter Project Authors, [SIL Open Font License 1.1](../web/public/Inter.txt).
- Lucide — [ISC и MIT](https://github.com/lucide-icons/lucide/blob/main/LICENSE). Текст лицензии включён в сборку интерфейса.
- Карта — [Natural Earth](https://www.naturalearthdata.com/), public domain.
- Логотип и оформление — NewsHub.

Для разработки используйте Python 3.13 и Node.js 24. Из корня проекта выполните следующие команды в виртуальном окружении.

```sh
python -m pip install -r requirements.lock pytest httpx
npm ci --prefix web
npm run build --prefix web
ln -s web/dist static
python -m pytest -q
```
