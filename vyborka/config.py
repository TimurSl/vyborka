"""Settings from VYBORKA_* environment variables. Secrets are read from files."""

import os
from dataclasses import dataclass, fields

DEFAULT_VOTE_TEMPLATE = "{name} выбрал вариант {n}: {text}"


def _bool(v):
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def read_secret(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


@dataclass
class Config:
    db: str = "vyborka.sqlite3"
    host: str = "127.0.0.1"
    port: int = 8096
    # Secure flag on the panel cookie: auto (only for https requests, judged by
    # X-Forwarded-Proto from a local proxy), always or never
    secure_cookie: str = "auto"
    # how often (hours) the bot posts a random question to every chat
    interval_hours: float = 6.0
    # autopost is on by default in every group the bot joins (otherwise enable it in the panel)
    post_to_all_chats: bool = True
    # comma-separated chats/channels that always get posts (e.g. a channel where the bot is admin)
    chat_ids: str = ""
    # message after a vote: {name}, {n}, {text}
    vote_template: str = DEFAULT_VOTE_TEMPLATE
    # self-hosted Bot API server (telegram-bot-api), if any
    api_url: str = "https://api.telegram.org"
    # secret files (systemd LoadCredential puts them into $CREDENTIALS_DIRECTORY)
    telegram_token_file: str = ""
    panel_password_file: str = ""
    # for local development and tests
    telegram_token: str = ""
    panel_password: str = ""

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        cfg = cls()
        for f in fields(cls):
            key = "VYBORKA_" + f.name.upper()
            if key not in env:
                continue
            raw = env[key]
            if f.type in (int, "int"):
                setattr(cfg, f.name, int(raw))
            elif f.type in (float, "float"):
                setattr(cfg, f.name, float(raw))
            elif f.type in (bool, "bool"):
                setattr(cfg, f.name, _bool(raw))
            else:
                setattr(cfg, f.name, raw)
        creds = env.get("CREDENTIALS_DIRECTORY")
        if creds:
            if not cfg.telegram_token_file and os.path.exists(os.path.join(creds, "telegram-token")):
                cfg.telegram_token_file = os.path.join(creds, "telegram-token")
            if not cfg.panel_password_file and os.path.exists(os.path.join(creds, "panel-password")):
                cfg.panel_password_file = os.path.join(creds, "panel-password")
        return cfg

    def token(self):
        if self.telegram_token:
            return self.telegram_token
        if self.telegram_token_file:
            return read_secret(self.telegram_token_file)
        return ""

    def password(self):
        if self.panel_password:
            return self.panel_password
        if self.panel_password_file:
            return read_secret(self.panel_password_file)
        return ""

    def fixed_chats(self):
        return [c.strip() for c in self.chat_ids.split(",") if c.strip()]
