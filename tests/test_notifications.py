from secrets import token_urlsafe
from datetime import datetime, timezone

from database import get_db
from main import app
from notifications import generate_notifications
from test_api import client, setup, signup, submit_both  # noqa: F401

UTC = timezone.utc


def run_generate(now):
    """Запускает генерацию на той же базе, что и тестовый клиент."""
    db = next(app.dependency_overrides[get_db]())
    try:
        return generate_notifications(db, now)
    finally:
        db.close()


def confirm(client, s):
    submit_both(client, s)
    r = client.post(f"/events/{s['eid']}/confirm",
                    json={"start": "2030-01-04T19:00:00Z"},
                    headers=s["anya"])
    assert r.status_code == 200


def inbox(client, headers, **params):
    r = client.get("/me/notifications", headers=headers, params=params)
    assert r.status_code == 200
    return r.json()


def test_no_notifications_before_confirm(client, setup):
    submit_both(client, setup)
    assert run_generate(datetime(2030, 1, 1, tzinfo=UTC)) == 0
    assert inbox(client, setup["boris"]) == []


def test_confirmation_notifies_everyone_once(client, setup):
    confirm(client, setup)
    assert run_generate(datetime(2030, 1, 1, tzinfo=UTC)) == 2

    for who in ("anya", "boris"):
        items = inbox(client, setup[who])
        assert [n["kind"] for n in items] == ["confirmed"]
        # 19:00 UTC = 22:00 по Москве (пояс по умолчанию)
        assert "04.01.2030 22:00" in items[0]["message"]

    # повторный запуск дублей не создаёт
    assert run_generate(datetime(2030, 1, 1, tzinfo=UTC)) == 0


def test_reminder_windows(client, setup):
    confirm(client, setup)
    assert run_generate(datetime(2030, 1, 1, tzinfo=UTC)) == 2
    # за 23,5 часа до начала
    assert run_generate(datetime(2030, 1, 3, 19, 30, tzinfo=UTC)) == 2
    assert run_generate(datetime(2030, 1, 3, 19, 31, tzinfo=UTC)) == 0
    # за полчаса до начала
    assert run_generate(datetime(2030, 1, 4, 18, 30, tzinfo=UTC)) == 2
    # после начала напоминаний нет
    assert run_generate(datetime(2030, 1, 4, 20, 0, tzinfo=UTC)) == 0

    kinds = {n["kind"] for n in inbox(client, setup["boris"])}
    assert kinds == {"confirmed", "reminder_24h", "reminder_1h"}


def test_cancel_notifies(client, setup):
    confirm(client, setup)
    run_generate(datetime(2030, 1, 1, tzinfo=UTC))
    r = client.post(f"/events/{setup['eid']}/cancel", headers=setup["anya"])
    assert r.status_code == 200

    assert run_generate(datetime(2030, 1, 1, tzinfo=UTC)) == 2
    kinds = {n["kind"] for n in inbox(client, setup["boris"])}
    assert "cancelled" in kinds


def test_read_and_unread_filter(client, setup):
    confirm(client, setup)
    run_generate(datetime(2030, 1, 1, tzinfo=UTC))
    run_generate(datetime(2030, 1, 3, 19, 30, tzinfo=UTC))

    items = inbox(client, setup["boris"])
    assert len(items) == 2 and not any(n["read"] for n in items)

    r = client.post(f"/me/notifications/{items[0]['id']}/read",
                    headers=setup["boris"])
    assert r.status_code == 200 and r.json()["read"] is True
    assert len(inbox(client, setup["boris"], unread_only=True)) == 1

    # чужое уведомление прочитать нельзя
    r = client.post(f"/me/notifications/{items[0]['id']}/read",
                    headers=setup["anya"])
    assert r.status_code == 404

    r = client.post("/me/notifications/read-all", headers=setup["boris"])
    assert r.json() == {"marked": 1}
    assert inbox(client, setup["boris"], unread_only=True) == []


