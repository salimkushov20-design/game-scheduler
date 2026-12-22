import httpx
import pytest

from telegram_worker import TelegramWorker, retry_delay


def client_for(handler):
    return httpx.Client(base_url="https://test.invalid/", transport=httpx.MockTransport(handler))


def test_ack_retry_does_not_resend():
    calls = []
    def api(req):
        calls.append(req.url.path)
        if req.method == "GET":
            return httpx.Response(200, json=[dict(notification_id=1, channel_id=2,
                                                  address="99", message="Game")])
        return httpx.Response(503 if len(calls) == 2 else 200)
    sends = []
    def telegram(req):
        sends.append(req.url.path)
        return httpx.Response(200)
    worker = TelegramWorker(client_for(api), client_for(telegram))
    with pytest.raises(httpx.HTTPStatusError):
        worker.deliver()
    assert worker.deliver()
    assert calls == ["/notify/pending", "/notify/delivered", "/notify/delivered"]
    assert sends == ["/sendMessage"]


def test_rate_limit_and_blocked_chat():
    paths = []
    def api(req):
        paths.append(req.url.path)
        return httpx.Response(200, json=[dict(notification_id=3, channel_id=4,
                                              address="99", message="Game")])
    statuses = iter([429, 403])
    worker = TelegramWorker(client_for(api), client_for(lambda req: httpx.Response(
        next(statuses), json={"parameters": {"retry_after": 17}})))
    with pytest.raises(httpx.HTTPStatusError) as error:
        worker.deliver()
    assert retry_delay(error.value) == 17
    assert worker.deliver()
    assert paths == ["/notify/pending", "/notify/pending", "/notify/channels/4/disable"]


def test_private_start_links_channel():
    import json
    links = []
    def api(req):
        if req.url.path == "/notify/link":
            links.append(json.loads(req.content))
        return httpx.Response(200, json=[])
    def telegram(req):
        if req.url.path == "/getUpdates":
            return httpx.Response(200, json={"result": [{"update_id": 11, "message": {
                "text": "/start ABC12345", "chat": {"type": "private", "id": 99}}}]})
        return httpx.Response(200)
    worker = TelegramWorker(client_for(api), client_for(telegram))
    worker.run_once()
    assert links == [{"code": "ABC12345", "address": "99", "kind": "telegram"}]
    assert worker.offset == 12
