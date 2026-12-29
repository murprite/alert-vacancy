from app.config import Settings
from app.sources.base import HTTP, clean, plain


def lookup(obj: dict, path: str):
    for part in path.split(".") if path else []:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


class Rabota:
    """Пути полей задаются по спецификации предоставленного партнёрского доступа."""

    def __init__(self, http: HTTP, c: Settings):
        self.http = http
        self.c = c

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        headers = {"Authorization": self.c.rabota_auth} if self.c.rabota_auth else {}
        data = (await self.http.get(self.c.rabota_url, headers=headers)).json()
        entries = data if isinstance(data, list) else lookup(data, self.c.rabota_items)
        if not isinstance(entries, list):
            raise TypeError("RABOTA_ITEMS")
        result = []
        for x in entries:
            v = {
                field: lookup(x, self.c.rabota_fields.get(field, field))
                for field in [
                    "id",
                    "title",
                    "url",
                    "description",
                    "company",
                    "published",
                    "city",
                    "country",
                    "low",
                    "high",
                    "currency",
                    "experience",
                    "employment",
                    "format",
                    "level",
                ]
            }
            if not v["title"] or not v["url"]:
                raise ValueError("RABOTA_FIELDS")
            v["description"] = plain(v["description"])
            result.append(clean(v))
        return result
