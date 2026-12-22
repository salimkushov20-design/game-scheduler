"""Run one polling worker per Telegram bot."""
import logging
import os
import time
from datetime import datetime, timezone

import httpx

from notification_messages import LINK_FAILED, LINK_HELP, LINK_OK


class TelegramWorker:
    def __init__(self, api, telegram):
        self.api = api
        self.telegram = telegram
        self.offset = None
        self.pending_ack = None
        self.link_reply = None

    def poll(self):
        params = {"allowed_updates": ["message"], "limit": 1}
        if self.offset is not None:
            params["offset"] = self.offset
        updates = self.telegram.post("getUpdates", json=params)
        updates.raise_for_status()
        for update in updates.json()["result"]:
            msg = update.get("message", {})
            chat = msg.get("chat", {})
            parts = msg.get("text", "").split()
            if chat.get("type") == "private" and parts[:1] == ["/start"]:
                text = LINK_HELP
                if len(parts) == 2:
                    result = self.api.post("/notify/link", json={
                        "code": parts[1], "kind": "telegram", "address": str(chat["id"])})
                    if result.status_code in (404, 409, 422):
                        text = LINK_FAILED
                    else:
                        result.raise_for_status()
                        text = LINK_OK
                self.link_reply = {"chat_id": chat["id"], "text": text}
            self.offset = update["update_id"] + 1

    def deliver(self):
        if self.pending_ack is None:
            response = self.api.get("/notify/pending", params={"kind": "telegram", "limit": 1})
            response.raise_for_status()
            items = response.json()
            if not items:
                return False
            item = items[0]
            expiry = item.get("expires_at")
            if expiry and datetime.fromisoformat(expiry) <= datetime.now(timezone.utc):
                return False
            sent = self.telegram.post("sendMessage", json={
                "chat_id": item["address"], "text": item["message"]})
            if sent.status_code == 403:
                self.pending_ack = (f"/notify/channels/{item['channel_id']}/disable", {})
            else:
                sent.raise_for_status()
                self.pending_ack = ("/notify/delivered", {
                    key: item[key] for key in ("channel_id", "notification_id")})
        path, data = self.pending_ack
        ack = self.api.post(path, json=data)
        if ack.status_code != 404:
            ack.raise_for_status()
        self.pending_ack = None
        return True

    def run_once(self):
        if self.link_reply is None:
            self.poll()
        if self.link_reply is not None:
            reply = self.telegram.post("sendMessage", json=self.link_reply)
            if reply.status_code != 403:
                reply.raise_for_status()
            self.link_reply = None
        return self.deliver()


def retry_delay(error):
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
        return max(1, int(error.response.json().get("parameters", {}).get("retry_after", 5)))
    return 5


def main():
    key = os.environ["NOTIFY_SERVICE_KEY"]
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    with httpx.Client(base_url=os.getenv("SCHEDULER_API_URL", "http://127.0.0.1:8000"),
                      headers={"X-Service-Key": key}, timeout=15) as api, httpx.Client(
            base_url=f"https://api.telegram.org/bot{token}/", timeout=15) as telegram:
        worker = TelegramWorker(api, telegram)
        while True:
            try:
                delay = 0.1 if worker.run_once() else 2
            except httpx.HTTPError as error:
                delay = retry_delay(error)
                logging.warning("Worker request failed (%s), retry in %ss",
                                type(error).__name__, delay)
            time.sleep(delay)


if __name__ == "__main__":
    main()
