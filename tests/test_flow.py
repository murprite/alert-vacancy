import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import Update

from app.bot.handlers import router
from app.config import Settings
from app.database.store import Store, now, profile, register, rows, save_profile
from app.services.notifications import Sender, card, due
from app.services.search import Search
from app.sources.base import HTTP, clean
from app.sources.rabota import Rabota
from app.sources.rss import parse_feed
from app.sources.superjob import SuperJob
from app.sources.telegram import channel, posts
from migrations import v001 as m

zone = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def store():
    s = Store("sqlite+aiosqlite://")
    await s.migrate()
    yield s
    await s.engine.dispose()


@pytest.mark.parametrize("only_tg", [False, True])
async def test_bot(store, monkeypatch, only_tg):
    calls = []

    async def fake(self, method, **kw):
        calls.append(method)
        return True

    monkeypatch.setattr(Bot, "__call__", fake)
    bot = Bot("123456:" + "X" * 35)
    source = AsyncMock()
    item = clean(
        {
            "title": "Python",
            "description": "Django <&>",
            "url": "https://example.org/a",
            "company": "A",
            "published": now(),
        }
    )
    source.fetch.return_value = [item]
    source.read.return_value = [item]
    search = Search(
        store, {} if only_tg else {"hh": source}, source if only_tg else None, telegram_only=only_tg
    )
    sender = Sender(store, bot, zone, telegram_only=only_tg)
    dp = Dispatcher()
    dp.include_router(router(search, sender, set()))

    async def send(value, u=1):
        user = {"id": u, "is_bot": False, "first_name": "User"}
        msg = dict(
            message_id=3,
            date=now(),
            chat={"id": u, "type": "private"},
            text=value,
            **{"from": user},
        )
        data = (
            {"message": msg}
            if not value.startswith("!")
            else {
                "callback_query": dict(
                    id="id", chat_instance="1", data=value[1:], message=msg, **{"from": user}
                )
            }
        )
        await dp.feed_update(bot, Update(update_id=len(calls), **data))
        await asyncio.sleep(0.26)

    for action in [
        "/start",
        "Test",
        "Python",
        "Senior",
        "!skip",
        "!skip",
        "!skip",
        *(["@python_jobs"] if only_tg else ["!done", "!skip"]),
        "!skip",
        "!skip",
        "!confirm",
    ]:
        await send(action)
    assert "сохранены" in calls[-1].text
    if only_tg:
        assert "Источники" not in str(calls[-1].reply_markup)
        async with store.transaction() as db:
            assert (await profile(db, 1, 1))["sources"] == ["telegram"]
    await send("/search")
    await sender.flush()
    assert "&lt;&amp;&gt;" in calls[-1].text
    await send("!fav:1")
    await send("/favorites")
    assert calls[-1].reply_markup.inline_keyboard[0][0].text == "Python"
    await send("/stats")
    assert "доставлено вакансий 1" in calls[-1].text
    await send("!add")
    await send("@python_jobs, https://t.me/other_channel")
    await send("/channels")
    assert "Каналы" in calls[-1].text
    await send("/keywords")
    await send("Python, Django")
    await send("/keywords")
    await send("!remove:0")
    await send("/pause")
    await send("/resume")
    await send("/menu")
    assert "Мониторинг" in calls[-1].text
    async with store.transaction() as db:
        assert len(await rows(db, m.channels)) == 2
        assert len((await profile(db, 1, 1))["keywords"]) == 1
        await register(db, 2)
        await save_profile(db, 2, {"name": "user2", "sources": ["hh"], "keywords": ["test"]})
    await send("!fav:1", 2)
    async with store.transaction() as db:
        assert [x["uid"] for x in await rows(db, m.favorites)] == [1]
        with pytest.raises(ValueError):
            await profile(db, 2, 1)
    await bot.session.close()


