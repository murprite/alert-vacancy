import httpx
import pytest

from app.config import Settings
from app.sources.hh_html import AccessStopped, HHHtml


@pytest.mark.asyncio
async def test_html():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.host == "hh.ru":
            return httpx.Response(
                302, headers={"Location": str(req.url.copy_with(host="spb.hh.ru"))}
            )
        if req.url.path == "/search/vacancy":
            return httpx.Response(
                200,
                text='<a data-qa="serp-item__title" href="/vacancy/123?utm_source=x">Python</a>',
            )
        return httpx.Response(
            200,
            text="""<script type="application/ld+json">
            {"@type":"JobPosting","title":"Python","description":"<b>Backend</b>",
            "datePosted":"2026-01-02T10:00:00+03:00","hiringOrganization":{"name":"Dev"}}
            </script>""",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        src = HHHtml(client, Settings(_env_file=None, hh_html=True))
        src.gap = 0
        result = await src.fetch(["Python"], 0)
        assert result[0]["description"] == "Backend"
        assert result[0]["company"] == "Dev" and result[0]["published"]
        assert not await src.fetch(["Python"], 9999999999)
        assert calls.count("/vacancy/123") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429, 200])
async def test_stop(status):
    calls = []

    def handler(req):
        calls.append(req.url)
        return httpx.Response(status, text='<form action="/captcha"></form>')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        src = HHHtml(client, Settings(_env_file=None))
        for _ in range(2):
            with pytest.raises(AccessStopped):
                await src.fetch(["Python"], 0)
        assert len(calls) == 1
