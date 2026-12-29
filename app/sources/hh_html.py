"""Чтение публичной HTML-выдачи и структурированных данных JobPosting."""

import asyncio
import json
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from app.config import Settings
from app.sources.base import clean, plain


class AccessStopped(RuntimeError):
    """Продолжение запросов требует проверки доступа владельцем."""


def permitted(url: str) -> bool:
    parsed = urlsplit(url)
    return bool(
        parsed.scheme == "https"
        and re.fullmatch(r"(?:[a-z0-9-]+\.)*hh\.ru", parsed.netloc)
        and re.fullmatch(r"/(?:search/vacancy|vacancy/\d+)/?", parsed.path)
    )


def listing(soup: BeautifulSoup, base: str) -> tuple[dict[str, str], bool]:
    links = {}
    for tag in soup.select('[data-qa="serp-item__title"][href]'):
        url = urljoin(base, tag["href"]).split("?")[0].split("#")[0].rstrip("/")
        if permitted(url) and "/search/" not in url:
            links[url.rsplit("/", 1)[1]] = url
    if (
        not links
        and not soup.select_one(
            '[data-qa="vacancy-serp__no-search-result"], [data-qa="bloko-header-3"]'
        )
        and "ничего не найдено" not in soup.get_text(" ", strip=True).lower()
    ):
        raise ValueError("HH listing")
    return links, bool(soup.select_one('[data-qa="pager-next"]'))


def detail(soup: BeautifulSoup, url: str, vid: str) -> dict:
    job = {}
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            candidate = json.loads(script.get_text())
        except ValueError:
            continue
        if isinstance(candidate, dict) and candidate.get("@type") == "JobPosting":
            job = candidate
            break

    def field(name: str) -> str:
        node = soup.find(attrs={"data-qa": name})
        return node.get_text(" ", strip=True) if node else ""

    def obj(value):
        if isinstance(value, list) and value:
            value = value[0]
        return value if isinstance(value, dict) else {}

    title = job.get("title") or field("vacancy-title")
    if not title:
        raise ValueError("HH vacancy")
    address = obj(obj(job.get("jobLocation")).get("address"))
    salary = obj(job.get("baseSalary"))
    amount = obj(salary.get("value"))
    country = address.get("addressCountry")
    if isinstance(country, dict):
        country = country.get("name")
    employment = job.get("employmentType")
    if isinstance(employment, list):
        employment = ", ".join(employment)
    kinds = {
        "FULL_TIME": "Полная занятость",
        "PART_TIME": "Частичная занятость",
        "INTERN": "Стажировка",
        "TEMPORARY": "Временная работа",
    }
    mode = field("vacancy-hiring-formats")
    if job.get("jobLocationType") == "TELECOMMUTE" or "удал" in mode.lower():
        mode = "удалённо"
    elif "гибрид" in mode.lower():
        mode = "гибрид"
    elif "на месте" in mode.lower():
        mode = "офис"
    else:
        mode = ""
    return clean(
        {
            "id": vid,
            "url": url,
            "title": title,
            "published": job.get("datePosted"),
            "company": obj(job.get("hiringOrganization")).get("name")
            or field("vacancy-company-name"),
            "description": plain(job.get("description")) or field("vacancy-description"),
            "city": address.get("addressLocality"),
            "country": {"RU": "Россия", "KZ": "Казахстан", "BY": "Беларусь"}.get(country, country),
            "low": amount.get("minValue", amount.get("value")),
            "high": amount.get("maxValue", amount.get("value")),
            "currency": salary.get("currency"),
            "experience": field("vacancy-experience"),
            "employment": kinds.get(employment, employment),
            "format": mode,
        }
    )


class HHHtml:
    def __init__(self, client: httpx.AsyncClient, c: Settings):
        self.client = client
        self.pages = c.max_pages
        self.gap = max(2.0, c.request_gap)
        self.lock = asyncio.Lock()
        self.cache = OrderedDict()
        self.next = 0.0
        self.stopped = False
        self.base = "https://hh.ru/search/vacancy"

    async def page(self, url: str) -> tuple[BeautifulSoup, str]:
        async with self.lock:
            for attempt in range(5):
                if self.stopped or not permitted(url):
                    raise AccessStopped
                await asyncio.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + self.gap
                try:
                    r = await self.client.get(url, follow_redirects=False)
                except httpx.TransportError:
                    if attempt >= 2:
                        raise
                    self.next += 2**attempt
                    continue
                if r.is_redirect:
                    target = urljoin(url, r.headers.get("location", ""))
                    if not permitted(target) or urlsplit(target).path != urlsplit(url).path:
                        self.stopped = True
                        raise AccessStopped
                    url = target
                    continue
                if r.status_code in (401, 403, 429):
                    self.stopped = True
                    raise AccessStopped
                if r.status_code >= 500 and attempt < 2:
                    self.next += 2**attempt
                    continue
                r.raise_for_status()
                soup = await asyncio.to_thread(BeautifulSoup, r.text, "html.parser")
                if soup.select_one(
                    'form[action*="captcha"], input[name*="captcha"], [data-qa="captcha"]'
                ) or (
                    soup.title
                    and re.search("captcha|капча|вы не робот", soup.title.get_text(), re.I)
                ):
                    self.stopped = True
                    raise AccessStopped
                return soup, url
        raise RuntimeError("HH redirects")

    async def stream(self, keywords: list[str], since: int) -> AsyncIterator[dict]:
        seen = set()
        for word in keywords or [""]:
            for page in range(self.pages):
                params = {"text": word, "order_by": "publication_time", "page": page}
                soup, base = await self.page(str(httpx.URL(self.base, params=params)))
                self.base = base.split("?")[0]
                links, more = listing(soup, base)
                del soup
                for vid, url in links.items():
                    if vid in seen:
                        continue
                    seen.add(vid)
                    if vid not in self.cache:
                        try:
                            doc, link = await self.page(url)
                        except httpx.HTTPStatusError as exc:
                            if exc.response.status_code in (404, 410):
                                continue
                            raise
                        self.cache[vid] = detail(doc, link, vid)
                        del doc
                        if len(self.cache) > 1500:
                            self.cache.popitem(last=False)
                    item = self.cache[vid]
                    if not item["published"] or item["published"] >= since:
                        yield item
                if not more:
                    break

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        return [v async for v in self.stream(keywords, since)]