async def test_telegram_only_existing_profile(store):
    cfg = Settings(_env_file=None, telegram_only=True, enable_hh=True, hh_html=True)
    assert not cfg.available()["hh"]
    async with store.transaction() as db:
        await register(db, 1)
        await save_profile(
            db,
            1,
            {
                "name": "old",
                "keywords": ["Python"],
                "channels": ["python_jobs"],
                "sources": ["hh", "telegram"],
            },
        )
    hh = AsyncMock()
    tg = AsyncMock()
    hh.fetch.return_value = [
        clean({"title": "Python Developer", "url": "https://example.org/a", "published": now()})
    ]
    tg.read.return_value = []
    await Search(store, {"hh": hh}, tg).run(1)
    hh.fetch.reset_mock()
    tg.read.return_value = [
        clean({"title": "Python Engineer", "url": "https://t.me/python_jobs/2", "published": now()})
    ]
    await Search(store, {"hh": hh}, tg, telegram_only=True).run(1)
    hh.fetch.assert_not_awaited()
    bot = AsyncMock()
    await Sender(store, bot, zone, telegram_only=True).flush()
    bot.send_message.assert_awaited_once()
    assert "Python Engineer" in bot.send_message.await_args.args[1]
    async with store.transaction() as db:
        assert len(await rows(db, m.queue)) == 1


async def test_delivery_retry_and_duplicate(store):
    async with store.transaction() as db:
        await register(db, 1)
        await save_profile(db, 1, {"name": "Test", "keywords": ["Python"], "sources": ["a", "b"]})
    a, b = AsyncMock(), AsyncMock()
    for src, url, desc in [
        (a, "a", "Python backend Django remote"),
        (b, "b", "Python backend Django remote!"),
    ]:
        src.fetch.return_value = [
            clean(
                {
                    "title": "Python",
                    "company": "Org",
                    "description": desc,
                    "url": "https://example.org/" + url,
                    "published": now(),
                }
            )
        ]
    search = Search(store, {"a": a, "b": b})
    assert await search.run() == (1, 0)
    bot = AsyncMock()
    bot.send_message.side_effect = [TimeoutError(), True]
    sender = Sender(store, bot, zone)
    await sender.flush()
    async with store.transaction() as db:
        assert (await rows(db, m.queue))[0]["attempt"] == 1
        assert len((await rows(db, m.jobs))[0]["data"]["links"]) == 2
        await db.execute(m.queue.update().values(retry=0))
    await sender.flush()
    async with store.transaction() as db:
        assert len(await rows(db, m.sent)) == 1
        assert not await rows(db, m.queue)


def test_post():
    name = channel("https://t.me/Python_jobs")
    msg = SimpleNamespace(
        raw_text="Вакансия: Python\nКомпания: Acme\nУдалённо\nдо 200 000 ₽\nВакансия: Java\n@hr",
        entities=[SimpleNamespace(url="https://example.org")],
        id=4,
        date=datetime.now(UTC),
        edit_date=datetime.now(UTC),
    )
    a, b = posts(msg, name)
    assert a["title"] == "Python" and a["high"] == 200000 and not a.get("low")
    assert b["contacts"] == "@hr" and "https://" in b["description"]
    assert b["edited"] and a["id"] != b["id"]
    with pytest.raises(ValueError):
        channel("https://t.me/+private")


def test_quiet():
    dt = datetime(2026, 1, 1, 23, tzinfo=zone)
    assert not due({"quiet": ["22:00", "07:00"]}, {"manual": False}, dt)
    assert not due({"daily": "09:00"}, {"manual": False, "at": dt.timestamp()}, dt)
    assert due({"daily": "09:00"}, {"manual": False, "at": dt.timestamp() - 86400}, dt)


def test_rss():
    xml = b"<rss><channel><item><title>Dev</title><link>https://example.org</link><description>&lt;b&gt;hello&lt;/b&gt;</description></item></channel></rss>"
    assert parse_feed(xml)[0]["description"] == "hello"


async def test_http(monkeypatch):
    results = iter(
        [
            httpx.Response(503),
            httpx.Response(
                200,
                json={"objects": [{"id": 123, "link": "https://example.org", "profession": "Dev"}]},
            ),
            httpx.Response(200, json={"items": [{"name": "Dev", "url": "https://example.org"}]}),
        ]
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: next(results))
    ) as client:
        http = HTTP(client, 0)
        cfg = Settings(
            _env_file=None, rabota_url="https://example.org", rabota_fields={"title": "name"}
        )
        for adapter in (SuperJob(http, cfg), Rabota(http, cfg)):
            assert (await adapter.fetch(["Dev"], 0))[0]["title"] == "Dev"


def test_long_card():
    v = {"title": "🔥" * 500, "description": "<" * 5000, "hits": [], "source": "hh"}
    assert len(card(v, zone).encode("utf-16-le")) // 2 < 4096
