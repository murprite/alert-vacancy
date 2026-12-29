"""Чтение личной рассылки автопоиска HH без запросов к сайту."""

import asyncio
import imaplib
import re
import ssl
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from app.config import Settings
from app.sources.base import clean, stamp


def vacancy_id(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in ("https", "http") or not (
            host == "hh.ru" or host.endswith(".hh.ru")
        ):
            return ""
        found = re.fullmatch(r"/vacancy/(\d+)/?", parts.path)
        if found:
            return found[1]
        for values in parse_qs(parts.query).values():
            for value in values:
                match = re.match(r"https?://(?:[\w-]+\.)*hh\.ru/vacancy/(\d+)(?:[/?#]|$)", value)
                if match:
                    return match[1]
    except ValueError:
        return ""
    return ""


def parse_mail(raw: bytes, received: int) -> list[dict]:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    domain = parseaddr(str(message.get("From", "")))[1].lower().partition("@")[2]
    if domain != "hh.ru" and not domain.endswith(".hh.ru"):
        return []
    body = message.get_body(preferencelist=("html", "plain"))
    if not body:
        return []
    content = body.get_content()
    result = {}

    def add(vid: str, title: str, text: str) -> None:
        if not vid or not title or vid in result:
            return
        if title.lower() in {"откликнуться", "смотреть", "подробнее", "открыть вакансию"}:
            return
        result[vid] = clean(
            {
                "id": vid,
                "title": title[:240],
                "description": text[:3000],
                "url": f"https://hh.ru/vacancy/{vid}",
                "received": received,
            }
        )

    if body.get_content_type() == "text/html":
        soup = BeautifulSoup(content, "html.parser")
        for a in soup.select("a[href]"):
            vid = vacancy_id(a["href"])
            if not vid:
                continue
            title = a.get_text(" ", strip=True)
            text = title
            # Не смешиваем соседние вакансии и служебные ссылки письма.
            for parent in a.find_parents(["td", "tr", "div", "article", "li", "table"], limit=6):
                links = parent.select("a[href]")
                if any(vacancy_id(link["href"]) != vid for link in links):
                    break
                fragment = parent.get_text("\n", strip=True)
                if len(fragment) > 3000:
                    break
                text = fragment
            add(vid, title, text)
    else:
        previous = ""
        for line in content.splitlines():
            match = re.search(r"https?://[^\s<>]+", line)
            if match:
                title = line[: match.start()].strip(" \t—:-") or previous
                add(vacancy_id(match[0].rstrip(").,")), title, title)
                previous = ""
            elif line.strip():
                previous = line.strip()
    return list(result.values())


class HHMail:
    def __init__(self, c: Settings):
        self.c = c
        self.lock = asyncio.Lock()

    @property
    def owner(self) -> int:
        return self.c.hh_mail_owner_id

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        async with self.lock:
            return await asyncio.to_thread(self.read, since)

    def read(self, since: int) -> list[dict]:
        c = self.c
        if not re.fullmatch(r"[a-zA-Z0-9._/-]+", c.hh_imap_folder):
            raise ValueError("HH_IMAP_FOLDER")
        day = datetime.fromtimestamp(max(0, since - 86400), UTC)
        month = [
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ][day.month - 1]
        with imaplib.IMAP4_SSL(
            c.hh_imap_host, 993, ssl_context=ssl.create_default_context(), timeout=20
        ) as box:
            box.login(c.hh_imap_user, c.hh_imap_password)
            if box.select(c.hh_imap_folder, readonly=True)[0] != "OK":
                raise ValueError("HH_IMAP_FOLDER")
            status, data = box.uid(
                "search",
                None,
                "SINCE",
                f"{day.day:02}-{month}-{day.year}",
                "FROM",
                "hh.ru",
                "SMALLER",
                "3000000",
            )
            if status != "OK":
                raise RuntimeError("IMAP SEARCH")
            jobs = {}
            for uid in reversed(data[0].split()):
                status, parts = box.uid("fetch", uid, "(INTERNALDATE BODY.PEEK[])")
                if status != "OK":
                    raise RuntimeError("IMAP FETCH")
                for part in parts:
                    if not isinstance(part, tuple):
                        continue
                    match = re.search(rb'INTERNALDATE "([^"]+)"', part[0])
                    if not match:
                        continue
                    received = stamp(match[1].decode("ascii"))
                    if received < since:
                        continue
                    for job in parse_mail(part[1], received):
                        jobs.setdefault(job["id"], job)
            return list(jobs.values())
