import asyncio
import re
import time
from pathlib import Path

from telethon import TelegramClient, errors, events, types

from app.config import Settings
from app.sources.base import clean


def channel(s: str) -> str:
    m = re.fullmatch(
        r"(?:https?://)?t\.me/([a-z]\w{3,31})/?|@([a-z]\w{3,31})",
        s.strip(),
        re.IGNORECASE | re.ASCII,
    )
    if not m:
        raise ValueError
    return (m[1] or m[2]).lower()


def posts(msg, name: str) -> list[dict]:
    text = (msg.raw_text or "").strip()
    if not text:
        return []
    for entity in msg.entities or []:
        url = getattr(entity, "url", None)
        if url and url not in text:
            text += "\n" + url
    parts = re.split(
        r"(?im)(?=^(?:[^\w\n]*)(?:вакансия|должность|position)\s*[:—-]|^\d+[.)]\s+(?=(?:junior|middle|senior|python|backend|frontend|разработчик)\b))",
        text,
    )
    if len(parts) > 1:
        parts = parts[1:]
    result = []
    for i, part in enumerate(parts):
        part = part.strip()
        if not part:
            continue
        title = re.sub(
            r"(?i)^[^\w]*(?:вакансия|должность|position)\s*[:—-]\s*", "", part.splitlines()[0]
        )
        result.append(
            clean(
                {
                    "channel": name,
                    "id": f"{name}/{msg.id}/{i}",
                    "url": f"https://t.me/{name}/{msg.id}",
                    "title": title,
                    "description": part,
                    "published": int(msg.date.timestamp()),
                    "edited": int(msg.edit_date.timestamp()) if msg.edit_date else 0,
                }
            )
        )
    return result


class Telegram:
    def __init__(self, c: Settings):
        self.client = TelegramClient(
            c.telegram_session, c.telegram_api_id, c.telegram_api_hash, flood_sleep_threshold=0
        )
        self.lock = asyncio.Lock()
        self.until = 0.0
        self.cache = {}

    async def connect(self, callback) -> bool:
        async def receive(event):
            chat = await event.get_chat()
            if isinstance(chat, types.Channel) and chat.broadcast and chat.username:
                await callback(chat.username.lower(), event.message)

        self.client.add_event_handler(receive, events.NewMessage())
        self.client.add_event_handler(receive, events.MessageEdited())
        await self.client.connect()
        return await self.client.is_user_authorized()

    async def read(self, name: str, since: int, check: bool = False) -> list[dict]:
        async with self.lock:
            if time.monotonic() < self.until:
                raise RuntimeError("FloodWait")
            try:
                if not self.client.is_connected():
                    await self.client.connect()
                if name not in self.cache or check:
                    entity = await self.client.get_entity("@" + name)
                    if (
                        not isinstance(entity, types.Channel)
                        or not entity.broadcast
                        or (entity.username or "").lower() != name
                    ):
                        raise ValueError
                    self.cache[name] = entity
                if check:
                    return []
                result = []
                async for msg in self.client.iter_messages(self.cache[name], limit=100):
                    if int((msg.edit_date or msg.date).timestamp()) >= since:
                        result.extend(posts(msg, name))
                return result
            except errors.FloodWaitError as exc:
                self.until = time.monotonic() + exc.seconds
                raise


async def login() -> None:
    c = Settings()
    if not c.telegram_api_id or not c.telegram_api_hash:
        raise SystemExit("Заполните TELEGRAM_API_ID и TELEGRAM_API_HASH")
    Path(c.telegram_session).parent.mkdir(parents=True, exist_ok=True)
    client = Telegram(c).client
    await client.start()
    await client.disconnect()


if __name__ == "__main__":
    import os

    os.umask(0o077)
    asyncio.run(login())
