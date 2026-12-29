import logging
import time

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import delete, func, insert, select, update

from app.bot.forms import FIELDS, FILTERS, HINT, MENU, OPTIONS, STEPS, display, edit
from app.config import NAMES
from app.database.store import now, one, profile, register, rows, save_profile
from app.services.notifications import actions, card, keyboard
from app.services.statistics import statistics
from migrations import v001 as m


class Form(StatesGroup):
    input = State()


HOME = [("🏠 Главное меню", "menu")]
NAV = [("← Назад", "back"), ("Отмена", "menu"), *HOME]


def pairs(mapping):
    return [(v, k) for k, v in mapping.items()]


def router(search, sender, admins: set[int]) -> Router:
    r = Router()
    store = search.store
    zone = sender.zone
    limits = {}
    only_tg = search.telegram_only
    steps = [k for k in STEPS if not (only_tg and k == "sources")]
    menu_items = {k: v for k, v in MENU.items() if not (only_tg and k == "sources")}
    available = set(search.sources)
    if search.tg:
        available.add("telegram")

    async def page(msg, text, buttons=HOME, width=2):
        await msg.answer(text[:1950], reply_markup=keyboard(buttons, width))

    async def prompt(msg, state):
        d = await state.get_data()
        k = d["key"]
        f = d["draft"]
        wizard = d["wizard"]
        title = (f"Шаг {steps.index(k) + 1} из {len(steps)} · " if wizard else "") + FIELDS[k]
        text = title + "\n" + HINT.get(k, "Введите значение или список через запятую.")
        if k in ("keywords", "exclude"):
            text += "\nНовый список заменит прежний. Перечислите нужные слова через запятую."
        text += "\nСейчас — " + display(f, k, zone)[:700]
        buttons = [(x, "pick:" + x) for x in OPTIONS.get(k, [])]
        if k == "sources":
            buttons = [
                (
                    ("✓ " if x in f.get(k, []) else "")
                    + label
                    + ("" if x in available else " · выкл."),
                    "toggle:" + x,
                )
                for x, label in NAMES.items()
            ]
            buttons.append(("Готово", "done"))
            text += "\n«Выкл.» означает, что источник не подключён на сервере."
        if k in ("keywords", "exclude") and not wizard:
            buttons.extend(
                ("− " + x, f"remove:{i}")
                for i, x in enumerate(f.get(k, []))
                if k != "keywords" or len(f[k]) > 1
            )
        if wizard and k not in ("name", "keywords"):
            buttons.append(("Пропустить", "skip"))
        if not wizard and (k not in ("name", "keywords", "sources", "channels") or d["cid"]):
            buttons.append(("Очистить", "clear"))
        await page(msg, text, buttons + NAV)

    async def ask(msg, state, k, f, p, wizard=False, cid=0):
        await state.set_state(Form.input)
        await state.set_data({"key": k, "draft": f, "p": p, "wizard": wizard, "cid": cid})
        await prompt(msg, state)

    async def finish(msg, state, u, d):
        f = d["draft"].copy()
        prefs = {k: f.pop(k) for k in ("daily", "quiet") if k in f}
        async with store.transaction() as db:
            if d["cid"]:
                ch = await owned_channel(db, u, d["p"], d["cid"])
                await db.execute(
                    update(m.channels).where(m.channels.c.id == ch["id"]).values(data=f)
                )
            elif d["key"] in ("daily", "quiet") and not d["wizard"]:
                await db.execute(update(m.prefs).where(m.prefs.c.uid == u).values(data=prefs))
            else:
                await save_profile(db, u, f, d["p"])
                if d["wizard"]:
                    await db.execute(update(m.prefs).where(m.prefs.c.uid == u).values(data=prefs))
        await state.clear()
        await menu(msg, u, "✅ Настройки сохранены.")

    async def menu(msg, u, notice=""):
        async with store.transaction() as db:
            user = await register(db, u)
            pr = await one(db, m.profiles, m.profiles.c.uid == u, m.profiles.c.id == user["active"])
        if not pr:
            return await page(msg, "Настройте первый поиск.", [("Создать профиль", "new")])
        text = f"{notice}\n👤 Редактируется профиль «{pr['name']}»\n" + (
            "⏸ Пауза" if user["paused"] else "Мониторинг всех профилей включён"
        )
        if only_tg and not search.tg:
            text = f"{notice}\n👤 {pr['name']}\n⚠ Telegram не подключён. Проверьте TELEGRAM_API_ID, TELEGRAM_API_HASH и авторизацию Telethon."
        elif not available:
            text += "\n⚠ Нет подключённых источников. Проверьте .env."
        await page(msg, text.strip(), pairs(menu_items))

    async def owned_channel(db, u, p, cid):
        await profile(db, u, p)
        ch = await one(db, m.channels, m.channels.c.pid == p, m.channels.c.id == cid)
        if not ch:
            raise ValueError
        return ch

    async def submit(msg, state, u, cmd, arg):
        d = await state.get_data()
        if not d:
            raise ValueError
        k = d["key"]
        f = d["draft"]
        if cmd == "back":
            if not d["wizard"] or k == "name":
                await state.clear()
                return await menu(msg, u)
            k = steps[-1] if k == "confirm" else steps[steps.index(k) - 1]
            await state.update_data(key=k)
            return await prompt(msg, state)
        if k == "confirm":
            if cmd != "confirm":
                raise ValueError
            return await finish(msg, state, u, d)
        if cmd == "toggle" and k == "sources":
            if arg not in NAMES:
                raise ValueError
            f[k] = sorted(set(f.get(k, [])) ^ {arg})
            await state.update_data(draft=f)
            return await prompt(msg, state)
        if cmd == "remove" and k in ("keywords", "exclude"):
            arg = ", ".join(x for i, x in enumerate(f[k]) if i != int(arg))
            if not arg:
                arg = "-"
        elif cmd == "done" and k == "sources":
            arg = ",".join(f.get(k, []))
        elif cmd == "clear":
            arg = "-"
        elif cmd == "skip" and d["wizard"] and k not in ("name", "keywords"):
            arg = None
        elif cmd not in ("input", "pick"):
            raise ValueError
        if cmd == "clear" and d["cid"]:
            f.pop(k, None)
        elif arg is not None:
            f = edit(f, k, arg, zone)
        d["draft"] = f
        if not d["wizard"]:
            return await finish(msg, state, u, d)
        if k == "channels" and f.get(k) and "telegram" not in f["sources"]:
            f["sources"].append("telegram")
        index = steps.index(k) + 1
        await state.update_data(draft=f, key=steps[index] if index < len(steps) else "confirm")
        if index < len(steps):
            return await prompt(msg, state)
        await page(
            msg,
            "Проверьте настройки\n"
            + "\n".join(FIELDS[x] + " — " + display(f, x, zone)[:120] for x in steps)
            + "\nУведомления общие для всех профилей.",
            [("✅ Запустить", "confirm")] + NAV,
        )

    async def navigate(msg, state, u, cmd, arg):
        if only_tg and cmd == "sources":
            cmd = "channels"
        if cmd in ("input", "pick", "done", "skip", "back", "clear", "confirm", "toggle", "remove"):
            return await submit(msg, state, u, cmd, arg)
        await state.clear()
        async with store.transaction() as db:
            user = await register(db, u)
            p = user["active"]
            f = await profile(db, u, p) if p else {}
            prefs = (await one(db, m.prefs, m.prefs.c.uid == u))["data"]
        if cmd == "help":
            return await page(
                msg,
                (
                    "Создайте профиль и добавьте Telegram-каналы. "
                    if only_tg
                    else "Создайте профиль и выберите источники. "
                )
                + "Все профили работают одновременно. Поиск вручную проверяет последние сутки. Настройки времени действуют для всех профилей. Кнопка ⭐ сохраняет и удаляет из избранного.\nЧасовой пояс — "
                + str(zone),
            )
        if cmd == "new" or not p and cmd == "start":
            await msg.answer(
                "👋 Найду новые вакансии по вашим условиям. Начнём с названия профиля."
            )
            return await ask(
                msg,
                state,
                "name",
                dict(prefs, sources=["telegram"] if only_tg else sorted(available or {"hh"})),
                None,
                True,
            )
        if not p or cmd in ("menu", "start"):
            return await menu(msg, u)
        if cmd == "search":
            if user["paused"]:
                return await page(msg, "Поиск на паузе.", [("Возобновить", "resume")] + HOME)
            if not available:
                return await page(msg, "Нет доступных источников. Проверьте настройки сервера.")
            if time.monotonic() - limits.get((u, "search"), -100) < 30:
                return await page(msg, "Повторите поиск через 30 секунд.")
            limits[u, "search"] = time.monotonic()
            await msg.answer("🔎 Проверяю все профили за последние сутки…")

            async def report():
                found, failed = await search.run(u)
                await page(
                    msg,
                    f"Новых вакансий в очереди — {found}. Недоступных или занятых проверок — {failed}.",
                )

            search.background(report())
            return
        if cmd == "filters":
            return await page(
                msg,
                "Фильтры · " + f["name"],
                [(FIELDS[x] + " · " + display(f, x, zone)[:18], "field:" + x) for x in FILTERS]
                + HOME,
            )
        if cmd in ("keywords", "exclude", "sources"):
            return await ask(msg, state, cmd, f, p)
        if cmd == "field" and arg in FILTERS + ["daily", "quiet", "name"]:
            return await ask(msg, state, arg, prefs if arg in ("daily", "quiet") else f, p)
        if cmd in ("notifications", "settings"):
            return await page(
                msg,
                "Уведомления · "
                + str(zone)
                + "\nПодборка — "
                + display(prefs, "daily", zone)
                + "\nТихие часы — "
                + display(prefs, "quiet", zone),
                [
                    ("Подборка", "field:daily"),
                    ("Тихие часы", "field:quiet"),
                    ("▶ Продолжить", "resume") if user["paused"] else ("⏸ Пауза", "pause"),
                    ("Блокировки", "blocked"),
                    ("Справка", "help"),
                ]
                + HOME,
            )
        if cmd == "add":
            return await ask(msg, state, "channels", f, p)
        if cmd in ("ch", "check", "switch", "drop", "plus", "minus"):
            async with store.transaction() as db:
                ch = await owned_channel(db, u, p, int(arg))
                name = ch["name"]
                if cmd == "switch":
                    await db.execute(
                        update(m.channels)
                        .where(m.channels.c.id == ch["id"])
                        .values(enabled=not ch["enabled"])
                    )
                if cmd == "drop":
                    await db.execute(delete(m.channels).where(m.channels.c.id == ch["id"]))
            if cmd == "check":
                try:
                    await search.tg.read(name, 0, True)
                except Exception:
                    return await page(
                        msg,
                        "Канал недоступен или Telethon отключён.",
                        [("Назад", "channels")] + HOME,
                    )
                return await page(msg, "Канал доступен.", [("Назад", "channels")] + HOME)
            if cmd in ("plus", "minus"):
                return await ask(
                    msg,
                    state,
                    "keywords" if cmd == "plus" else "exclude",
                    ch["data"],
                    p,
                    cid=ch["id"],
                )
            if cmd == "ch":
                return await page(
                    msg,
                    "@"
                    + name
                    + "\nСписки канала заменяют соответствующие списки профиля.\nКлючи — "
                    + display(ch["data"], "keywords", zone)
                    + "\nМинус — "
                    + display(ch["data"], "exclude", zone),
                    [
                        (label, key + ":" + arg)
                        for key, label in (
                            ("switch", "Отключить" if ch["enabled"] else "Включить"),
                            ("check", "Проверить"),
                            ("plus", "Ключи"),
                            ("minus", "Минус-слова"),
                            ("drop", "Удалить"),
                        )
                    ]
                    + [("Назад", "channels")]
                    + HOME,
                )
            cmd = "channels"
        buttons = []
        async with store.transaction() as db:
            if cmd == "channels":
                text = (
                    "Каналы · "
                    + f["name"]
                    + (
                        ""
                        if only_tg or "telegram" in f["sources"]
                        else "\nВключите Telegram в источниках профиля."
                    )
                )
                buttons = [("＋ Добавить", "add")]
                if not only_tg:
                    buttons.append(("Источники", "sources"))
                for ch in await rows(db, m.channels, m.channels.c.pid == p):
                    count = await db.scalar(
                        select(func.count())
                        .select_from(m.events)
                        .where(
                            m.events.c.pid == p,
                            m.events.c.source == "telegram/" + ch["name"],
                            m.events.c.status == "found",
                        )
                    )
                    buttons.append(
                        (
                            ("🟢" if ch["enabled"] else "⏸") + " @" + ch["name"] + f" · {count}",
                            "ch:" + str(ch["id"]),
                        )
                    )
            elif cmd == "profiles":
                text = "Выберите профиль для редактирования. Поиск идёт по всем."
                buttons = [
                    (("✓ " if x["id"] == p else "") + x["name"], "select:" + str(x["id"]))
                    for x in await rows(db, m.profiles, m.profiles.c.uid == u)
                ]
                buttons.extend(
                    [
                        ("＋ Новый", "new"),
                        ("Переименовать", "field:name"),
                        ("Удалить текущий", "delete"),
                    ]
                )
            elif cmd == "select":
                await profile(db, u, int(arg))
                await db.execute(update(m.users).where(m.users.c.id == u).values(active=int(arg)))
                text = "Профиль выбран."
            elif cmd == "delete":
                text = "Удалить профиль «" + f["name"] + "» и его статистику проверок?"
                buttons = [("Удалить", "erase:" + str(p))]
            elif cmd == "erase" and int(arg) == p:
                await db.execute(
                    delete(m.profiles).where(m.profiles.c.uid == u, m.profiles.c.id == p)
                )
                other = await one(db, m.profiles, m.profiles.c.uid == u)
                await db.execute(
                    update(m.users).where(m.users.c.id == u).values(active=other.get("id"))
                )
                text = "Профиль удалён."
            elif cmd in ("pause", "resume"):
                await db.execute(
                    update(m.users).where(m.users.c.id == u).values(paused=cmd == "pause")
                )
                text = "⏸ Пауза" if cmd == "pause" else "▶ Мониторинг возобновлён"
            elif cmd == "stats":
                text = await statistics(db, u, zone, user["paused"])
            elif cmd in ("history", "favorites"):
                t = m.sent if cmd == "history" else m.favorites
                offset = max(0, int(arg or 0))
                result = (
                    (
                        await db.execute(
                            select(m.jobs)
                            .join(t)
                            .where(t.c.uid == u, m.jobs.c.uid == u, m.jobs.c.hidden.is_(False))
                            .order_by(t.c.at.desc(), t.c.vid.desc())
                            .offset(offset)
                            .limit(9)
                        )
                    )
                    .mappings()
                    .all()
                )
                text = MENU[cmd] if result else "Список пуст."
                buttons = [
                    (x["data"]["title"][:55] or "Вакансия", "show:" + str(x["id"]))
                    for x in result[:8]
                ]
                if offset:
                    buttons.append(("←", cmd + ":" + str(offset - 8)))
                if len(result) > 8:
                    buttons.append(("→", cmd + ":" + str(offset + 8)))
            elif cmd == "blocked":
                text = "Нажмите на компанию, чтобы снять блокировку."
                buttons = [
                    (x["name"], "unblock:" + str(i))
                    for i, x in enumerate(await rows(db, m.blocked, m.blocked.c.uid == u))
                ]
            elif cmd == "unblock":
                x = (await rows(db, m.blocked, m.blocked.c.uid == u))[int(arg)]
                await db.execute(
                    delete(m.blocked).where(m.blocked.c.uid == u, m.blocked.c.name == x["name"])
                )
                text = "Блокировка снята."
            elif cmd in ("fav", "hide", "block", "show", "detail"):
                i = int(arg)
                job = await one(db, m.jobs, m.jobs.c.uid == u, m.jobs.c.id == i)
                if not job:
                    raise ValueError
                v = job["data"]
                cond = (m.favorites.c.uid == u, m.favorites.c.vid == i)
                if cmd == "fav":
                    if await one(db, m.favorites, *cond):
                        await db.execute(delete(m.favorites).where(*cond))
                        text = "Удалено из избранного."
                    else:
                        await db.execute(insert(m.favorites).values(uid=u, vid=i, at=now()))
                        text = "⭐ В избранном"
                elif cmd == "hide":
                    await db.execute(update(m.jobs).where(m.jobs.c.id == i).values(hidden=True))
                    await db.execute(delete(m.favorites).where(*cond))
                    text = "Вакансия скрыта."
                elif cmd == "block":
                    if not await one(
                        db, m.blocked, m.blocked.c.uid == u, m.blocked.c.name == v["company"]
                    ):
                        await db.execute(insert(m.blocked).values(uid=u, name=v["company"]))
                    text = "Компания скрыта во всех профилях."
                else:
                    text = v["description"] or v["title"] or v["url"]
            else:
                raise ValueError
        if cmd == "show":
            return await msg.answer(card(v, zone), parse_mode="HTML", reply_markup=actions(v, i))
        if cmd == "detail":
            for pos in range(0, len(text), 1900):
                await msg.answer(text[pos : pos + 1900])
            return
        await page(msg, text, buttons + HOME, 1 if cmd in ("history", "favorites") else 2)

    async def dispatch(msg, state, u, cmd, arg):
        if msg.chat.type != "private" or msg.chat.id != u or admins and u not in admins:
            return
        if time.monotonic() - limits.get(u, -100) < 0.25:
            return
        limits[u] = time.monotonic()
        try:
            await navigate(msg, state, u, cmd, arg)
        except (ValueError, KeyError, IndexError, OverflowError):
            await page(msg, "Проверьте формат значения или откройте нужный раздел заново.", NAV)
        except Exception as exc:
            logging.warning("Ошибка интерфейса (%s)", type(exc).__name__)
            await page(msg, "Операция не выполнена. Попробуйте ещё раз.")

    @r.message()
    async def message(message: Message, state: FSMContext):
        s = message.text or ""
        cmd = s.split()[0][1:].split("@")[0] if s.startswith("/") else "input"
        await dispatch(
            message,
            state,
            message.from_user.id,
            cmd if cmd in (*MENU, "input", "menu", "start", "help", "resume", "pause") else "help",
            s if cmd == "input" else "",
        )

    @r.callback_query()
    async def callback(query: CallbackQuery, state: FSMContext):
        await query.answer()
        cmd, _, arg = (query.data or "").partition(":")
        if isinstance(query.message, Message):
            await dispatch(query.message, state, query.from_user.id, cmd, arg)

    return r
