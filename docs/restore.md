# Резервная копия и восстановление

NewsHub использует SQLite Backup API и проверяет целостность копии. Ежедневные и ручные снимки хранятся в томе данных, сохраняются семь последних. Перед обновлением выгрузите копию на отдельный носитель. Мастер-ключ сохраните отдельно в защищённом месте.

```sh
umask 077
snapshot=$(docker compose exec -T newshub python -m app.cli backup)
docker compose cp "newshub:$snapshot" ./snapshot.db
docker compose exec -T newshub cat /keys/master > ./master.key
chmod 600 snapshot.db master.key
```

Скопируйте также локальные файлы конфигурации и внешние секреты. Для проверки восстановления используйте отдельный проект Compose с пустыми томами. Запускайте из чистого клона без локальных переопределений. Поместите `snapshot.db` и соответствующий `master.key` в рабочую директорию.

```sh
export COMPOSE_PROJECT_NAME=newshub_restore NEWSHUB_PORT=8788 NEWSHUB_TELEGRAM=off
docker compose build
docker compose run --rm -T newshub sh -ec 'umask 077; set -C; cat > /keys/master' < master.key
docker compose run --rm -T newshub sh -ec 'umask 077; cat > /tmp/source.db; python -m app.cli restore /tmp/source.db' < snapshot.db
docker compose run --rm -T newshub python -c "from app.db import db,put
with db() as c:
    put(c,'paused',True)
    c.execute('delete from sessions')"
docker compose up -d
```

Откройте панель на порту 8788. Проверьте материалы, расписания и подключения. Снимайте паузу только на одном рабочем экземпляре. При несовпадении ключа или наличии рабочей БД восстановление прекращается. Исходный том сохраняется.
