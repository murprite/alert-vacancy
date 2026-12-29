import asyncio
import time
from contextlib import asynccontextmanager

from sqlalchemy import delete, event, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from migrations import v001 as m


def now() -> int:
    return int(time.time())


async def rows(db: AsyncConnection, t, *conditions) -> list[dict]:
    return [dict(row) for row in (await db.execute(select(t).where(*conditions))).mappings()]


async def one(db, t, *conditions) -> dict:
    return next(iter(await rows(db, t, *conditions)), {})


class Store:
    def __init__(self, url: str):
        self.engine = create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
        self.lock = asyncio.Lock()
        if url.startswith("sqlite"):

            @event.listens_for(self.engine.sync_engine, "connect")
            def setup(conn, _):
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA busy_timeout=10000")

    @asynccontextmanager
    async def transaction(self):
        async with self.lock, self.engine.begin() as db:
            yield db

    async def migrate(self) -> None:
        async with self.transaction() as db:
            await db.execute(
                text("CREATE TABLE IF NOT EXISTS schema_versions (version INTEGER PRIMARY KEY)")
            )
            version = await db.scalar(text("SELECT MAX(version) FROM schema_versions")) or 0
            if version > 1:
                raise RuntimeError("Обновите приложение")
            if version < 1:
                await db.run_sync(m.meta.create_all)
                await db.execute(text("INSERT INTO schema_versions VALUES (1)"))


async def register(db, u: int) -> dict:
    user = await one(db, m.users, m.users.c.id == u)
    if not user:
        await db.execute(insert(m.users).values(id=u))
        await db.execute(insert(m.prefs).values(uid=u, data={}))
        return {"id": u, "active": None, "paused": False}
    return user


async def save_profile(db, u: int, f: dict, p: int | None = None) -> int:
    f = f.copy()
    name = f.pop("name")
    if p:
        if not await one(db, m.profiles, m.profiles.c.uid == u, m.profiles.c.id == p):
            raise ValueError
        await db.execute(update(m.profiles).where(m.profiles.c.id == p).values(name=name, at=now()))
        for t in (m.keys, m.negative, m.sources, m.filters, m.checks):
            await db.execute(delete(t).where(t.c.pid == p))
    else:
        p = (
            await db.execute(insert(m.profiles).values(uid=u, name=name, at=now()))
        ).inserted_primary_key[0]
        await db.execute(update(m.users).where(m.users.c.id == u).values(active=p))
    for field, t in (("keywords", m.keys), ("exclude", m.negative), ("sources", m.sources)):
        for x in set(f.pop(field, [])):
            await db.execute(insert(t).values(pid=p, value=x))
    for ch in f.pop("channels", []):
        if not await one(db, m.channels, m.channels.c.pid == p, m.channels.c.name == ch):
            await db.execute(insert(m.channels).values(pid=p, name=ch, data={}))
    await db.execute(insert(m.filters).values(pid=p, data=f))
    return p


async def profile(db, u: int, p: int) -> dict:
    info = await one(db, m.profiles, m.profiles.c.uid == u, m.profiles.c.id == p)
    if not info:
        raise ValueError
    f = (await one(db, m.filters, m.filters.c.pid == p))["data"]
    for field, t in (("keywords", m.keys), ("exclude", m.negative), ("sources", m.sources)):
        f[field] = [r["value"] for r in await rows(db, t, t.c.pid == p)]
    return dict(f, name=info["name"])


async def plans(db, only: int | None = None, *, telegram_only: bool = False) -> list[dict]:
    out = []
    for user in await rows(
        db, m.users, m.users.c.id == only if only else m.users.c.paused.is_(False)
    ):
        u = user["id"]
        blocked = [x["name"] for x in await rows(db, m.blocked, m.blocked.c.uid == u)]
        for info in await rows(db, m.profiles, m.profiles.c.uid == u):
            p = info["id"]
            f = await profile(db, u, p)
            last = {x["source"]: x["at"] for x in await rows(db, m.checks, m.checks.c.pid == p)}
            for src in ["telegram"] if telegram_only else f["sources"]:
                configs = (
                    [(src, {})]
                    if src != "telegram"
                    else [
                        ("telegram/" + r["name"], r["data"])
                        for r in await rows(
                            db, m.channels, m.channels.c.pid == p, m.channels.c.enabled.is_(True)
                        )
                    ]
                )
                for key, overrides in configs:
                    out.append(
                        {
                            "u": u,
                            "p": p,
                            "src": key,
                            "first": key not in last,
                            "f": dict(f | overrides, blocked=blocked + f.get("companies", [])),
                            "since": now() - 86400
                            if only
                            else max(info["at"], last.get(key, 0) - 60),
                            "manual": bool(only),
                            "version": info["at"],
                        }
                    )
    return out
