import re
import unicodedata
from functools import lru_cache

from pymorphy3 import MorphAnalyzer


@lru_cache
def morph() -> MorphAnalyzer:
    return MorphAnalyzer()


@lru_cache(30000)
def lemma(word: str) -> str:
    if re.fullmatch("[а-я]+", word):
        return morph().parse(word)[0].normal_form.replace("ё", "е")
    return word


@lru_cache(1024)
def norm(text: str, exact: bool = False) -> str:
    words = re.findall(
        r"\.?[\w]+(?:\.[\w]+)*(?:\+\+|#)?",
        unicodedata.normalize("NFKC", text).casefold().replace("ё", "е").replace("_", " "),
    )
    return " ".join(words if exact else map(lemma, words))


def contains(text: str, key: str, exact: bool = False) -> bool:
    k = norm(key, exact)
    return bool(k and f" {k} " in f" {norm(text, exact)} ")


def match(v: dict, f: dict) -> list[str] | None:
    text = v["title"] + (" " if f.get("title_only") else " " + v.get("description", ""))
    mode = f.get("mode", "OR")
    if any(contains(text, k) for k in f.get("exclude", [])):
        return None
    keys = f.get("keywords", [])
    hits = [k for k in keys if contains(text, k, mode == "EXACT")]
    if not keys or (mode != "NOT" and (not hits or (mode == "AND" and len(hits) != len(keys)))):
        return None
    company = norm(v.get("company", ""), True)
    if company and company in {norm(x, True) for x in f.get("blocked", [])}:
        return None
    for field in ("city", "country", "format", "level", "employment", "experience"):
        if f.get(field) and not any(contains(v.get(field, ""), x) for x in f[field]):
            return None
    lo, hi = v.get("low"), v.get("high")
    if not (lo or hi):
        if not f.get("unknown", True):
            return None
    else:
        if f.get("currency") and v.get("currency") != f["currency"]:
            return None
        if hi and hi < f.get("minimum", 0) or lo and lo > f.get("maximum", 10**12):
            return None
    if f.get("since") and v.get("published", 0) < f["since"]:
        return None
    return hits
