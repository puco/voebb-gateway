from email.header import decode_header, make_header

import httpx

from gateway.notify import Notifier


async def test_ntfy_sends_unicode_and_webhook_failure_keeps_other_channel(caplog):
    title = "📚 VÖBB – due soon"

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "ha.example":
            return httpx.Response(503)
        assert str(make_header(decode_header(request.headers["Title"]))) == title
        assert request.content.decode() == "Fällig am Montag"
        return httpx.Response(429)

    notifier = Notifier(
        ha_webhook_url="https://ha.example/secret-webhook", ntfy_url="https://ntfy.example/topic"
    )
    await notifier.aclose()
    notifier._http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        await notifier.send("due_soon", title, "Fällig am Montag")
    finally:
        await notifier.aclose()
    assert "HA webhook failed: HTTP 503" in caplog.text
    assert "ntfy failed: HTTP 429" in caplog.text
    assert "secret-webhook" not in caplog.text
