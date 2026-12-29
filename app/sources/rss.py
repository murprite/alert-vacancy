from defusedxml.ElementTree import fromstring

from app.sources.base import HTTP, clean, plain


def parse_feed(content: bytes) -> list[dict]:
    root = fromstring(content)
    for el in root.iter():
        el.tag = el.tag.split("}")[-1]
    if root.tag not in ("rss", "feed", "RDF"):
        raise ValueError("RSS/Atom")
    out = []
    for x in root.iter():
        if x.tag not in ("item", "entry"):
            continue

        def field(*names, entry=x):
            return next((entry.findtext(k) for k in names if entry.findtext(k)), "")

        url = field("link") or next(
            (
                link.get("href")
                for link in x.findall("link")
                if link.get("rel", "alternate") == "alternate"
            ),
            None,
        )
        if not url:
            continue
        try:
            out.append(
                clean(
                    {
                        "url": url,
                        "title": plain(field("title")),
                        "published": field("pubDate", "published", "updated", "date"),
                        "description": plain(field("encoded", "content", "description", "summary")),
                    }
                )
            )
        except ValueError:
            continue
    return out


class RSS:
    def __init__(self, http: HTTP, urls: str):
        self.http = http
        self.urls = [u.strip() for u in urls.split(",")]

    async def fetch(self, keywords: list[str], since: int) -> list[dict]:
        result = []
        for url in self.urls:
            if not url.startswith("https://"):
                raise ValueError
            result.extend(parse_feed((await self.http.get(url)).content))
        return result
