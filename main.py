import secrets
from typing import Literal
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import dataclasses

from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select, update, func
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from auth import current_user
from database import get_db, begin_write
import notifications

from models import EventResponseRow, EventRow, GroupRow, MembershipRow, UserRow, WindowRow
from time_utils import as_utc
from scheduling import find_slots, merged_windows
from security import (create_token, hash_password,
                      verify_password)


app = FastAPI()
app.include_router(notifications.router)


# ---------- схемы ----------

class Window(BaseModel):
    start: datetime
    end: datetime


class AvailabilityIn(BaseModel):
    windows: list[Window]


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class EventIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    duration_min: int = Field(default=120, ge=30, le=720)
    min_players: int = Field(default=2, ge=2)

class ConfirmIn(BaseModel):
    start: datetime


def valid_tz(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("unknown timezone, example: Europe/Paris")
    return name


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=30)
    password: str = Field(min_length=6)
    timezone: str = "Europe/Moscow"

    _check_tz = field_validator("timezone")(valid_tz)


class TimezoneIn(BaseModel):
    timezone: str

    _check_tz = field_validator("timezone")(valid_tz)


# ---------- помощники ----------

def load_availability(db: Session, event_id: int) -> dict[str, list[Window]]:
    result: dict[str, list[Window]] = {}
    rows = db.scalars(select(WindowRow).where(WindowRow.event_id == event_id))
    for row in rows:
        result.setdefault(row.user, []).append(
            Window(start=as_utc(row.start), end=as_utc(row.end))
        )
    return result


def get_membership(db: Session, user_id: int,
                   group_id: int) -> MembershipRow | None:
    return db.scalar(
        select(MembershipRow).where(MembershipRow.user_id == user_id,
                                    MembershipRow.group_id == group_id)
    )


def require_organizer(db: Session, user: UserRow, group_id: int) -> GroupRow:
    group = db.get(GroupRow, group_id)
    member = get_membership(db, user.id, group_id) if group else None
    if member is None:
        raise HTTPException(404, "group not found")
    if member.role != "organizer":
        raise HTTPException(403, "organizer only")
    return group


def get_event_for(db: Session, event_id: int, user: UserRow) -> EventRow:
    event = db.get(EventRow, event_id)
    if event is None or get_membership(db, user.id, event.group_id) is None:
        raise HTTPException(404, "event not found")
    return event


def event_out(e: EventRow, tz_name: str = "UTC") -> dict:
    chosen = None
    if e.chosen_start is not None:
        chosen = as_utc(e.chosen_start).astimezone(ZoneInfo(tz_name))
    return {"id": e.id, "group_id": e.group_id, "title": e.title,
            "duration_min": e.duration_min, "min_players": e.min_players,
            "status": e.status, "chosen_start": chosen}


def count_free(avail: dict[str, list[Window]],
               start: datetime, end: datetime) -> int:
    """Сколько людей свободны весь промежуток [start, end]."""
    return sum(
        1 for windows in avail.values()
        if any(left <= start and end <= right for left, right in merged_windows(windows))
    )


