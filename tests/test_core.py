import httpx
import pytest

from app.config import Settings
from app.database.store import Store, now, register, rows, save_profile
from app.services.filters import match
from app.services.search import Search
from app.sources.base import HTTP, clean
from app.sources.hh import HH
from migrations import v001 as m


@pytest.mark.asyncio
async def test_restart(tmp_path):
    url = "sqlite+aiosqlite:///" + (tmp_path / "test.db").as_posix()

    def respond(request):
        item = {
            "id": "1",
            "name": "Python",
            "alternate_url": "https://hh.ru/vacancy/1",
            "published_at": now(),
            "description": "<b>Django</b>",
        }
        return httpx.Response(
            200,
            json={"items": [item], "pages": 1} if request.url.path.endswith("vacancies") else item,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        for i in range(2):
            store = Store(url)
            await store.migrate()
            if not i:
                async with store.transaction() as db:
                    for u in (1, 2):
                        await register(db, u)
                        await save_profile(
                            db, u, {"name": "A", "keywords": ["Python"], "sources": ["hh", "bad"]}
                        )
            search = Search(store, {"hh": HH(HTTP(client, 0), Settings(_env_file=None))})
            assert await search.run() == (0 if i else 2, 2)
            async with store.transaction() as db:
                assert len(await rows(db, m.queue)) == 2
            await store.engine.dispose()


@pytest.mark.parametrize(
    "f,expected",
    [
        ({"keywords": ["разработчик"]}, True),
        ({"keywords": ["Java"]}, False),
        ({"keywords": ["python", "java"], "mode": "AND"}, False),
        ({"keywords": ["python", "java"], "mode": "OR"}, True),
        ({"keywords": ["c++"], "exclude": ["junior"]}, False),
        ({"keywords": ["C"]}, False),
        ({"keywords": ["python"], "minimum": 250000}, False),
        ({"keywords": ["python"], "format": ["удалённо"]}, True),
        ({"keywords": ["разработчик"], "mode": "EXACT"}, False),
    ],
)
def test_match(f, expected):
    v = clean(
        {
            "title": "Junior PYTHON для разработчиков",
            "description": "JavaScript C++ удаленно 150 000–200 000 ₽",
            "url": "https://example.org",
        }
    )
    assert (match(v, f) is not None) == expected
