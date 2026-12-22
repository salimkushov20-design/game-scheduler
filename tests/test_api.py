from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tempfile import TemporaryDirectory
from pathlib import Path

from database import Base, get_db
from main import app


@pytest.fixture
def client():
    directory = TemporaryDirectory(dir=".")
    engine = create_engine(
        f"sqlite:///{Path(directory.name).resolve()}/test.db",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()
    engine.dispose()
    directory.cleanup()


def signup(client, name):
    """Регистрирует пользователя и возвращает заголовки с токеном."""
    password = token_urlsafe(16)
    client.post("/auth/register", json={"username": name,
                                        "password": password})
    r = client.post("/auth/login", data={"username": name,
                                         "password": password})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def windows(start, end):
    return {"windows": [{"start": start, "end": end}]}


@pytest.fixture
def setup(client):
    """anya (организатор) и boris (участник) в одной группе с событием."""
    anya = signup(client, "anya")
    boris = signup(client, "boris")
    gid = client.post("/groups", json={"name": "Настолки"},
                      headers=anya).json()["id"]
    token = client.post(f"/groups/{gid}/invite",
                        headers=anya).json()["token"]
    client.post(f"/groups/join/{token}", headers=boris)
    eid = client.post(f"/groups/{gid}/events",
                      json={"title": "Пятница", "duration_min": 120,
                            "min_players": 2},
                      headers=anya).json()["id"]
    return {"anya": anya, "boris": boris, "gid": gid, "eid": eid}


def test_duplicate_username(client):
    signup(client, "anya")
    r = client.post("/auth/register", json={"username": "anya",
                                            "password": token_urlsafe(16)})
    assert r.status_code == 409


def test_wrong_password(client):
    signup(client, "anya")
    r = client.post("/auth/login", data={"username": "anya",
                                         "password": token_urlsafe(16)})
    assert r.status_code == 401


def test_availability_requires_token(client, setup):
    r = client.put(f"/events/{setup['eid']}/availability",
                   json=windows("2030-01-04T18:00:00Z",
                                "2030-01-04T22:00:00Z"))
    assert r.status_code == 401


def test_outsider_cannot_see_event(client, setup):
    outsider = signup(client, "vera")
    r = client.get(f"/events/{setup['eid']}", headers=outsider)
    assert r.status_code == 404


def test_member_cannot_create_event(client, setup):
    r = client.post(f"/groups/{setup['gid']}/events",
                    json={"title": "Хитрость"}, headers=setup["boris"])
    assert r.status_code == 403


def test_invalid_window_rejected(client, setup):
    r = client.put(f"/events/{setup['eid']}/availability",
                   json=windows("2030-01-04T22:00:00Z",
                                "2030-01-04T18:00:00Z"),
                   headers=setup["anya"])
    assert r.status_code == 400


def submit_both(client, s):
    w = windows("2030-01-04T18:00:00Z", "2030-01-04T22:00:00Z")
    for who in ("anya", "boris"):
        r = client.put(f"/events/{s['eid']}/availability",
                       json=w, headers=s[who])
        assert r.status_code == 200


def test_suggestions_and_confirm_flow(client, setup):
    submit_both(client, setup)

    r = client.get(f"/events/{setup['eid']}/suggestions",
                   headers=setup["boris"])
    assert r.status_code == 200 and r.json()

    r = client.post(f"/events/{setup['eid']}/confirm",
                    json={"start": "2030-01-04T19:00:00Z"},
                    headers=setup["anya"])
    assert r.status_code == 200
    assert r.json()["status"] == "confirmed"

    # повторное подтверждение и правка окон после подтверждения
    r = client.post(f"/events/{setup['eid']}/confirm",
                    json={"start": "2030-01-04T18:00:00Z"},
                    headers=setup["anya"])
    assert r.status_code == 409
    r = client.put(f"/events/{setup['eid']}/availability",
                   json=windows("2030-01-05T18:00:00Z",
                                "2030-01-05T22:00:00Z"),
                   headers=setup["boris"])
    assert r.status_code == 409


def test_only_organizer_confirms(client, setup):
    submit_both(client, setup)
    r = client.post(f"/events/{setup['eid']}/confirm",
                    json={"start": "2030-01-04T18:00:00Z"},
                    headers=setup["boris"])
    assert r.status_code == 403


def test_confirm_needs_enough_players(client, setup):
    submit_both(client, setup)
    # 21:00 + 2 часа выходит за окно 18:00-22:00
    r = client.post(f"/events/{setup['eid']}/confirm",
                    json={"start": "2030-01-04T21:00:00Z"},
                    headers=setup["anya"])
    assert r.status_code == 400


def test_calendar_ics(client, setup):
    eid = setup["eid"]

    # пока событие не подтверждено, файла нет
    r = client.get(f"/events/{eid}/calendar.ics", headers=setup["boris"])
    assert r.status_code == 409

    submit_both(client, setup)
    client.post(f"/events/{eid}/confirm",
                json={"start": "2030-01-04T19:00:00Z"},
                headers=setup["anya"])

    r = client.get(f"/events/{eid}/calendar.ics", headers=setup["boris"])
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    assert "DTSTART:20300104T190000Z" in r.text
    assert "DTEND:20300104T210000Z" in r.text
    assert "SUMMARY:Пятница" in r.text


def test_invalid_timezone_rejected(client):
    r = client.post("/auth/register", json={"username": "anya",
                                            "password": token_urlsafe(16),
                                            "timezone": "Mars/Base"})
    assert r.status_code == 422


def test_naive_window_uses_user_timezone(client, setup):
    eid = setup["eid"]
    r = client.put("/me/timezone", json={"timezone": "Asia/Tokyo"},
                   headers=setup["boris"])
    assert r.status_code == 200

    # 20:00 по Токио (UTC+9) = 11:00 UTC
    r = client.put(f"/events/{eid}/availability",
                   json=windows("2030-01-04T20:00:00", "2030-01-04T23:00:00"),
                   headers=setup["boris"])
    assert r.status_code == 200

    # anya по умолчанию в Москве (UTC+3): 11:00 UTC = 14:00 MSK
    r = client.get(f"/events/{eid}/availability", headers=setup["anya"])
    assert r.json()["boris"][0]["start"].startswith("2030-01-04T14:00:00")

    # boris видит своё окно в своём поясе
    r = client.get(f"/events/{eid}/availability", headers=setup["boris"])
    assert r.json()["boris"][0]["start"].startswith("2030-01-04T20:00:00")


def test_list_events_and_members(client, setup):
    r = client.get(f"/groups/{setup['gid']}/events", headers=setup["boris"])
    assert r.status_code == 200
    assert [e["title"] for e in r.json()] == ["Пятница"]

    r = client.get(f"/groups/{setup['gid']}/members", headers=setup["boris"])
    assert r.status_code == 200
    assert {m["username"]: m["role"] for m in r.json()} == {
        "anya": "organizer", "boris": "member"}

    outsider = signup(client, "vera")
    for path in ("events", "members"):
        r = client.get(f"/groups/{setup['gid']}/{path}", headers=outsider)
        assert r.status_code == 404


def test_leave_group(client, setup):
    submit_both(client, setup)
    eid, gid = setup["eid"], setup["gid"]

    # единственный организатор уйти не может
    r = client.post(f"/groups/{gid}/leave", headers=setup["anya"])
    assert r.status_code == 409

    # участник уходит, доступ к событию пропадает
    r = client.post(f"/groups/{gid}/leave", headers=setup["boris"])
    assert r.status_code == 200
    r = client.get(f"/events/{eid}", headers=setup["boris"])
    assert r.status_code == 404

    # его окна больше не учитываются
    r = client.get(f"/events/{eid}/availability", headers=setup["anya"])
    assert "boris" not in r.json()



def test_suggestions_in_user_timezone(client, setup):
    submit_both(client, setup)  # окна 18:00-22:00 UTC
    eid = setup["eid"]

    # anya в Москве (UTC+3 по умолчанию)
    r = client.get(f"/events/{eid}/suggestions", headers=setup["anya"])
    assert r.status_code == 200
    assert "2030-01-04T21:00:00+03:00" in r.text

    # boris переезжает в Токио (UTC+9), тот же слот выглядит по-другому
    client.put("/me/timezone", json={"timezone": "Asia/Tokyo"},
               headers=setup["boris"])
    r = client.get(f"/events/{eid}/suggestions", headers=setup["boris"])
    assert "2030-01-05T03:00:00+09:00" in r.text


def test_confirm_with_offset_from_suggestions(client, setup):
    submit_both(client, setup)
    eid = setup["eid"]
    # 22:00 по Москве = 19:00 UTC, значение пришло бы из /suggestions
    r = client.post(f"/events/{eid}/confirm",
                    json={"start": "2030-01-04T22:00:00+03:00"},
                    headers=setup["anya"])
    assert r.status_code == 200
    assert r.json()["chosen_start"].startswith("2030-01-04T22:00:00")

def test_contiguous_windows_cover_whole_game(client, setup):
    event = f"/events/{setup['eid']}"
    data = {"windows": [
        {"start": "2030-01-04T18:00Z", "end": "2030-01-04T19:00Z"},
        {"start": "2030-01-04T19:00Z", "end": "2030-01-04T20:00Z"},
    ]}
    for player in ("anya", "boris"):
        assert client.put(event + "/availability", json=data,
                          headers=setup[player]).status_code == 200
    headers = setup["anya"]
    slots = client.get(event + "/suggestions", headers=headers).json()
    assert len(slots) == 1
    response = client.post(event + "/confirm", json={"start": slots[0]["start"]},
                           headers=headers)
    assert response.status_code == 200
    assert client.get(event, headers=headers).json() == response.json()


def test_registration_persists_timezone(client):
    credentials = {"username": "alice", "password": token_urlsafe(16)}
    assert client.post("/auth/register", json={
        **credentials, "timezone": "Asia/Tokyo"}).status_code == 201
    token = client.post("/auth/login", data=credentials).json()["access_token"]
    assert client.get("/me", headers={
        "Authorization": f"Bearer {token}"}).json()["timezone"] == "Asia/Tokyo"


def test_concurrent_confirm_and_withdraw(client, setup):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    submit_both(client, setup)
    path = f"/events/{setup['eid']}"
    ready = Barrier(2)

    def confirm():
        ready.wait(timeout=5)
        return client.post(path + "/confirm", headers=setup["anya"],
                           json={"start": "2030-01-04T19:00Z"}).status_code

    def withdraw():
        ready.wait(timeout=5)
        return client.put(path + "/availability", headers=setup["boris"],
                          json={"windows": []}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(confirm), pool.submit(withdraw)
        assert (a.result(), b.result()) in {(200, 409), (400, 200)}
