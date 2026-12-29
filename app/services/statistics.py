from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.database.store import rows
from migrations import v001 as m


async def statistics(db, u: int, zone, paused: bool) -> str:
    dt = datetime.now(zone)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    days = [midnight, midnight - timedelta(days=6), midnight - timedelta(days=29)]
    observed = await rows(db, m.events, m.events.c.uid == u, m.events.c.at >= days[-1].timestamp())
    found = [x for x in observed if x["status"] == "found"]
    counts = [sum(x["at"] >= d.timestamp() for x in found) for d in days]
    today = Counter(x["status"] for x in observed if x["at"] >= days[0].timestamp())

    async def count(t):
        return await db.scalar(select(func.count()).select_from(t).where(t.c.uid == u))

    last = await db.scalar(
        select(func.max(m.checks.c.at))
        .select_from(m.checks.join(m.profiles))
        .where(m.profiles.c.uid == u)
    )

    def top(items):
        return ", ".join(f"{k} ({v})" for k, v in Counter(items).most_common(5)) or "—"

    return (
        "📊 Статистика\nНайдено сегодня / 7 / 30 дней — "
        + " / ".join(map(str, counts))
        + f"\nСегодня проверено {today.total()}, отсеяно {today['filtered']}, дублей {today['duplicate']}"
        + f"\nВсего доставлено вакансий {await count(m.sent)}, в избранном {await count(m.favorites)}, в очереди {await count(m.queue)}"
        + "\nЗа 30 дней\n📡 "
        + top(x["source"] for x in found)
        + "\n🔑 "
        + top(k for x in found for k in x["data"])
        + "\nПоследняя проверка — "
        + (datetime.fromtimestamp(last, zone).strftime("%d.%m %H:%M") if last else "—")
        + ("\n⏸ Пауза" if paused else "\n🟢 Мониторинг включён")
    )
