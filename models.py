from datetime import datetime
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import ForeignKey, UniqueConstraint
from database import Base


class GroupRow(Base):
    __tablename__ = "game_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    invite_token: Mapped[str | None] = mapped_column(
        unique=True, index=True, default=None
    )


class MembershipRow(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "group_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    group_id: Mapped[int] = mapped_column(ForeignKey("game_groups.id"))
    role: Mapped[str]  # "organizer" или "member"


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("game_groups.id"))
    title: Mapped[str]
    duration_min: Mapped[int]
    min_players: Mapped[int]
    status: Mapped[str] = mapped_column(default="planning")
    chosen_start: Mapped[datetime | None] = mapped_column(default=None)


class WindowRow(Base):
    __tablename__ = "windows"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    user: Mapped[str] = mapped_column(index=True)
    start: Mapped[datetime]
    end: Mapped[datetime]

class UserRow(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(unique=True, index=True)
    timezone: Mapped[str] = mapped_column(
    default="Europe/Moscow", server_default="Europe/Moscow"
    )
    password_hash: Mapped[str]

class EventResponseRow(Base):
    __tablename__ = "event_responses"

    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    availability: Mapped[str | None]
    attendance: Mapped[str | None]
