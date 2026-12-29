from datetime import UTC, datetime
from email.message import EmailMessage
from unittest.mock import MagicMock

import pytest

from app.config import Settings
from app.database.store import Store, register, save_profile
from app.services.search import Search
from app.sources.hh_mail import HHMail, parse_mail


def mail():
    msg = EmailMessage()
    msg["From"] = "HH <noreply@hh.ru>"
    msg.set_content("Dev https://hh.ru/vacancy/10")
    msg.add_alternative(
        """<div>
    <div><a href="https://spb.hh.ru/vacancy/10?utm_source=email">Python Dev</a><p>200 000 ₽</p></div>
    <div><a href="https://hh.ru/vacancy/11">Java Dev</a></div>
    <a href="https://fakehh.ru/vacancy/12">Spam</a></div>""",
        subtype="html",
    )
    return msg.as_bytes()


def test_parse():
    a, b = parse_mail(mail(), 123)
    assert a["url"] == "https://hh.ru/vacancy/10" and a["low"] == 200000
    assert b["title"] == "Java Dev" and not b.get("low")
    assert a["received"] == 123 and not a["published"]
    assert not parse_mail(mail().replace(b"@hh.ru", b"@bad.ru"), 123)


@pytest.mark.asyncio
async def test_mail_source(monkeypatch):
    cfg = Settings(
        _env_file=None,
        hh_access_token="",
        hh_imap_user="test",
        hh_imap_password="test",
        hh_mail_owner_id=7,
        hh_imap_host="example.org",
    )
    assert cfg.available()["hh"]
    server = MagicMock()
    box = server.return_value.__enter__.return_value
    box.select.return_value = ("OK", [])
    box.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(b'1 (INTERNALDATE "01-Jan-2026 10:00:00 +0000"', mail())]),
    ]
    monkeypatch.setattr("imaplib.IMAP4_SSL", server)
    source = HHMail(cfg)
    result = await source.fetch([], 1)
    assert len(result) == 2 and result[0]["received"] == int(
        datetime(2026, 1, 1, 10, tzinfo=UTC).timestamp()
    )
    box.select.assert_called_once_with("HH", readonly=True)
    store = Store("sqlite+aiosqlite://")
    await store.migrate()
    async with store.transaction() as db:
        await register(db, 88)
        await save_profile(db, 88, {"name": "A", "sources": ["hh"], "keywords": ["Python"]})
    assert await Search(store, {"hh": source}).run() == (0, 1)
    assert server.call_count == 1
    await store.engine.dispose()