def test_notifications_require_token(client):
    assert client.get("/me/notifications").status_code == 401

def test_telegram_delivery_lifecycle(client, setup, monkeypatch):
    key = token_urlsafe(32)
    monkeypatch.setenv("NOTIFY_SERVICE_KEY", key)
    service = {"X-Service-Key": key}
    channels = "/me/notifications/channels/telegram"
    code = client.post(channels + "/link-code", headers=setup["anya"]).json()["code"]
    link = {"kind": "telegram", "address": "123", "code": code}
    assert client.post("/notify/link", json=link).status_code == 401
    assert client.post("/notify/link", headers=service, json=link).status_code == 200
    assert client.post("/notify/link", headers=service, json=link).status_code == 404
    confirm(client, setup)
    run_generate(datetime(2030, 1, 4, 18, 30, tzinfo=UTC))
    pending = "/notify/pending?kind=telegram"
    items = client.get(pending, headers=service).json()
    assert len(items) == 2
    for item in items:
        assert item["address"] == "123"
        delivery = {key: item[key] for key in ("channel_id", "notification_id")}
        for _ in range(2):
            assert client.post("/notify/delivered", headers=service,
                               json=delivery).status_code == 200
    assert client.get(pending, headers=service).json() == []

    client.post(f"/events/{setup['eid']}/cancel", headers=setup["anya"])
    run_generate(datetime(2030, 1, 4, 18, 35, tzinfo=UTC))
    cancelled = client.get(pending, headers=service).json()
    assert len(cancelled) == 1


def test_response_lifecycle(client, setup):
    path = f"/events/{setup['eid']}"
    anya, boris = setup["anya"], setup["boris"]
    def states():
        return client.get(path + "/responses", headers=anya).json()
    assert [r["availability"] for r in states()] == ["pending", "pending"]
    assert client.put(path + "/attendance", headers=anya,
                      json={"attendance": "going"}).status_code == 409
    client.put(path + "/availability", json={"windows": []}, headers=anya)
    assert states()[0]["availability"] == "unavailable"
    assert client.post(path + "/remind-pending", headers=boris).status_code == 403
    assert client.post(path + "/remind-pending", headers=anya).json() == {"created": 1}
    assert [n["kind"] for n in inbox(client, boris)] == ["availability_request"]
    assert client.post(path + "/remind-pending", headers=anya).json() == {"created": 0}
    confirm(client, setup)
    for player in (anya, boris):
        assert client.put(path + "/attendance", headers=player,
                          json={"attendance": "going"}).status_code == 200
    assert all(r["availability"] == "available" and r["attendance"] == "going" for r in states())
    for _ in range(2):
        client.put(path + "/attendance", headers=boris, json={"attendance": "not_going"})
    assert [n["kind"] for n in inbox(client, anya)] == ["quorum_lost"]
    assert states()[1]["attendance"] == "not_going"
    client.put(path + "/attendance", headers=boris, json={"attendance": "going"})
    client.post(f"/groups/{setup['gid']}/leave", headers=boris)
    assert [n["kind"] for n in inbox(client, anya)] == ["quorum_lost", "quorum_lost"]


def test_overdue_reminder_filtered_before_delivery(client, setup, monkeypatch):
    import notifications
    class LateClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 4, 20, tzinfo=tz)

    key = token_urlsafe(32)
    monkeypatch.setenv("NOTIFY_SERVICE_KEY", key)
    service = {"X-Service-Key": key}
    code = client.post("/me/notifications/channels/telegram/link-code",
                       headers=setup["anya"]).json()["code"]
    client.post("/notify/link", headers=service,
                json={"kind": "telegram", "address": "123", "code": code})
    confirm(client, setup)
    run_generate(datetime(2030, 1, 4, 18, 30, tzinfo=UTC))
    monkeypatch.setattr(notifications, "datetime", LateClock)
    items = client.get("/notify/pending?kind=telegram", headers=service).json()
    assert len(items) == 1
    assert items[0]["expires_at"] is None
