import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet

from .db import FILE, KEY, backup, code, db, digest, put

os.umask(0o077)
action = sys.argv[1]
if action == "restore":
    if FILE.exists():
        sys.exit("Восстановление только на пустой том")
    src = Path(sys.argv[2]).resolve(strict=True)
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as c:
        if c.execute("pragma integrity_check").fetchone()[0] != "ok":
            sys.exit("Повреждена копия")
        Fernet(KEY.read_bytes()).decrypt(
            json.loads(c.execute("select v from config where k='check'").fetchone()[0])
        )
        with closing(sqlite3.connect(FILE)) as dst:
            c.backup(dst)
else:
    with db() as c:
        if action == "backup":
            print(backup(c))
        elif action in ("setup", "reset"):
            print(code(c, action == "reset"))
        elif action == "import":
            from .feeds import catalog, save

            data = sys.stdin.buffer.read(1048577)
            if len(data) > 1048576:
                sys.exit("Лимит 1 МБ")
            rows = catalog(c, data)
            if any(row.get("error") == "Ошибка" for row in rows):
                sys.exit("Проверьте каталог через панель")
            added = 0
            for row in rows:
                if not row.get("error"):
                    save(c, row)
                    added += 1
            print(f"Добавлено {added} из {len(rows)}")
        elif action == "read-key":
            key = secrets.token_urlsafe(32)
            put(c, "read_key", digest(key))
            print(key)
        elif action == "revoke":
            put(c, "read_key", None)
        else:
            sys.exit(
                "setup | reset | backup | import | restore PATH | read-key | revoke"
            )
