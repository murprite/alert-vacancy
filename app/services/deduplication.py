import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from rapidfuzz.fuzz import ratio

from app.services.filters import norm


def identity(v: dict) -> dict:
    u = urlsplit(v["url"])
    query = urlencode(
        sorted((k, x) for k, x in parse_qsl(u.query) if not k.startswith("utm_") and k != "from")
    )
    url = urlunsplit(("", u.netloc.lower(), u.path.rstrip("/"), query, ""))
    if v.get("channel"):
        url += "#" + v["id"].split("/")[-1]
    body = norm(v["description"], True)
    title = norm(v["title"], True)
    company = norm(v.get("company", ""), True)
    return {
        "link": url,
        "body": body,
        "title": title,
        "company": company,
        "digest": hashlib.sha256((title + "|" + body).encode()).hexdigest(),
    }


def similar(a: dict, b: dict) -> bool:
    if a["link"] == b["link"]:
        return True
    if a["company"] and b["company"] and a["company"] != b["company"]:
        return False
    if a["digest"] == b["digest"] and (a["company"] and b["company"] or len(a["body"]) >= 40):
        return True
    if not a["body"] or not b["body"]:
        return False
    return ratio(a["title"], b["title"]) >= 85 and ratio(a["body"], b["body"]) >= (
        80 if a["company"] and b["company"] else 95
    )