def to_utc(dt: datetime, tz_name: str) -> datetime:
    """Время без пояса считаем временем пользователя, с поясом конвертируем."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt.astimezone(timezone.utc)


def localize_availability(avail: dict[str, list[Window]],
                          tz_name: str) -> dict[str, list[Window]]:
    tz = ZoneInfo(tz_name)
    return {
        name: [Window(start=w.start.astimezone(tz),
                      end=w.end.astimezone(tz)) for w in windows]
        for name, windows in avail.items()
    }


def localize_value(obj, tz: ZoneInfo):
    """Переводит все datetime внутри ответа в пояс пользователя.
    Время без пояса считается UTC (так оно хранится в базе)."""
    if isinstance(obj, datetime):
        return as_utc(obj).astimezone(tz)
    if isinstance(obj, BaseModel):
        return localize_value(obj.model_dump(), tz)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return localize_value(dataclasses.asdict(obj), tz)
    if isinstance(obj, dict):
        return {k: localize_value(v, tz) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [localize_value(v, tz) for v in obj]
    return obj


# ---------- авторизация ----------

@app.get("/")
def root():
    return {"status": "ok"}


@app.post("/auth/register", status_code=201)
def register(data: RegisterIn, db: Session = Depends(get_db)):
    result = db.execute(insert(UserRow).values(
        username=data.username, timezone=data.timezone,
        password_hash=hash_password(data.password),
    ).on_conflict_do_nothing(index_elements=["username"]))
    db.commit()
    if not result.rowcount:
        raise HTTPException(409, "username already taken")
    return {"username": data.username}


@app.post("/auth/login")
def login(form: OAuth2PasswordRequestForm = Depends(),
          db: Session = Depends(get_db)):
    user = db.scalar(select(UserRow).where(UserRow.username == form.username))
    if user is None or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "wrong username or password")
    return {"access_token": create_token(user.username),
            "token_type": "bearer"}


# ---------- группы ----------

@app.post("/groups", status_code=201)
def create_group(data: GroupIn, user: UserRow = Depends(current_user),
                 db: Session = Depends(get_db)):
    group = GroupRow(name=data.name, owner_id=user.id)
    db.add(group)
    db.flush()  # получаем group.id до commit
    db.add(MembershipRow(user_id=user.id, group_id=group.id,
                         role="organizer"))
    db.commit()
    return {"id": group.id, "name": group.name}


@app.get("/groups")
def list_groups(user: UserRow = Depends(current_user),
                db: Session = Depends(get_db)):
    rows = db.execute(
        select(GroupRow, MembershipRow.role)
        .join(MembershipRow, MembershipRow.group_id == GroupRow.id)
        .where(MembershipRow.user_id == user.id)
    )
    return [{"id": g.id, "name": g.name, "role": role} for g, role in rows]


# join объявлен раньше invite, чтобы пути не пересекались
@app.post("/groups/join/{token}")
def join_group(token: str, user: UserRow = Depends(current_user),
               db: Session = Depends(get_db)):
    group = db.scalar(select(GroupRow).where(GroupRow.invite_token == token))
    if group is None:
        raise HTTPException(404, "invalid invite")
    if get_membership(db, user.id, group.id) is None:
        db.add(MembershipRow(user_id=user.id, group_id=group.id,
                             role="member"))
        db.commit()
    return {"id": group.id, "name": group.name}


@app.post("/groups/{group_id}/invite")
def create_invite(group_id: int, user: UserRow = Depends(current_user),
                  db: Session = Depends(get_db)):
    group = require_organizer(db, user, group_id)
    group.invite_token = secrets.token_urlsafe(16)
    db.commit()
    return {"token": group.invite_token,
            "join_path": f"/groups/join/{group.invite_token}"}


# ---------- события ----------

@app.post("/groups/{group_id}/events", status_code=201)
def create_event(group_id: int, data: EventIn,
                 user: UserRow = Depends(current_user),
                 db: Session = Depends(get_db)):
    require_organizer(db, user, group_id)
    event = EventRow(group_id=group_id, title=data.title,
                     duration_min=data.duration_min,
                     min_players=data.min_players)
    db.add(event)
    db.commit()
    return event_out(event, user.timezone)


@app.get("/events/{event_id}")
def get_event(event_id: int, user: UserRow = Depends(current_user),
              db: Session = Depends(get_db)):
    return event_out(get_event_for(db, event_id, user), user.timezone)


@app.put("/events/{event_id}/availability")
def set_availability(event_id: int, data: AvailabilityIn,
                     user: UserRow = Depends(current_user),
                     db: Session = Depends(get_db)):
    begin_write(db)
    event = get_event_for(db, event_id, user)
    if event.status != "planning":
        raise HTTPException(409, "event is not open for changes")

    converted = [(to_utc(w.start, user.timezone), to_utc(w.end, user.timezone))
                 for w in data.windows]
    for start, end in converted:
        if end <= start:
            raise HTTPException(400, "end must be after start")

    db.execute(delete(WindowRow).where(WindowRow.event_id == event_id,
                                       WindowRow.user == user.username))
    save_response(db, event_id, user.id, availability='available' if converted else 'unavailable')
    db.add_all(WindowRow(event_id=event_id, user=user.username,
                         start=s, end=e) for s, e in converted)
    db.commit()
    return {"event_id": event_id, "user": user.username,
            "windows": len(converted)}


@app.get("/events/{event_id}/availability")
def get_availability(event_id: int, user: UserRow = Depends(current_user),
                     db: Session = Depends(get_db)):
    get_event_for(db, event_id, user)
    return localize_availability(load_availability(db, event_id),
                                 user.timezone)


@app.get("/events/{event_id}/suggestions")
def suggestions(event_id: int, user: UserRow = Depends(current_user),
                db: Session = Depends(get_db)):
    event = get_event_for(db, event_id, user)
    slots = find_slots(load_availability(db, event_id),
                       event.duration_min, event.min_players)
    return localize_value(slots, ZoneInfo(user.timezone))


@app.post("/events/{event_id}/confirm")
def confirm_event(event_id: int, data: ConfirmIn,
                  user: UserRow = Depends(current_user),
                  db: Session = Depends(get_db)):
    begin_write(db)
    event = get_event_for(db, event_id, user)
    require_organizer(db, user, event.group_id)
    if event.status != "planning":
        raise HTTPException(409, "event is not open for changes")

    start = to_utc(data.start, user.timezone)
    end = start + timedelta(minutes=event.duration_min)
    free = count_free(load_availability(db, event_id), start, end)
    if free < event.min_players:
        raise HTTPException(400, f"only {free} free, need {event.min_players}")

    # атомарно: сработает только если статус всё ещё planning
    result = db.execute(
        update(EventRow)
        .where(EventRow.id == event_id, EventRow.status == "planning")
        .values(status="confirmed", chosen_start=start)
    )
    db.commit()
    if result.rowcount == 0:
        raise HTTPException(409, "event is not open for changes")
    db.refresh(event)
    return event_out(event, user.timezone)


@app.post("/events/{event_id}/cancel")
def cancel_event(event_id: int, user: UserRow = Depends(current_user),
                 db: Session = Depends(get_db)):
    begin_write(db)
    event = get_event_for(db, event_id, user)
    require_organizer(db, user, event.group_id)
    if event.status == "cancelled":
        raise HTTPException(409, "already cancelled")
    event.status = "cancelled"
    db.commit()
    return event_out(event, user.timezone)

def ics_escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;")
                .replace(",", "\\,").replace("\n", "\\n"))



@app.get("/events/{event_id}/calendar.ics")
def event_calendar(event_id: int, user: UserRow = Depends(current_user),
                   db: Session = Depends(get_db)):
    event = get_event_for(db, event_id, user)
    if event.status != "confirmed" or event.chosen_start is None:
        raise HTTPException(409, "event is not confirmed yet")

    start = as_utc(event.chosen_start)
    end = start + timedelta(minutes=event.duration_min)
    fmt = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//game_scheduler//RU",
        "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:event-{event.id}@game-scheduler",
        f"DTSTAMP:{datetime.now(timezone.utc).strftime(fmt)}",
        f"DTSTART:{start.strftime(fmt)}",
        f"DTEND:{end.strftime(fmt)}",
        f"SUMMARY:{ics_escape(event.title)}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return Response(
        "\r\n".join(lines) + "\r\n",
        media_type="text/calendar",
        headers={"Content-Disposition":
                 f'attachment; filename="event-{event.id}.ics"'},
    )


@app.get("/me")
def me(user: UserRow = Depends(current_user)):
    return {"username": user.username, "timezone": user.timezone}


@app.put("/me/timezone")
def set_timezone(data: TimezoneIn, user: UserRow = Depends(current_user),
                 db: Session = Depends(get_db)):
    user.timezone = data.timezone
    db.commit()
    return {"username": user.username, "timezone": user.timezone}


@app.get("/groups/{group_id}/events")
def list_events(group_id: int, user: UserRow = Depends(current_user),
                db: Session = Depends(get_db)):
    if get_membership(db, user.id, group_id) is None:
        raise HTTPException(404, "group not found")
    rows = db.scalars(
        select(EventRow).where(EventRow.group_id == group_id)
        .order_by(EventRow.id.desc())
    )
    return [event_out(e, user.timezone) for e in rows]


@app.get("/groups/{group_id}/members")
def list_members(group_id: int, user: UserRow = Depends(current_user),
                 db: Session = Depends(get_db)):
    if get_membership(db, user.id, group_id) is None:
        raise HTTPException(404, "group not found")
    rows = db.execute(
        select(UserRow.username, MembershipRow.role)
        .join(MembershipRow, MembershipRow.user_id == UserRow.id)
        .where(MembershipRow.group_id == group_id)
        .order_by(MembershipRow.id)
    )
    return [{"username": name, "role": role} for name, role in rows]


@app.post("/groups/{group_id}/leave")
def leave_group(group_id: int, user: UserRow = Depends(current_user),
                db: Session = Depends(get_db)):
    begin_write(db)
    member = get_membership(db, user.id, group_id)
    if member is None:
        raise HTTPException(404, "group not found")

    if member.role == "organizer":
        organizers = db.scalar(
            select(func.count()).select_from(MembershipRow)
            .where(MembershipRow.group_id == group_id,
                   MembershipRow.role == "organizer")
        )
        if organizers <= 1:
            raise HTTPException(409, "the only organizer cannot leave")

    # окна в ещё не подтверждённых событиях группы больше не учитываем
    open_events = select(EventRow.id).where(EventRow.group_id == group_id,
                                            EventRow.status == "planning")
    db.execute(delete(WindowRow).where(WindowRow.user == user.username,
                                       WindowRow.event_id.in_(open_events)))
    events = db.scalars(select(EventRow).join(
        EventResponseRow, EventResponseRow.event_id == EventRow.id
    ).where(EventRow.group_id == group_id, EventRow.status == "confirmed",
            EventResponseRow.user_id == user.id, EventResponseRow.attendance == "going")).all()
    db.execute(delete(EventResponseRow).where(EventResponseRow.user_id == user.id,
               EventResponseRow.event_id.in_(select(EventRow.id).where(EventRow.group_id == group_id))))
    for event in events:
        notify_quorum_loss(db, event)
    db.delete(member)
    db.commit()
    return {"left": group_id}

class AttendanceIn(BaseModel):
    attendance: Literal["going", "not_going"]


def save_response(db, event_id, user_id, **values):
    db.execute(insert(EventResponseRow).values(event_id=event_id, user_id=user_id,
               **values).on_conflict_do_update(index_elements=["event_id", "user_id"],
                                               set_=values))


def response_rows(db, event):
    return db.execute(select(UserRow, EventResponseRow)
        .join_from(UserRow, MembershipRow, MembershipRow.user_id == UserRow.id)
        .outerjoin(EventResponseRow, (EventResponseRow.event_id == event.id) &
                   (EventResponseRow.user_id == UserRow.id))
        .where(MembershipRow.group_id == event.group_id)
        .order_by(MembershipRow.id)).all()


@app.get("/events/{event_id}/responses")
def responses(event_id: int, user: UserRow = Depends(current_user),
              db: Session = Depends(get_db)):
    event = get_event_for(db, event_id, user)
    return [{"username": member.username,
             "availability": (reply.availability if reply else None) or "pending",
             "attendance": (reply.attendance if reply else None) or "pending"}
            for member, reply in response_rows(db, event)]


@app.post("/events/{event_id}/remind-pending")
def remind_pending(event_id: int, user: UserRow = Depends(current_user),
                   db: Session = Depends(get_db)):
    begin_write(db)
    event = get_event_for(db, event_id, user)
    require_organizer(db, user, event.group_id)
    if event.status != "planning":
        raise HTTPException(409, "event is not open for changes")
    created = sum(notifications.enqueue(db, event, member, "availability_request")
                  for member, reply in response_rows(db, event)
                  if not reply or not reply.availability)
    db.commit()
    return {"created": created}


def notify_quorum_loss(db, event):
    going = db.scalar(select(func.count()).select_from(EventResponseRow).where(
        EventResponseRow.event_id == event.id, EventResponseRow.attendance == "going"))
    if going == event.min_players - 1:
        organizers = db.scalars(select(UserRow).join(MembershipRow).where(
            MembershipRow.group_id == event.group_id, MembershipRow.role == "organizer"))
        for organizer in organizers:
            notifications.enqueue(db, event, organizer, "quorum_lost")


@app.put("/events/{event_id}/attendance")
def set_attendance(event_id: int, data: AttendanceIn, user: UserRow = Depends(current_user),
                   db: Session = Depends(get_db)):
    begin_write(db)
    event = get_event_for(db, event_id, user)
    if event.status != "confirmed":
        raise HTTPException(409, "attendance requires a confirmed event")
    old = db.get(EventResponseRow, (event_id, user.id))
    was_going = old is not None and old.attendance == "going"
    save_response(db, event_id, user.id, attendance=data.attendance)
    if was_going and data.attendance == "not_going":
        notify_quorum_loss(db, event)
    db.commit()
    return {"attendance": data.attendance}
