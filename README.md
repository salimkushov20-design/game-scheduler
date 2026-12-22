---
title: Game Scheduler
description: Подбирает время для совместной игры с учётом часовых поясов, длительности встречи и минимального числа игроков.
category: backend
technologies: [Python, FastAPI, SQLAlchemy, SQLite, Alembic, Pydantic, HTTPX]
featured: true
status: development
---

# Game Scheduler

Когда игроки живут в разных часовых поясах, совпадения в начале вечера недостаточно. Важно, чтобы один и тот же состав мог играть до конца партии. Этот API собирает свободные интервалы участников, предлагает до пяти вариантов и позволяет организатору закрепить один из них.

## Как проходит встреча

1. Организатор создаёт группу и передаёт участникам приглашение. Новое приглашение заменяет предыдущее.
2. Организатор задаёт длительность игры от 30 до 720 минут и минимальный состав от двух человек.
3. Каждый игрок указывает свободные интервалы. Повторный запрос заменяет его ответ целиком. Пустой список означает, что игрок занят.
4. Организатор проверяет варианты и подтверждает время. Участники могут скачать файл `.ics` и отдельно отметить, придут ли они.
5. Если после отказа или выхода из группы число подтвердивших участие падает ниже минимума, организатор получает уведомление.

Время без смещения API интерпретирует в часовом поясе профиля, по умолчанию `Europe/Moscow`. Значения со смещением пересчитываются в UTC. События и предложения API показывает в поясе запрашивающего пользователя. Календарный файл содержит время UTC.

## Поиск общего времени

![Пример алгоритма · 19:00–21:00 UTC](slots-ru.svg)

В [scheduling.py](scheduling.py) для каждого игрока сначала объединяются пересекающиеся и соседние интервалы. От самого раннего начала строится сетка с шагом 30 минут. Для каждого окна вычисляются первый и последний индексы старта, при которых вся игра помещается в окно.

При проходе по отсортированным границам алгоритм добавляет и убирает игроков из множества доступных участников. Между двумя границами состав постоянен, поэтому перебирать каждый получасовой интервал на всём календаре не требуется. Отрезки с достаточным составом сортируются по убыванию числа игроков, при равенстве выигрывает более раннее время.

Например, один игрок свободен с 18:00 до 21:00, второй с 19:00 до 22:00 в одном поясе. Для двухчасовой партии вдвоём остаётся единственный старт в 19:00. При подтверждении сервер заново проверяет весь интервал. Допустимо указать и время вне сетки предложений.

## Архитектура

| Модуль | Задача |
| --- | --- |
| [main.py](main.py) | FastAPI, схемы Pydantic, проверка ролей, группы, события, ответы и экспорт iCalendar |
| [auth.py](auth.py) и [security.py](security.py) | Вход по форме OAuth2, хеширование паролей через pwdlib и проверка JWT с временем жизни 60 минут |
| [database.py](database.py) и [models.py](models.py) | Сессии SQLAlchemy, SQLite с внешними ключами и связи пользователей, групп, встреч и ответов |
| [scheduling.py](scheduling.py) | Расчёт вариантов без обращения к базе |
| [notifications.py](notifications.py) | Входящие сообщения, привязка каналов и учёт доставки |
| [notifications_worker.py](notifications_worker.py) | Периодическое создание уведомлений о подтверждении, отмене и приближении игры |
| [telegram_worker.py](telegram_worker.py) | Получение команд Telegram и доставка сообщений через HTTPX |

При изменении доступности и подтверждении встречи SQLite берёт блокировку записи через `BEGIN IMMEDIATE` до чтения состояния события. Условное обновление допускает подтверждение только из состояния `planning`. Для обычных уведомлений уникальная комбинация пользователя, события и типа предотвращает повторное создание при следующем проходе.

## Установка и запуск

Проверено на Python 3.12. Из корня свежего клона создайте окружение.

```sh
git clone https://github.com/salimkushov20-design/game-scheduler.git
cd game-scheduler
python -m venv .venv
```

В PowerShell активируйте его командой `.\.venv\Scripts\Activate.ps1`, в Bash — `source .venv/bin/activate`. Затем установите зависимости, примените миграции Alembic и запустите API.

```sh
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m uvicorn main:app --host 127.0.0.1 --port 8001
```

Откройте `http://127.0.0.1:8001/docs` для Swagger UI. Также доступны `/redoc`, схема `/openapi.json` и проверка состояния `GET /`. SQLite создаёт локальный файл `scheduler.db`.

### Пример API

Запустите код во втором терминале в том же окружении. Он создаст двух пользователей со случайными именами в локальной базе, соберёт их ответы, подтвердит первый вариант и скачает календарь.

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

### Уведомления и конфигурация

Задайте переменные в окружении процессов до запуска. [Пример конфигурации](.env.example) служит шаблоном. Скрипты сами не загружают файл `.env`.

- `SECRET_KEY` задаёт постоянный ключ подписи JWT. Без него каждый процесс создаёт свой случайный ключ, и перезапуск завершает текущие сессии.
- Для уведомлений запустите `python notifications_worker.py` из того же каталога. Интервал проверки составляет 60 секунд. Флаг `--once` выполняет один проход. Список доступен по `GET /me/notifications`.
- Для доставки через Telegram задайте отдельный `NOTIFY_SERVICE_KEY` в API и процессе доставки. Последнему также нужны `TELEGRAM_BOT_TOKEN` и `SCHEDULER_API_URL=http://127.0.0.1:8001`. Запустите один экземпляр `python telegram_worker.py` на бота.
- Получите код через `POST /me/notifications/channels/telegram/link-code` и отправьте боту в личном чате `/start КОД` в течение десяти минут.

## Тестирование

```sh
python -m pytest -q
```

[Тесты](tests/test_api.py) проверяют права участников, часовые пояса, календарь и одновременное изменение ответов при подтверждении. Отдельно проверяются [расчёт интервалов](tests/test_scheduling.py), [миграции](tests/test_migrations.py), [уведомления](tests/test_notifications.py) и [доставка](tests/test_telegram_worker.py). Тесты используют временные базы и имитируют ответы Telegram через HTTPX.

## Ограничения

- В проекте есть HTTP API и фоновые процессы. Отдельного клиентского приложения нет.
- Список предложений ограничен пятью вариантами на фиксированной сетке. В списки свободных и занятых попадают только люди, указавшие хотя бы один интервал. Полные ответы группы доступны через `GET /events/{event_id}/responses`.
- SQLite рассчитана на локальное хранение с одним пишущим процессом в каждый момент времени.
- При перезапуске процесса между отправкой сообщения и записью подтверждения возможна повторная доставка.
