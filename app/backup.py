"""Онлайн-копия SQLite в каталоге рядом с рабочей БД."""

import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import Settings


def backup() -> Path:
    url = make_url(Settings().database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        raise SystemExit("Для PostgreSQL используйте pg_dump")
    source = Path(url.database).resolve(strict=True)
    target = source.with_name("backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".db")
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("Проверка резервной копии не пройдена")
    return target


if __name__ == "__main__":
    os.umask(0o077)
    print(backup())
