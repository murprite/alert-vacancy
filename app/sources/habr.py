from app.sources.base import HTTP
from app.sources.rss import RSS


class Habr(RSS):
    def __init__(self, http: HTTP, url: str):
        super().__init__(http, url)
        self.urls = [url]

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        jobs = await super().fetch(keywords, since)
        for job in jobs:
            title, separator, company = job["title"].rpartition(" в компании ")
            if separator:
                job.update(title=title, company=company)
        return jobs
