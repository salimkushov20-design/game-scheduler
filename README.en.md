---
title: Game Scheduler
description: Finds a time to play together across time zones, accounting for session length and the minimum number of players.
category: backend
technologies: [Python, FastAPI, SQLAlchemy, SQLite, Alembic, Pydantic, HTTPX]
featured: true
status: development
---

# Game Scheduler

When players live in different time zones, being free at the same starting time is only part of the problem. The same group needs to stay available for the entire game. The API collects availability, suggests up to five times and lets the organizer confirm one.

## Scheduling a game

1. The organizer creates a group and shares an invitation. Each new invitation replaces the previous one.
2. The organizer sets a session length of 30 to 720 minutes and a minimum of at least two players.
3. Each player submits availability windows. A new submission replaces that player's previous windows. An empty list means the player is unavailable.
4. The organizer confirms a time. Participants can download an `.ics` calendar file and separately indicate whether they will attend.
5. The organizer receives a notification if a withdrawal or a member leaving the group drops attendance below the minimum.

The API interprets timestamps without offsets in the user's profile time zone, which defaults to `Europe/Moscow`. It converts offset-aware times to UTC. Events and suggestions use the requesting user's time zone. The calendar uses UTC.

## Finding a common time

![Algorithm example · 19:00–21:00 UTC](slots-en.svg)

[scheduling.py](scheduling.py) merges overlapping or adjacent windows for each player. The earliest start anchors a 30-minute grid. For each merged window the algorithm computes the first and last grid indices at which the whole session fits.

A sweep over sorted boundaries tracks the available players. Between boundaries the set stays constant, so the algorithm can skip enumerating every half hour. It ranks qualifying ranges by player count, breaking ties by earliest start.

If one player is free from 18:00 to 21:00 and another from 19:00 to 22:00 in the same time zone, only a 19:00 start fits a two-hour game for both. Confirmation checks the entire interval again and can accept a start outside the suggestion grid.

## Architecture

| Module | Responsibility |
| --- | --- |
| [main.py](main.py) | FastAPI endpoints, Pydantic schemas, permissions, groups, events, responses and iCalendar export |
| [auth.py](auth.py) and [security.py](security.py) | OAuth2 form login, password hashing with pwdlib and verification of 60-minute JWTs |
| [database.py](database.py) and [models.py](models.py) | SQLAlchemy sessions, SQLite foreign keys, users, groups, events and responses |
| [scheduling.py](scheduling.py) | In-memory slot calculation independent of the database |
| [notifications.py](notifications.py) | Inbox, channel linking and delivery tracking |
| [notifications_worker.py](notifications_worker.py) | Periodic creation of confirmations, cancellations and reminders |
| [telegram_worker.py](telegram_worker.py) | Polling Telegram and delivering messages with HTTPX |

When updating availability or confirming a game, SQLite acquires a write lock with `BEGIN IMMEDIATE` before reading the event. A conditional update only confirms events in the `planning` state. A unique user, event and kind combination prevents duplicate routine notifications across runs.

## Setup

Tested with Python 3.12. Clone the repository and create an environment.

```sh
git clone https://github.com/salimkushov20-design/game-scheduler.git
cd game-scheduler
python -m venv .venv
```

Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash. Install dependencies, apply Alembic migrations and start the API.

```sh
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m uvicorn main:app --host 127.0.0.1 --port 8001
```

Swagger UI is at `http://127.0.0.1:8001/docs`. ReDoc, the OpenAPI schema and a health check are at `/redoc`, `/openapi.json` and `GET /`. SQLite stores data in `scheduler.db`.

### API example

Run this in a second terminal in the same environment. It creates two users with random names in the local database, submits availability, confirms the first suggestion and downloads the calendar.

```python
import secrets
from pathlib import Path

import httpx

with httpx.Client(base_url="http://127.0.0.1:8001", trust_env=False) as api:
    def player(zone):
        credentials = dict(username=secrets.token_hex(5), password=secrets.token_urlsafe())
        api.post("/auth/register", json={**credentials, "timezone": zone}).raise_for_status()
        login = api.post("/auth/login", data=credentials).raise_for_status().json()
        return {"Authorization": "Bearer " + login["access_token"]}

    host = player("Europe/Moscow")
    guest = player("UTC")
    group = api.post("/groups", headers=host, json={"name": "Friday"}).raise_for_status()
    path = f"/groups/{group.json()['id']}"
    invite = api.post(path + "/invite", headers=host).raise_for_status().json()
    api.post(invite["join_path"], headers=guest).raise_for_status()
    game = api.post(path + "/events", headers=host, json={
        "title": "Chess", "duration_min": 120, "min_players": 2
    }).raise_for_status()
    event = f"/events/{game.json()['id']}"
    for headers, start, end in [(host, "18:00", "21:00"), (guest, "16:00", "19:00")]:
        window = {"start": "2030-01-04T" + start, "end": "2030-01-04T" + end}
        api.put(event + "/availability", headers=headers, json={"windows": [window]}).raise_for_status()
    slots = api.get(event + "/suggestions", headers=host).raise_for_status().json()
    print(slots[0]["start"])  # 2030-01-04T19:00:00+03:00
    api.post(event + "/confirm", headers=host, json={"start": slots[0]["start"]}).raise_for_status()
    calendar = api.get(event + "/calendar.ics", headers=guest).raise_for_status()
    Path("game.ics").write_bytes(calendar.content)
```

### Configuration and notifications

Export variables before starting each process. The [example file](.env.example) is a template. The scripts do not load `.env` automatically.

- Set `SECRET_KEY` to persist JWT signatures across restarts. Otherwise each process generates its own key and sessions expire on restart.
- Run `python notifications_worker.py` from the same directory. It checks every 60 seconds. Use `--once` for one pass. Read the inbox via `GET /me/notifications`.
- For Telegram delivery set a separate `NOTIFY_SERVICE_KEY` on both the API and delivery worker. The worker also needs `TELEGRAM_BOT_TOKEN` and `SCHEDULER_API_URL=http://127.0.0.1:8001`. Run one `python telegram_worker.py` process per bot.
- Request a code via `POST /me/notifications/channels/telegram/link-code` and send `/start CODE` to the bot in a private chat within ten minutes.

## Testing

```sh
python -m pytest -q
```

[API tests](tests/test_api.py) cover permissions, time zones, calendar export and concurrent availability changes during confirmation. Separate suites exercise [scheduling](tests/test_scheduling.py), [migrations](tests/test_migrations.py), [notifications](tests/test_notifications.py) and [delivery](tests/test_telegram_worker.py). Tests use temporary databases and simulate Telegram responses with HTTPX.

## Limitations

- The project provides an HTTP API and background workers. There is no separate client application.
- Suggestions are limited to five starts on a fixed grid. Free and busy lists include only players who submitted at least one interval. See `GET /events/{event_id}/responses` for all responses.
- SQLite allows a single writer at a time.
- Restarting a worker between sending a message and recording its acknowledgement can cause duplicate delivery.
