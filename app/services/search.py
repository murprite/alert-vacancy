import asyncio
import hashlib
import logging

from sqlalchemy import delete, insert, or_, update

from app.database.store import Store, now, one, plans, rows
from app.services.deduplication import identity, similar
from app.services.filters import match
from app.sources.telegram import posts
from migrations import v001 as m


async def ingest(db, plan: dict, v: dict) -> int:
    u, p, src = plan["u"], plan["p"], plan["src"]
    ext = src + ":" + v["id"]
    revision = hashlib.sha256(str((v, plan["f"])).encode()).hexdigest()
    cond = (m.events.c.pid == p, m.events.c.external == ext)
    prev = await one(db, m.events, *cond)
    if (
        prev
        and prev["revision"] == revision
        and not (prev["status"] == "baseline" and plan["manual"])
    ):
        return 0
    # При первом чтении запоминаем записи без даты, чтобы не разослать архив.
    if (
        not prev
        and plan.get("first")
        and not plan["manual"]
        and not (v.get("published") or v.get("received"))
    ):
        await db.execute(
            insert(m.events).values(
                uid=u,
                pid=p,
                at=now(),
                source=src,
                external=ext,
                revision=revision,
                status="baseline",
                data=[],
            )
        )
        return 0
    if prev:
        await db.execute(delete(m.events).where(*cond))
    hits = match(v, plan["f"])
    status = "filtered"
    if hits is not None:
        key = identity(v)
        alias = await one(db, m.aliases, m.aliases.c.uid == u, m.aliases.c.external == ext)
        j = m.jobs.c
        found = await one(db, m.jobs, j.uid == u, j.id == alias["vid"]) if alias else None
        if not found:
            candidates = await rows(
                db,
                m.jobs,
                j.uid == u,
                or_(
                    j.link == key["link"],
                    j.digest == key["digest"],
                    j.title == key["title"],
                    (j.company == key["company"]) & (j.company != ""),
                ),
            )
            found = next((x for x in candidates if similar(key, x)), None)
        v = dict(v, hits=hits, source=src, links={src: v["url"]})
        if found:
            vid = found["id"]
            old = found["data"]
            links = old["links"] | v["links"]
            if old["source"] != src:
                v = old
            await db.execute(update(m.jobs).where(j.id == vid).values(data=dict(v, links=links)))
            status = "duplicate"
        else:
            vid = (
                await db.execute(insert(m.jobs).values(uid=u, at=now(), data=v, **key))
            ).inserted_primary_key[0]
            await db.execute(
                insert(m.queue).values(uid=u, vid=vid, at=now(), manual=plan["manual"])
            )
            status = "found"
        if not alias:
            await db.execute(insert(m.aliases).values(uid=u, external=ext, vid=vid))
    if prev and prev["status"] == "found" and status == "duplicate":
        status = "found"
    await db.execute(
        insert(m.events).values(
            uid=u,
            pid=p,
            at=prev["at"] if prev else now(),
            source=src,
            external=ext,
            revision=revision,
            status=status,
            data=hits or [],
        )
    )
    return int(status == "found" and (not prev or prev["status"] != "found"))


class Search:
    def __init__(self, store: Store, sources: dict, tg=None, *, telegram_only: bool = False):
        self.telegram_only = telegram_only
        self.store = store
        self.sources = sources
        self.tg = tg
        self.running = set()
        self.tasks: set[asyncio.Task] = set()

    def background(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)

        def finished(done):
            self.tasks.discard(done)
            if not done.cancelled() and done.exception():
                logging.warning(
                    "Фоновая проверка завершилась с ошибкой (%s)", type(done.exception()).__name__
                )

        task.add_done_callback(finished)

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def process(self, plan: dict, items: list[dict], checkpoint: int = 0) -> int:
        count = 0
        async with self.store.transaction() as db:
            if not await one(
                db, m.profiles, m.profiles.c.id == plan["p"], m.profiles.c.at == plan["version"]
            ):
                return 0
            for v in items:
                observed = max(v.get("published", 0), v.get("edited", 0), v.get("received", 0))
                if observed and observed < plan["since"]:
                    continue
                count += await ingest(db, plan, v)
            if checkpoint and not plan["manual"]:
                await db.execute(
                    delete(m.checks).where(
                        m.checks.c.pid == plan["p"], m.checks.c.source == plan["src"]
                    )
                )
                await db.execute(
                    insert(m.checks).values(pid=plan["p"], source=plan["src"], at=checkpoint)
                )
        return count

    async def live(self, name, msg) -> None:
        async with self.store.transaction() as db:
            if not await one(
                db, m.channels, m.channels.c.name == name, m.channels.c.enabled.is_(True)
            ):
                return
            work = await plans(db, telegram_only=self.telegram_only)
        for plan in work:
            if plan["src"] == "telegram/" + name:
                await self.process(plan, posts(msg, name))

    async def tick(self) -> None:
        # Медленный источник не должен задержать следующий цикл остальных проверок.
        await self.run(detach=True)

    async def run(self, u: int | None = None, detach: bool = False) -> tuple[int, int]:
        async with self.store.transaction() as db:
            work = await plans(db, u, telegram_only=self.telegram_only)

        async def check(plan):
            src = plan["src"]
            tag = (plan["p"], src)
            if tag in self.running:
                return 0, 1
            self.running.add(tag)
            try:
                start = now()
                f = plan["f"]
                if src.startswith("telegram/"):
                    items = await self.tg.read(src.split("/")[1], plan["since"])
                else:
                    source = self.sources[src]
                    if hasattr(type(source), "owner") and source.owner != plan["u"]:
                        return 0, 1
                    words = [] if f.get("mode") == "NOT" else f["keywords"]
                    if hasattr(type(source), "stream"):
                        count = 0
                        async for item in source.stream(words, plan["since"]):
                            count += await self.process(plan, [item])
                        await self.process(plan, [], start)
                        return count, 0
                    items = await source.fetch(words, plan["since"])
                return await self.process(plan, items, start), 0
            except Exception as exc:
                logging.warning(
                    "Источник %s недоступен (%s)", src.split("/")[0], type(exc).__name__
                )
                return 0, 1
            finally:
                self.running.remove(tag)

        if detach:
            for plan in work:
                self.background(check(plan))
            return 0, 0
        stats = await asyncio.gather(*(check(x) for x in work))
        return sum(a for a, b in stats), sum(b for a, b in stats)
