import asyncio
import logging
import os
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import BotCommand
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from pydantic import ValidationError

from app.bot.forms import COMMANDS
from app.bot.handlers import router
from app.config import Settings
from app.database.store import Store
from app.services.notifications import Sender
from app.services.search import Search
from app.sources.base import HTTP
from app.sources.habr import Habr
from app.sources.hh import HH
from app.sources.hh_html import HHHtml
from app.sources.hh_mail import HHMail
from app.sources.rabota import Rabota
from app.sources.rss import RSS
from app.sources.superjob import SuperJob
from app.sources.telegram import Telegram


class SafeLog(logging.Formatter):
    def format(self, record):
        if record.name != "root":
            return f"{record.levelname} {record.name} {record.exc_info[0].__name__ if record.exc_info else 'событие'}"
        return super().format(record)


def setup_log(level: str):
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler("logs/bot.log", maxBytes=2000000, backupCount=4, encoding="utf-8"),
    ]
    for h in handlers:
        h.setFormatter(SafeLog("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=level.upper(), handlers=handlers, force=True)
    for name in ("httpx", "aiogram", "telethon", "apscheduler", "sqlalchemy", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


async def run(check=False):
    os.umask(0o077)
    for name in ("data", "logs"):
        Path(name).mkdir(exist_ok=True)
    try:
        c = Settings()
        admins = c.admins
    except ValidationError as exc:
        raise SystemExit(
            "Исправьте .env — " + ", ".join(str(e["loc"][0]).upper() for e in exc.errors())
        ) from None
    except Exception:
        raise SystemExit("Проверьте ADMIN_IDS и формат .env") from None
    if not c.bot_token and not check:
        raise SystemExit("Заполните BOT_TOKEN в .env")
    setup_log(c.log_level)
    zone = ZoneInfo(c.timezone)
    store = Store(c.database_url)
    client = httpx.AsyncClient(timeout=20, trust_env=False)
    sched = AsyncIOScheduler(
        timezone=zone, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 60}
    )
    bot = tg = search = None
    try:
        await store.migrate()
        enabled = c.available()
        factories = {
            "hh": lambda: (
                HHHtml(client, c)
                if c.hh_html
                else HH(HTTP(client, c.request_gap), c)
                if c.hh_access_token
                else HHMail(c)
            ),
            "habr": lambda: Habr(HTTP(client, c.request_gap), c.habr_feed),
            "superjob": lambda: SuperJob(HTTP(client, c.request_gap), c),
            "rabota": lambda: Rabota(HTTP(client, c.request_gap), c),
            "rss": lambda: RSS(HTTP(client, c.request_gap), c.rss_urls),
        }
        sources = {name: create() for name, create in factories.items() if enabled[name]}
        for name, ok in enabled.items():
            if c.telegram_only and name != "telegram":
                continue
            if not ok:
                logging.info("%s отключён или не заполнены параметры .env", name)
        if check:
            print(
                "Схема БД и конфигурация проверены без сети. Источники с настройками:",
                ", ".join(k for k, v in enabled.items() if v) or "нет",
            )
            return
        try:
            bot = Bot(c.bot_token)
        except Exception:
            raise SystemExit("Некорректный BOT_TOKEN") from None
        search = Search(store, sources, telegram_only=c.telegram_only)
        sender = Sender(store, bot, zone, telegram_only=c.telegram_only)
        if enabled["telegram"]:
            try:
                tg = Telegram(c)
                if await tg.connect(search.live):
                    search.tg = tg
                else:
                    logging.warning("Для входа выполните python -m app.sources.telegram")
            except Exception as exc:
                logging.warning("Telethon недоступен (%s)", type(exc).__name__)
        dp = Dispatcher(events_isolation=SimpleEventIsolation())
        dp.include_router(router(search, sender, admins))
        sched.add_job(
            search.tick,
            "interval",
            seconds=c.check_interval_seconds,
            next_run_time=datetime.now(zone),
        )
        sched.add_job(sender.flush, "interval", seconds=2)
        sched.start()
        delay = 1
        while True:
            try:
                await bot.set_my_commands(
                    [
                        BotCommand(command=k, description=v)
                        for k, v in COMMANDS.items()
                        if not (c.telegram_only and k == "sources")
                    ]
                )
                await dp.start_polling(bot, close_bot_session=False)
                break
            except Exception as exc:
                logging.warning("Сбой Bot API (%s)", type(exc).__name__)
                await asyncio.sleep(max(delay, getattr(exc, "retry_after", 0)))
                delay = min(delay * 2, 120)
    finally:
        if sched.running:
            sched.shutdown(wait=False)
            await asyncio.sleep(0.1)
        if tg:
            await tg.client.disconnect()
        if search:
            await search.close()
        if bot:
            await bot.session.close()
        await client.aclose()
        await store.engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(run("--check" in sys.argv))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        raise SystemExit(
            "Ошибка запуска — " + type(exc).__name__ + ". Проверьте конфигурацию и доступ к БД."
        ) from None
