"""
This is the Telegram Bot API client. The base address is a setting,
so the same code talks to real Telegram or to the simulator.
"""
import json
import urllib.error
import urllib.request

from ..config import get_settings


class TelegramError(Exception):
    pass


class Bot:
    def __init__(self, base:str | None = None, token:str | None = None, timeout:float = 25):
        settings = get_settings()
        self.base = (base or settings.telegram_api_base).rstrip("/")
        self.token = token or settings.telegram_bot_token
        self.timeout = timeout

    def _url(self, method:str):
        return f"{self.base}/bot{self.token}/{method}"

    def call(self, method:str, **params):
        req = urllib.request.Request(self._url(method), data=json.dumps(params).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout + params.get("timeout", 0)) as file:
                body = file.read()
        except urllib.error.HTTPError as err:
            body = err.read()
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise TelegramError(f"{method}: {type(err).__name__}") from err
        try:
            data = json.loads(body)
        except ValueError:
            raise TelegramError(f"{method}: not a JSON reply")
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', 'error')}")
        return data["result"]

    def get_me(self):
        return self.call("getMe")

    def delete_webhook(self):
        return self.call("deleteWebhook")

    def get_updates(self, offset:int | None, timeout:int = 0):
        params = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        return self.call("getUpdates", **params)

    def send_message(self, chat_id:str, text:str):
        return self.call("sendMessage", chat_id=int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id, text=text)
