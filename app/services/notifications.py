import asyncio
import logging
from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import delete, insert, select, update

from app.database.store import Store, now, rows
from app.services.filters import norm
from migrations import v001 as m


def keyboard(buttons: list[tuple[str, str]], width: int = 2) -> InlineKeyboardMarkup:
    items = [
        InlineKeyboardButton(
            text=t[:60],
            **({"url": v} if v.startswith(("https://", "http://")) else {"callback_data": v}),
        )
        for t, v in buttons
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[items[i : i + width] for i in range(0, len(items), width)]
    )


def actions(v: dict, i: int) -> InlineKeyboardMarkup:
    buttons = [
        ("🔗 Открыть вакансию", v["url"]),
        ("⭐ Избранное ±", f"fav:{i}"),
        ("❌ Не интересно", f"hide:{i}"),
        ("📄 Подробнее", f"detail:{i}"),
    ]
    if v.get("company"):
        buttons.append(("🚫 Скрыть компанию", f"block:{i}"))
    buttons.extend((src, url) for src, url in v["links"].items() if url != v["url"])
    buttons.append(("🏠 Меню", "menu"))
    return keyboard(buttons)


def card(v: dict, zone: ZoneInfo) -> str:
    def e(x, n=100):
        return escape(str(x)[:n], quote=False)

    lines = ["🔥 <b>Новая вакансия</b>", "💼 <b>" + e(v["title"], 180) + "</b>"]
    a, b = v.get("low"), v.get("high")
    if a or b:
        salary = (
            f"{a:,}–{b:,}"
            if a and b and a != b
            else ("" if a and b else "от " if a else "до ") + f"{a or b:,}"
        )
        lines.append("💰 " + salary.replace(",", " ") + " " + e(v.get("currency", "")))
    for key, label in (
        ("company", "🏢 Компания"),
        ("city", "📍 Город"),
        ("country", "🌍 Страна"),
        ("format", "🏠 Формат"),
        ("experience", "📊 Опыт"),
        ("employment", "🗓 Занятость"),
        ("contacts", "☎ Контакты"),
    ):
        if v.get(key):
            lines.append(label + " — " + e(v[key]))
    if v["description"]:
        lines.append(
            "\n📝 <b>Описание</b>\n"
            + e(v["description"], 750)
            + ("…" if len(v["description"]) > 750 else "")
        )
    if v["hits"]:
        lines.append("🎯 " + e(", ".join(v["hits"]), 250))
    lines.append("🌐 " + e(v["source"]))
    if v.get("published"):
        lines.append(
            "🕐 " + datetime.fromtimestamp(v["published"], zone).strftime("%d.%m.%Y %H:%M")
        )
    return "\n".join(lines)


def due(cfg: dict, q: dict, dt: datetime) -> bool:
    if q["manual"]:
        return True
    t = dt.strftime("%H:%M")
    if cfg.get("quiet"):
        a, b = cfg["quiet"]
        if a <= t < b if a < b else t >= a or t < b:
            return False
    if cfg.get("daily"):
        h, minute = map(int, cfg["daily"].split(":"))
        cutoff = dt.replace(hour=h, minute=minute, second=0, microsecond=0)
        if cutoff > dt:
            cutoff -= timedelta(days=1)
        return q["at"] <= cutoff.timestamp()
    return True


class Sender:
    def __init__(self, store: Store, bot, zone: ZoneInfo, *, telegram_only: bool = False):
        self.telegram_only = telegram_only
        self.store = store
        self.bot = bot
        self.zone = zone
        self.lock = asyncio.Lock()
        self.cooldown = 0

    async def flush(self) -> None:
        if self.lock.locked() or self.cooldown > now():
            return
        async with self.lock:
            batches = {}
            async with self.store.transaction() as db:
                query = (
                    select(m.queue, m.jobs.c.data, m.jobs.c.hidden, m.prefs.c.data.label("cfg"))
                    .join_from(m.queue, m.jobs, m.queue.c.vid == m.jobs.c.id)
                    .join(m.users, m.queue.c.uid == m.users.c.id)
                    .join(m.prefs, m.users.c.id == m.prefs.c.uid)
                    .where(m.users.c.paused.is_(False), m.queue.c.retry <= now())
                    .order_by(m.queue.c.at)
                )
                if self.telegram_only:
                    query = query.where(m.jobs.c.data["source"].as_string().startswith("telegram/"))
                blocked = {(b["uid"], norm(b["name"], True)) for b in await rows(db, m.blocked)}
                for q in (await db.execute(query)).mappings():
                    u = q["uid"]
                    if q["hidden"] or (u, norm(q["data"].get("company", ""), True)) in blocked:
                        await db.execute(delete(m.queue).where(m.queue.c.vid == q["vid"]))
                    elif due(q["cfg"], q, datetime.now(self.zone)):
                        batch = batches.setdefault(u, [])
                        if not batch or (
                            len(batch) < 8
                            and q["cfg"].get("daily")
                            and not q["manual"]
                            and not batch[0]["manual"]
                        ):
                            batch.append(q)
            for u, batch in batches.items():
                first = batch[0]
                ids = [q["vid"] for q in batch]
                if first["cfg"].get("daily") and not first["manual"]:
                    text = "📬 <b>Подборка вакансий</b>\n" + "\n".join(
                        f"{i}. " + escape(q["data"]["title"][:120], quote=False)
                        for i, q in enumerate(batch, 1)
                    )
                    kb = keyboard([(f"📄 {i}", f"show:{q['vid']}") for i, q in enumerate(batch, 1)])
                else:
                    text = card(first["data"], self.zone)
                    kb = actions(first["data"], first["vid"])
                try:
                    await self.bot.send_message(
                        u,
                        text,
                        parse_mode="HTML",
                        reply_markup=kb,
                        link_preview_options={"is_disabled": True},
                    )
                except Exception as exc:
                    delay = min(3600, 2 ** min(12, first["attempt"] + 1))
                    if isinstance(exc, TelegramRetryAfter):
                        self.cooldown = now() + exc.retry_after
                    logging.warning("Ошибка доставки (%s)", type(exc).__name__)
                    async with self.store.transaction() as db:
                        await db.execute(
                            update(m.queue)
                            .where(m.queue.c.vid.in_(ids))
                            .values(attempt=m.queue.c.attempt + 1, retry=now() + delay)
                        )
                        if isinstance(exc, TelegramForbiddenError):
                            await db.execute(
                                update(m.users).where(m.users.c.id == u).values(paused=True)
                            )
                    if self.cooldown > now():
                        return
                else:
                    async with self.store.transaction() as db:
                        await db.execute(
                            insert(m.sent), [{"uid": u, "vid": i, "at": now()} for i in ids]
                        )
                        await db.execute(delete(m.queue).where(m.queue.c.vid.in_(ids)))
                await asyncio.sleep(0.05)
