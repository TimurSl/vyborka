# 🤔 Vyborka: a "would you rather" Telegram bot

> ⚠️ **This is pure vibe-coded crap, made just for fun.** We don't recommend looking
> at what's inside at all. It works, and that's enough.

A Telegram bot with "would you rather" questions. You add questions in a web panel, the bot posts
them to chats with two buttons, and when someone presses one it tells the chat who picked what:

> **Alex** выбрал вариант 1: …

The bot's own messages and the panel are in Russian. Python standard library only, SQLite storage,
NixOS module included.

## Features

- **Autopost.** Every 6 hours (configurable) the bot posts a random question to every group it
  has been added to. Questions are dealt like a deck: no repeats until every one has been shown.
- **`/vopros` command** in any chat with the bot: a random question right now.
- **Inline mode.** Type `@your_bot` in any chat: "🎲 Случайный вопрос" comes first, then a few
  more random ones. Type a word to search questions containing it.
- **Buttons.** One vote per person per post. Pressing again only shows a toast
  ("you already picked option N") and writes nothing to the chat, so the buttons can't be spammed.
  The buttons show the score: `1️⃣ Вариант 1 · 3`.
- **Web panel** behind a password: add, edit, disable or delete questions, bulk import,
  per-question stats (times shown, votes for each option), and a chat list with an autopost
  toggle and a "post now" button.

### Why inline votes are appended to the message

An inline message is sent by the user, not the bot, and the bot may not be in that chat at all,
so Telegram won't let it post separate messages there. In inline messages the bot appends a
"Выбрали: 1️⃣ Alex, 2️⃣ Sam…" list to the message itself. In groups where the bot is a member
it replies to the question with a separate message.

## BotFather setup

1. `/newbot` to get a token.
2. `/setinline`, pick the bot, enter a placeholder such as `вопрос…`. Inline mode won't work without it.
3. Add the bot to a group. It doesn't need admin rights. In a channel the bot must be an admin,
   and the channel goes into `chatIds`.

Privacy mode (`/setprivacy`) can stay on: the bot still learns about new chats and gets its commands.

## Deploying on NixOS

```nix
# flake.nix
inputs.vyborka.url = "github:TimurSl/vyborka";
inputs.vyborka.inputs.nixpkgs.follows = "nixpkgs";
# modules = [ ... vyborka.nixosModules.default ];
```

```nix
services.vyborka = {
  enable = true;
  domain = "vybor.example.com";                 # nginx + ACME, optional
  telegramTokenFile = config.age.secrets."vyborka-telegram-token".path;
  panelPasswordFile = config.age.secrets."vyborka-panel-password".path;
  # intervalHours = 6;
  # chatIds = ["@my_channel"];
};
```

Secrets are read through systemd `LoadCredential` and never end up in the Nix store.

### `services.vyborka` options

| Option | Default | What it does |
|---|---|---|
| `enable` | `false` | Enable the service |
| `host` / `port` | `127.0.0.1` / `8096` | Where the panel listens |
| `domain` | `null` | nginx vhost with ACME in front of the panel |
| `secureCookie` | `auto` | Secure flag on the login cookie: `auto` sets it only for https requests, so plain http (e.g. an SSH tunnel) works too |
| `telegramTokenFile` | `null` | File with the bot token. Without it only the panel runs |
| `panelPasswordFile` | `null` | File with the panel password. Without it the panel is locked |
| `intervalHours` | `6` | How often to post to each chat |
| `postToAllChats` | `true` | New groups get autopost right away. `false`: enable it by hand in the panel |
| `chatIds` | `[]` | Chats and channels that always get posts (`"@channel"`, `-100…`) |
| `voteTemplate` | `{name} выбрал вариант {n}: {text}` | Message after a button press |
| `telegramApiUrl` | `https://api.telegram.org` | Self-hosted telegram-bot-api server, if any |

The first autopost to a new group comes one interval after the bot joins, not immediately.
For an immediate one there's "post now" in the panel and `/vopros` in the chat.

## Bulk import format

```
cats | dogs
tea ИЛИ coffee

be able to fly
ИЛИ
be able to turn invisible
```

One line with `|` or ` ИЛИ ` (Russian "or", any case), or a block of option, an `ИЛИ` line,
option, with blocks separated by blank lines. `vyborka import file.txt` takes the same format.

## Command line

```
vyborka serve                 # bot + panel + autopost (what systemd runs)
vyborka init                  # create the database
vyborka add "option 1" "option 2"
vyborka import questions.txt
vyborka list
vyborka post -1001234567890   # post a question to a chat now
```

Environment variables: `VYBORKA_DB`, `VYBORKA_PORT`, `VYBORKA_TELEGRAM_TOKEN_FILE`,
`VYBORKA_PANEL_PASSWORD_FILE`, `VYBORKA_INTERVAL_HOURS`, `VYBORKA_CHAT_IDS` and the rest,
named after the fields in `vyborka/config.py`.

## Development

```
nix develop   # or any python3 >= 3.10
python -m unittest discover -s tests -t .
VYBORKA_PANEL_PASSWORD=dev VYBORKA_TELEGRAM_TOKEN=123:abc python -m vyborka serve
```

Tests also run during the package build (`checkPhase`).
