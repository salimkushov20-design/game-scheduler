"""Отдельный процесс: раз в минуту создаёт уведомления и напоминания.
Запуск: python notifications_worker.py   (или с --once для одного прохода)"""
import sys
import time

from sqlalchemy.orm import Session

from database import engine
from notifications import generate_notifications

INTERVAL_SECONDS = 60


def run_once() -> int:
    with Session(engine) as db:
        return generate_notifications(db)


if __name__ == "__main__":
    once = "--once" in sys.argv
    while True:
        try:
            created = run_once()
            if created:
                print(f"создано уведомлений: {created}", flush=True)
        except Exception as exc:  # воркер не должен падать из-за одной ошибки
            print(f"ошибка воркера: {exc}", flush=True)
        if once:
            break
        time.sleep(INTERVAL_SECONDS)