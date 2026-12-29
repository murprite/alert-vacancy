import re
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import NAMES
from app.services.filters import norm
from app.sources.telegram import channel

MENU = {
    "search": "🔎 Найти вакансии",
    "keywords": "🔑 Ключевые слова",
    "exclude": "🚫 Минус-слова",
    "filters": "⚙️ Фильтры",
    "sources": "📡 Источники",
    "channels": "📢 Telegram-каналы",
    "favorites": "⭐ Избранное",
    "history": "📋 История",
    "stats": "📊 Статистика",
    "notifications": "🔔 Уведомления",
    "profiles": "👤 Мои профили",
    "settings": "⚙️ Настройки",
}
COMMANDS = {
    "start": "Начать",
    "menu": "Главное меню",
    **MENU,
    "pause": "Пауза",
    "resume": "Продолжить",
    "help": "Справка",
}
FIELDS = {
    "name": "Название профиля",
    "keywords": "Ключевые слова",
    "exclude": "Минус-слова",
    "city": "Город",
    "country": "Страна",
    "format": "Формат работы",
    "salary": "Зарплата",
    "sources": "Источники",
    "channels": "Telegram-каналы",
    "daily": "Время подборки",
    "quiet": "Не беспокоить",
    "level": "Уровень",
    "experience": "Опыт",
    "employment": "Занятость",
    "mode": "Режим поиска",
    "title_only": "Только заголовок",
    "unknown": "Без зарплаты",
    "since": "Дата публикации от",
    "companies": "Исключённые компании",
}
STEPS = [
    "name",
    "keywords",
    "exclude",
    "city",
    "format",
    "salary",
    "sources",
    "channels",
    "daily",
    "quiet",
]
FILTERS = [
    "city",
    "country",
    "format",
    "salary",
    "unknown",
    "level",
    "experience",
    "employment",
    "mode",
    "title_only",
    "since",
    "companies",
]
OPTIONS = {
    "format": ["удалённо", "офис", "гибрид"],
    "mode": ["OR", "AND", "NOT", "EXACT"],
    "level": ["Intern", "Junior", "Middle", "Senior"],
    "unknown": ["Да", "Нет"],
    "title_only": ["Да", "Нет"],
}
HINT = {
    "keywords": "Например, Python, C++, аналитик данных",
    "exclude": "Например, Senior, волонтёрство",
    "salary": "Минимум, максимум и валюта через пробел. Пример 100000 250000 RUB. Знак * убирает границу или валюту.",
    "sources": "Выберите кнопками и нажмите «Готово».",
    "channels": "Укажите @username или https://t.me/username. Можно несколько через запятую.",
    "daily": "Введите ЧЧ:ММ для ежедневной подборки. Без подборки уведомления приходят сразу.",
    "quiet": "Введите интервал, например 22:00-08:00.",
    "since": "ГГГГ-ММ-ДД",
    "mode": "OR — любое слово, AND — все, EXACT — любая точная фраза, NOT — только исключения. Минус-слова действуют всегда.",
    "experience": "Как в вакансии, например от 1 года до 3 лет",
    "employment": "Например, полная занятость",
}


def display(f: dict, k: str, zone: ZoneInfo) -> str:
    if k == "salary":
        return " ".join(str(f.get(x, "*")) for x in ("minimum", "maximum", "currency"))
    v = f.get(k, {"mode": "OR", "unknown": True, "title_only": False}.get(k))
    if isinstance(v, bool):
        return "Да" if v else "Нет"
    if k == "since" and v:
        return datetime.fromtimestamp(v, zone).date().isoformat()
    if k == "sources":
        return ", ".join(NAMES.get(x, x) for x in v or []) or "—"
    if isinstance(v, list):
        return ", ".join(v) or "—"
    return str(v or "—")


def edit(f: dict, k: str, s: str, zone: ZoneInfo) -> dict:
    d = f.copy()
    s = s.strip()
    if not s or len(s) > 1000 or k not in FIELDS:
        raise ValueError
    if k == "salary":
        for x in ("minimum", "maximum", "currency"):
            d.pop(x, None)
        if s == "-":
            return d
        a, b, c = s.upper().split()
        if a != "*":
            d["minimum"] = int(a)
        if b != "*":
            d["maximum"] = int(b)
        if not 0 <= d.get("minimum", 0) <= d.get("maximum", 10**10) <= 10**10:
            raise ValueError
        if c != "*":
            if not re.fullmatch("[A-Z]{3}", c):
                raise ValueError
            d["currency"] = c
    elif s == "-" and k not in ("keywords", "name", "sources"):
        d.pop(k, None)
    elif k == "name":
        if len(s) > 45 or not norm(s):
            raise ValueError
        d[k] = s
    elif k == "since":
        dt = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=zone)
        if dt.year < 1971:
            raise ValueError
        d[k] = int(dt.timestamp())
    elif k in ("daily", "quiet"):
        times = s.split("-")
        if len(times) != (2 if k == "quiet" else 1) or len(set(times)) != len(times):
            raise ValueError
        for t in times:
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t):
                raise ValueError
        d[k] = times if k == "quiet" else s
    elif k in ("unknown", "title_only", "mode"):
        if s not in OPTIONS[k]:
            raise ValueError
        d[k] = s if k == "mode" else s == "Да"
    else:
        values = list(
            dict.fromkeys(
                x.strip()
                for x in re.split(r"[\s,;]+" if k == "channels" else r"[,;\n]", s)
                if x.strip()
            )
        )
        if not 1 <= len(values) <= 20 or any(len(x) > 80 or not norm(x) for x in values):
            raise ValueError
        if k == "channels":
            values = list(dict.fromkeys(map(channel, values)))
        if k == "sources" and set(values) - NAMES.keys():
            raise ValueError
        d[k] = values
    return d
