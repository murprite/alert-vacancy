import asyncio
import re
import time
from datetime import UTC
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup
from dateutil.parser import parse


class Source(Protocol):
    async def fetch(self, keywords: list[str], since: int) -> list[dict]: ...


def plain(html: str) -> str:
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def stamp(s: str | int | None) -> int:
    if isinstance(s, int):
        return s
    if not s:
        return 0
    try:
        dt = parse(s)
        return int((dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp())
    except (ValueError, OverflowError):
        return 0


def clean(v: dict) -> dict:
    url = v["url"]
    if (
        not url
        or urlsplit(url).scheme not in ("http", "https")
        or not urlsplit(url).hostname
        or len(url) > 1800
    ):
        raise ValueError("url")
    v = {k: x for k, x in v.items() if x is not None and x != ""}
    v.setdefault("title", "")
    v.setdefault("description", "")
    v["id"] = str(v.get("id", url))
    v["published"] = stamp(v.get("published"))
    text = v["title"] + "\n" + v["description"]
    for field, label in {
        "company": "компания|работодатель",
        "city": "город|локация",
        "country": "страна",
        "experience": "опыт(?: работы)?",
        "employment": "занятость",
        "contacts": "контакты?|связь",
        "requirements": "требования",
    }.items():
        m = re.search(rf"(?:^|\n)[^\w\n]*(?:{label})\s*[:—-]\s*([^\n]+)", text, re.IGNORECASE)
        if m:
            v.setdefault(field, m[1].strip())
    if "contacts" not in v:
        found = re.findall(r"[\w.+-]*@[\w.-]+", text)
        if found:
            v["contacts"] = ", ".join(found)
    for key, options in {
        "format": {
            "гибрид": "гибрид|hybrid",
            "удалённо": "удал[её]н|remote",
            "офис": r"офис\b|офисе\b|on[- ]?site\b",
        },
        "level": {
            "Intern": r"intern(?:ship)?\b|стаж[её]р",
            "Junior": "junior|джун",
            "Middle": "middle|мидл",
            "Senior": "senior|сеньор",
        },
    }.items():
        for value, pat in options.items():
            if re.search(rf"\b(?:{pat})", text, re.IGNORECASE):
                v.setdefault(key, value)
    if not (v.get("low") or v.get("high")):
        n = r"(\d{1,3}(?:[ \xa0]\d{3})+|\d{1,8})"
        m = re.search(
            r"(от|до)?\s*"
            + n
            + r"\s*(?:[kк]\s*)?(?:[-—–]|до)\s*"
            + n
            + r"\s*([kк]|тыс\.?)?\s*(₽|руб|RUB|USD|\$|EUR|€)",
            text,
            re.IGNORECASE,
        )
        single = re.search(
            r"(от|до)?\s*" + n + r"\s*()([kк]|тыс\.?)?\s*(₽|руб|RUB|USD|\$|EUR|€)",
            text,
            re.IGNORECASE,
        )
        m = m or single
        if m:
            a, b = [int("".join((x or m[2]).split())) * (1000 if m[4] else 1) for x in (m[2], m[3])]
            if (m[1] or "").lower() != "до":
                v["low"] = a
            if (m[1] or "").lower() != "от" or m[3]:
                v["high"] = b
            v["currency"] = m[5]
    if v.get("currency"):
        c = v["currency"].upper()
        v["currency"] = {"РУБ": "RUB", "RUR": "RUB", "₽": "RUB", "$": "USD", "€": "EUR"}.get(c, c)
    for k in ("low", "high"):
        if k in v:
            v[k] = int(v[k])
    return v


class HTTP:
    def __init__(self, client: httpx.AsyncClient, gap: float = 1.1):
        self.client = client
        self.lock = asyncio.Lock()
        self.gap = gap
        self.next = 0.0

    async def get(self, url: str, **kwargs) -> httpx.Response:
        async with self.lock:
            for i in range(4):
                await asyncio.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + self.gap
                try:
                    r = await self.client.get(url, **kwargs)
                    if r.status_code == 429:
                        wait = r.headers.get("Retry-After", "60")
                        delay = (
                            int(wait) if wait.isdigit() else max(60, stamp(wait) - int(time.time()))
                        )
                        self.next = time.monotonic() + delay
                        if delay > 15:
                            r.raise_for_status()
                    if r.status_code < 500 and r.status_code != 429 or i == 3:
                        return r.raise_for_status()
                except httpx.TransportError:
                    if i == 3:
                        raise
                await asyncio.sleep(2**i)
        raise RuntimeError
