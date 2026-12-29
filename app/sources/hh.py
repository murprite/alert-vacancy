from collections.abc import AsyncIterator

import httpx

from app.config import Settings
from app.sources.base import HTTP, clean, plain, stamp


def convert(item: dict) -> dict:
    s = item.get("salary") or {}
    snippet = item.get("snippet") or {}
    formats = {"REMOTE": "удалённо", "ON_SITE": "офис", "HYBRID": "гибрид"}
    return clean(
        {
            "id": item["id"],
            "title": item["name"],
            "company": (item.get("employer") or {}).get("name"),
            "url": item["alternate_url"],
            "published": item.get("published_at"),
            "description": plain(
                item.get("description") or " ".join(x for x in snippet.values() if x)
            ),
            "city": (item.get("area") or {}).get("name"),
            "low": s.get("from"),
            "high": s.get("to"),
            "currency": s.get("currency"),
            "experience": (item.get("experience") or {}).get("name"),
            "employment": (item.get("employment") or {}).get("name"),
            "format": ", ".join(
                formats[x["id"]] for x in item.get("work_format") or [] if x["id"] in formats
            ),
        }
    )


class HH:
    def __init__(self, http: HTTP, c: Settings):
        self.http = http
        self.headers = {
            "User-Agent": c.hh_user_agent,
            "Authorization": "Bearer " + c.hh_access_token,
        }
        self.pages = c.max_pages

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        return [v async for v in self.stream(keywords, since)]

    async def stream(self, keywords: list[str], since: int) -> AsyncIterator[dict]:
        result = set()
        for word in keywords or [""]:
            for page in range(self.pages):
                params = {"order_by": "publication_time", "page": page, "per_page": 100}
                if word:
                    params["text"] = word
                data = (
                    await self.http.get(
                        "https://api.hh.ru/vacancies", headers=self.headers, params=params
                    )
                ).json()
                for item in data["items"]:
                    if stamp(item.get("published_at")) < since:
                        continue
                    if item["id"] not in result:
                        try:
                            full = (
                                await self.http.get(
                                    "https://api.hh.ru/vacancies/" + str(int(item["id"])),
                                    headers=self.headers,
                                )
                            ).json()
                        except httpx.HTTPStatusError as exc:
                            if exc.response.status_code == 404:
                                continue
                            raise
                        result.add(item["id"])
                        yield convert(full)
                if (
                    page + 1 >= data["pages"]
                    or not data["items"]
                    or stamp(data["items"][-1].get("published_at")) < since
                ):
                    break
