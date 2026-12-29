from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import main
from app.bot.forms import edit
from app.config import Settings
from app.database.store import Store, now, register, rows, save_profile
from app.services.search import Search
from app.sources.base import clean
from migrations import v001 as m


async def test_boot(monkeypatch, tmp_path):
    cfg = Settings(
        _env_file=None, bot_token="123456:" + "a" * 35, database_url="sqlite+aiosqlite://"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "Settings", lambda: cfg)
    monkeypatch.setattr(main, "setup_log", lambda level: None)
    commands = AsyncMock()
    poll = AsyncMock()
    monkeypatch.setattr(main.Bot, "set_my_commands", commands)
    monkeypatch.setattr(main.Dispatcher, "start_polling", poll)
    await main.run()
    commands.assert_awaited_once()
    poll.assert_awaited_once()


async def test_baseline_and_live_edit():
    store = Store("sqlite+aiosqlite://")
    await store.migrate()
    async with store.transaction() as db:
        await register(db, 42)
        await save_profile(
            db,
            42,
            {
                "name": "Test",
                "keywords": ["Python"],
                "channels": ["jobs_example"],
                "sources": ["rss", "telegram"],
            },
        )
    rss = AsyncMock()
    rss.fetch.return_value = [
        clean({"title": "Python", "url": "https://example.org/1"}),
        clean({"title": "Python", "url": "https://example.org/2", "published": now() - 3000}),
    ]
    tg = AsyncMock()
    tg.read.return_value = []
    search = Search(store, {"rss": rss}, tg)
    assert await search.run() == (0, 0)
    rss.fetch.return_value.append(
        clean({"title": "Python Developer", "url": "https://example.org/3"})
    )
    assert await search.run() == (1, 0)
    msg = SimpleNamespace(
        raw_text="Other", entities=[], id=3, date=datetime.now(UTC), edit_date=None
    )
    await search.live("jobs_example", msg)
    msg.raw_text = "Python backend"
    msg.edit_date = datetime.now(UTC)
    await search.live("jobs_example", msg)
    await search.live("jobs_example", msg)
    async with store.transaction() as db:
        assert len(await rows(db, m.queue)) == 2
    await store.engine.dispose()


@pytest.mark.parametrize(
    "key,value",
    [
        ("daily", "24:00"),
        ("quiet", "20:00-20:00"),
        ("salary", "100 10 RUB"),
        ("keywords", "!!!"),
        ("sources", "invalid"),
    ],
)
def test_bad_input(key, value):
    with pytest.raises(ValueError):
        edit({}, key, value, UTC)
