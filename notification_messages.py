from zoneinfo import ZoneInfo

from models import EventRow
from time_utils import as_utc


def notification_message(kind: str, event: EventRow, tz_name: str) -> str:
    when = ""
    if event.chosen_start is not None:
        local = as_utc(event.chosen_start).astimezone(ZoneInfo(tz_name))
        when = local.strftime("%d.%m.%Y %H:%M")
    title = event.title
    if kind == "confirmed":
        return f"Время выбрано: «{title}», {when}"
    if kind == "cancelled":
        return f"Событие «{title}» отменено"
    if kind == "availability_request":
        return f"Укажите удобное время для игры «{title}»."
    if kind == "quorum_lost":
        return f"На игру «{title}» снова требуется игрок. Проверьте состав."
    if kind in ("reminder_24h", "reminder_1h"):
        return f"Напоминание: «{title}» состоится {when}"
    raise ValueError(f"Unknown notification kind: {kind}" )


LINK_OK = "Уведомления подключены."
LINK_FAILED = "Код не подошёл. Получите новый код в планировщике."
LINK_HELP = "Для подключения пришлите /start и код из планировщика."
