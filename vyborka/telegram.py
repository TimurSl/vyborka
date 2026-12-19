"""Telegram Bot API client, standard library only."""

import json
import urllib.error
import urllib.request

MAX_LEN = 4096


class TelegramError(Exception):
    def __init__(self, message, code=None, parameters=None):
        super().__init__(message)
        self.code = code
        self.parameters = parameters or {}


class Bot:
    def __init__(self, token, base="https://api.telegram.org", opener=urllib.request.urlopen):
        self.token = token
        self.base = (base or "https://api.telegram.org").rstrip("/")
        self.opener = opener

    def call(self, method, http_timeout=20, **params):
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        req = urllib.request.Request(
            f"{self.base}/bot{self.token}/{method}",
            data=data, headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener(req, timeout=http_timeout) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode())
            except ValueError:
                raise TelegramError(f"{method}: HTTP {e.code}", e.code) from None
        if not payload.get("ok"):
            raise TelegramError(f"{method}: {payload.get('description')}",
                                payload.get("error_code"), payload.get("parameters"))
        return payload.get("result")
