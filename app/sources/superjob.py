from app.config import Settings
from app.sources.base import HTTP, clean, plain


class SuperJob:
    def __init__(self, http: HTTP, c: Settings):
        self.http = http
        self.key = c.superjob_api_key
        self.pages = c.max_pages

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        result = {}
        for word in keywords or [""]:
            for page in range(self.pages):
                data = (
                    await self.http.get(
                        "https://api.superjob.ru/2.0/vacancies/",
                        headers={"X-Api-App-Id": self.key},
                        params={"keyword": word, "page": page, "count": 100},
                    )
                ).json()
                for x in data["objects"]:
                    result[x["id"]] = clean(
                        {
                            "id": x["id"],
                            "url": x["link"],
                            "title": x["profession"],
                            "description": plain(x.get("vacancyRichText") or x.get("candidat")),
                            "company": x.get("firm_name"),
                            "published": x.get("date_published"),
                            "city": (x.get("town") or {}).get("title"),
                            "low": x.get("payment_from") or None,
                            "high": x.get("payment_to") or None,
                            "currency": x.get("currency"),
                            "employment": (x.get("type_of_work") or {}).get("title"),
                            "experience": (x.get("experience") or {}).get("title"),
                        }
                    )
                if not data.get("more"):
                    break
        return list(result.values())
