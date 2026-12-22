import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import (ForeignKey, UniqueConstraint, delete, exists, select,
                        update)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from database import Base, get_db
from models import EventResponseRow, EventRow, MembershipRow, UserRow
from notification_messages import notification_message
from time_utils import as_utc
from auth import current_user


# ---------- таблицы ----------

class NotificationRow(Base):
    __tablename__ = "notifications"
    # одно и то же уведомление одному человеку не создаётся дважды
    __table_args__ = (UniqueConstraint("user_id", "event_id", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    kind: Mapped[str]  # confirmed, cancelled, reminder_24h, reminder_1h
    message: Mapped[str]
    created_at: Mapped[datetime]
    read_at: Mapped[datetime | None] = mapped_column(default=None)


class ChannelRow(Base):
    """Куда доставлять: у пользователя не больше одного канала каждого типа."""
    __tablename__ = "notification_channels"
    __table_args__ = (UniqueConstraint("user_id", "kind"),
                      UniqueConstraint("kind", "address"))

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str]       # сейчас только "telegram"
    address: Mapped[str]    # для Telegram это chat id
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime]


class ChannelLinkRow(Base):
    __tablename__ = "notification_link_codes"

    code: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str]
    expires_at: Mapped[datetime]


class DeliveryRow(Base):
    """Отметка «это уведомление доставлено в этот канал»."""
    __tablename__ = "notification_deliveries"
    __table_args__ = (UniqueConstraint("notification_id", "channel_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_id: Mapped[int] = mapped_column(
        ForeignKey("notifications.id"), index=True)
    channel_id: Mapped[int] = mapped_column(
        ForeignKey("notification_channels.id"), index=True)
    sent_at: Mapped[datetime]


# ---------- логика ----------

def _due_kinds(event: EventRow, now: datetime) -> list[str]:
    """Какие уведомления сейчас положены по этому событию."""
    if event.status == "cancelled":
        return ["cancelled"]
    kinds = ["confirmed"]
    if event.chosen_start is not None:
        start = as_utc(event.chosen_start)
        if start - timedelta(hours=24) <= now < start - timedelta(hours=1):
            kinds.append("reminder_24h")
        elif start - timedelta(hours=1) <= now < start:
            kinds.append("reminder_1h")
    return kinds


def enqueue(db, event, member, kind, now=None):
    # Each new downward crossing is a separate occurrence in the inbox.
    stored_kind = f"quorum_lost/{secrets.token_hex(12)}" if kind == "quorum_lost" else kind
    result = db.execute(insert(NotificationRow).values(
        user_id=member.id, event_id=event.id, kind=stored_kind,
        message=notification_message(kind, event, member.timezone),
        created_at=now or datetime.now(timezone.utc),
    ).on_conflict_do_nothing(index_elements=["user_id", "event_id", "kind"]))
    return result.rowcount


def generate_notifications(db: Session, now: datetime | None = None) -> int:
    """Создаёт недостающие уведомления по текущему состоянию событий.
    Безопасно вызывать сколько угодно раз: дублей не будет.
    Возвращает, сколько уведомлений создано."""
    now = as_utc(now) if now else datetime.now(timezone.utc)
    events = db.scalars(
        select(EventRow).where(EventRow.status.in_(("confirmed", "cancelled")))
    ).all()

    created = 0
    for event in events:
        kinds = _due_kinds(event, now)
        members = db.scalars(
            select(UserRow)
            .join(MembershipRow, MembershipRow.user_id == UserRow.id)
            .where(MembershipRow.group_id == event.group_id)
        ).all()
        rows = db.execute(
            select(NotificationRow.user_id, NotificationRow.kind)
            .where(NotificationRow.event_id == event.id)
        ).all()
        existing = {(user_id, kind) for user_id, kind in rows}

        for member in members:
            for kind in kinds:
                if (member.id, kind) in existing:
                    continue
                created += enqueue(db, event, member, kind, now)
    db.commit()
    return created


# ---------- API: уведомления пользователя ----------

router = APIRouter(tags=["notifications"])


def _out(n: NotificationRow, tz_name: str) -> dict:
    return {
        "id": n.id, "event_id": n.event_id, "kind": n.kind.partition("/")[0],
        "message": n.message,
        "created_at": as_utc(n.created_at).astimezone(ZoneInfo(tz_name)),
        "read": n.read_at is not None,
    }


@router.get("/me/notifications")
def list_notifications(unread_only: bool = False,
                       limit: int = Query(50, ge=1, le=200),
                       user: UserRow = Depends(current_user),
                       db: Session = Depends(get_db)):
    query = select(NotificationRow).where(NotificationRow.user_id == user.id)
    if unread_only:
        query = query.where(NotificationRow.read_at.is_(None))
    rows = db.scalars(query.order_by(NotificationRow.id.desc()).limit(limit))
    return [_out(n, user.timezone) for n in rows]


@router.post("/me/notifications/read-all")
def read_all(user: UserRow = Depends(current_user),
             db: Session = Depends(get_db)):
    result = db.execute(
        update(NotificationRow)
        .where(NotificationRow.user_id == user.id,
               NotificationRow.read_at.is_(None))
        .values(read_at=datetime.now(timezone.utc))
    )
    db.commit()
    return {"marked": result.rowcount}


@router.post("/me/notifications/{notification_id}/read")
def read_one(notification_id: int, user: UserRow = Depends(current_user),
             db: Session = Depends(get_db)):
    row = db.get(NotificationRow, notification_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "notification not found")
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        db.commit()
    return _out(row, user.timezone)


# ---------- API: каналы доставки ----------

LINK_CODE_MINUTES = 10
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # без похожих O/0, I/1
ChannelKind = Literal["telegram"]


class LinkIn(BaseModel):
    code: str = Field(min_length=4, max_length=16)
    kind: ChannelKind
    address: str = Field(min_length=1, max_length=100)


class DeliveredIn(BaseModel):
    notification_id: int
    channel_id: int


def _service_auth(x_service_key: str | None = Header(default=None)):
    expected = os.environ.get("NOTIFY_SERVICE_KEY")
    if not expected:
        raise HTTPException(503, "delivery service is not configured")
    if x_service_key is None or not secrets.compare_digest(
            x_service_key.encode(), expected.encode()):
        raise HTTPException(401, "bad service key")


@router.post("/me/notifications/channels/{kind}/link-code")
def channel_link_code(kind: ChannelKind,
                      user: UserRow = Depends(current_user),
                      db: Session = Depends(get_db)):
    db.execute(delete(ChannelLinkRow).where(ChannelLinkRow.user_id == user.id,
                                            ChannelLinkRow.kind == kind))
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    expires = datetime.now(timezone.utc) + timedelta(minutes=LINK_CODE_MINUTES)
    db.add(ChannelLinkRow(code=code, user_id=user.id, kind=kind,
                          expires_at=expires))
    db.commit()
    return {"code": code, "expires_in_minutes": LINK_CODE_MINUTES}


@router.get("/me/notifications/channels")
def list_channels(user: UserRow = Depends(current_user),
                  db: Session = Depends(get_db)):
    rows = db.scalars(select(ChannelRow).where(ChannelRow.user_id == user.id))
    return [{"kind": c.kind, "active": c.active} for c in rows]


@router.delete("/me/notifications/channels/{kind}")
def unlink_channel(kind: ChannelKind, user: UserRow = Depends(current_user),
                   db: Session = Depends(get_db)):
    channel = db.scalar(select(ChannelRow).where(
        ChannelRow.user_id == user.id, ChannelRow.kind == kind))
    if channel is None:
        raise HTTPException(404, "channel not linked")
    db.execute(delete(DeliveryRow).where(DeliveryRow.channel_id == channel.id))
    db.delete(channel)
    db.commit()
    return {"unlinked": kind}


# ---------- API: служебные эндпоинты для скриптов доставки ----------

@router.post("/notify/link", dependencies=[Depends(_service_auth)])
def service_link(data: LinkIn, db: Session = Depends(get_db)):
    row = db.get(ChannelLinkRow, data.code.strip().upper())
    if row is None or row.kind != data.kind:
        raise HTTPException(404, "invalid or expired code")
    if as_utc(row.expires_at) < datetime.now(timezone.utc):
        db.delete(row)
        db.commit()
        raise HTTPException(404, "invalid or expired code")

    taken = db.scalar(select(ChannelRow).where(
        ChannelRow.kind == data.kind, ChannelRow.address == data.address,
        ChannelRow.user_id != row.user_id))
    if taken:
        raise HTTPException(409, "this address is already linked")

    now = datetime.now(timezone.utc)
    channel = db.scalar(select(ChannelRow).where(
        ChannelRow.user_id == row.user_id, ChannelRow.kind == data.kind))
    if channel is None:
        db.add(ChannelRow(user_id=row.user_id, kind=data.kind,
                          address=data.address, created_at=now))
    else:  # повторная привязка: меняем адрес и включаем канал
        channel.address = data.address
        channel.active = True
        channel.created_at = now

    user = db.get(UserRow, row.user_id)
    db.delete(row)
    db.commit()
    return {"username": user.username}


@router.get("/notify/pending", dependencies=[Depends(_service_auth)])
def service_pending(kind: ChannelKind, limit: int = Query(50, ge=1, le=200),
                    db: Session = Depends(get_db)):
    already = exists().where(DeliveryRow.notification_id == NotificationRow.id,
                             DeliveryRow.channel_id == ChannelRow.id)
    answered = exists().where(EventResponseRow.user_id == ChannelRow.user_id,
                              EventResponseRow.event_id == EventRow.id,
                              EventResponseRow.availability.is_not(None))
    now = datetime.now(timezone.utc)
    rows = db.execute(
        select(NotificationRow, ChannelRow, EventRow, UserRow.timezone)
        .join(ChannelRow, ChannelRow.user_id == NotificationRow.user_id)
        .join(EventRow, EventRow.id == NotificationRow.event_id)
        .join(UserRow, UserRow.id == ChannelRow.user_id)
        .join(MembershipRow, (MembershipRow.group_id == EventRow.group_id) &
              (MembershipRow.user_id == UserRow.id))
        .where((NotificationRow.kind != "availability_request") |
               ((EventRow.status == "planning") & ~answered),
               (NotificationRow.kind != "reminder_1h") | (EventRow.chosen_start > now),
               (NotificationRow.kind != "reminder_24h") |
               (EventRow.chosen_start > now + timedelta(hours=1)),
               ChannelRow.kind == kind,
               ChannelRow.active.is_(True),
               ((EventRow.status != 'cancelled') | (NotificationRow.kind == 'cancelled')),
               NotificationRow.created_at >= ChannelRow.created_at,
               ~already)
        .order_by(NotificationRow.id)
        .limit(limit)
    )
    return [{"notification_id": n.id, "channel_id": c.id,
             "address": c.address, "message": notification_message(n.kind.partition('/')[0], event, tz),
             "expires_at": as_utc(event.chosen_start) - timedelta(
                 hours=1 if n.kind == "reminder_24h" else 0)
             if n.kind in ("reminder_24h", "reminder_1h") else None}
            for n, c, event, tz in rows]


@router.post("/notify/delivered", dependencies=[Depends(_service_auth)])
def service_delivered(data: DeliveredIn, db: Session = Depends(get_db)):
    note = db.get(NotificationRow, data.notification_id)
    channel = db.get(ChannelRow, data.channel_id)
    if note is None or channel is None or note.user_id != channel.user_id:
        raise HTTPException(404, "not found")
    db.execute(insert(DeliveryRow).values(
        notification_id=note.id, channel_id=channel.id,
        sent_at=datetime.now(timezone.utc),
    ).on_conflict_do_nothing(index_elements=["notification_id", "channel_id"]))
    db.commit()
    return {"ok": True}


@router.post("/notify/channels/{channel_id}/disable",
             dependencies=[Depends(_service_auth)])
def service_disable(channel_id: int, db: Session = Depends(get_db)):
    channel = db.get(ChannelRow, channel_id)
    if channel is None:
        raise HTTPException(404, "not found")
    channel.active = False
    db.commit()
    return {"ok": True}