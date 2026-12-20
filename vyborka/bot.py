"""Bot logic: posts with buttons, votes, inline mode, scheduled autoposting."""

import html
import logging
import random
import re
import threading
import time

from . import db
from .config import DEFAULT_VOTE_TEMPLATE
from .telegram import MAX_LEN, TelegramError

log = logging.getLogger("vyborka.bot")

COMMANDS = {"vopros", "vybor", "question", "wyr", "random"}
CMD_RE = re.compile(r"^/([A-Za-z_]+)(?:@([A-Za-z0-9_]+))?(?:\s|$)")
ALLOWED_UPDATES = ["message", "callback_query", "inline_query", "my_chat_member"]
MAX_INLINE_VOTERS = 40
DIGITS = {1: "1️⃣", 2: "2️⃣"}

HELP = (
    "🤔 <b>Что выберешь?</b>\n\n"
    "Я задаю вопросы «или-или», а вы жмёте кнопки.\n\n"
    "• Добавь меня в группу, и я буду сам кидать туда вопрос по расписанию.\n"
    "• /vopros — случайный вопрос прямо сейчас.\n"
    "• В любом чате напиши <code>@{username}</code> и выбери вопрос из списка."
)


def esc(text):
    return html.escape(str(text), quote=False)


def display_name(user):
    name = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p).strip()
    if not name and user.get("username"):
        name = "@" + user["username"]
    return (name or "Кто-то")[:64]


def question_text(q):
    return (f"🤔 <b>Что выберешь?</b>\n\n"
            f"{DIGITS[1]} {esc(q['a'])}\n\n"
            f"<i>или</i>\n\n"
            f"{DIGITS[2]} {esc(q['b'])}")


def keyboard(qid, counts=None):
    counts = counts or {1: 0, 2: 0}

    def label(n):
        c = counts.get(n, 0)
        return f"{DIGITS[n]} Вариант {n}" + (f" · {c}" if c else "")

    return {"inline_keyboard": [[
        {"text": label(1), "callback_data": f"v:{qid}:1"},
        {"text": label(2), "callback_data": f"v:{qid}:2"},
    ]]}


def vote_text(template, name, n, option):
    """Template with {name}, {n}, {text}. Plain replace instead of str.format, so a template can't do anything else."""
    t = template or DEFAULT_VOTE_TEMPLATE
    if "{name}" not in t:
        t = DEFAULT_VOTE_TEMPLATE
    out = esc(t).replace("{name}", f"<b>{esc(name)}</b>").replace("{n}", str(n))
    return out.replace("{text}", esc(option))[:MAX_LEN]


def inline_text(q, voters):
    base = question_text(q)
    if not voters:
        return base
    lines = [f"{DIGITS[v['choice']]} {esc(v['name'])}" for v in voters[:MAX_INLINE_VOTERS]]
    if len(voters) > MAX_INLINE_VOTERS:
        lines.append(f"…и ещё {len(voters) - MAX_INLINE_VOTERS}")
    text = base + "\n\n<b>Выбрали:</b>\n" + "\n".join(lines)
    return text if len(text) <= MAX_LEN else base


class VyborkaBot:
    def __init__(self, conn, cfg, api, rng=random):
        self.conn = conn
        self.cfg = cfg
        self.api = api
        self.rng = rng
        self.username = ""
        self.lock = threading.Lock()

    # ------------------------------------------------ posting
    def post_question(self, chat_id, question=None, thread_id=None):
        """Send a question to a chat. Returns the Telegram message, or None if there are no questions."""
        q = question or db.pick_question(self.conn, self.rng)
        if q is None:
            return None
        msg = self.api.call("sendMessage", chat_id=chat_id, text=question_text(q), parse_mode="HTML",
                            message_thread_id=thread_id, reply_markup=keyboard(q["id"]))
        db.record_post(self.conn, db.post_key(msg["chat"]["id"], msg["message_id"]), q["id"],
                       msg["chat"]["id"], msg["message_id"])
        db.mark_posted(self.conn, q["id"])
        return msg

    def autopost(self, now=None):
        """One scheduler pass: posts to every chat whose interval has passed."""
        now = time.time() if now is None else now
        sent = 0
        with self.lock:
            due = db.chats_due(self.conn, now, self.cfg.interval_hours, self.cfg.fixed_chats())
        for chat in due:
            cid = chat["chat_id"]
            try:
                if self.post_question(cid) is not None:
                    sent += 1
                db.touch_chat(self.conn, cid, now)
            except TelegramError as e:
                self._on_send_error(cid, e, now)
        return sent

    def _on_send_error(self, chat_id, e, now):
        new_id = e.parameters.get("migrate_to_chat_id")
        if new_id:
            log.info("chat %s migrated to supergroup %s", chat_id, new_id)
            db.migrate_chat(self.conn, chat_id, new_id)
            return
        if e.parameters.get("retry_after"):
            log.warning("Telegram asks to slow down (%s): %s", chat_id, e)
            return
        msg = str(e).lower()
        if e.code in (400, 403) and any(s in msg for s in (
                "kicked", "not a member", "chat not found", "blocked", "deactivated",
                "not enough rights", "have no rights", "need administrator")):
            log.info("bot is not in chat %s or lacks rights, disabling: %s", chat_id, e)
            db.set_chat_active(self.conn, chat_id, False)
        else:
            log.warning("failed to post to %s: %s", chat_id, e)
        db.touch_chat(self.conn, chat_id, now)

    # ------------------------------------------------ updates
    def handle(self, upd):
        try:
            if "callback_query" in upd:
                self.on_callback(upd["callback_query"])
            elif "inline_query" in upd:
                self.on_inline(upd["inline_query"])
            elif "my_chat_member" in upd:
                self.on_member(upd["my_chat_member"])
            elif "message" in upd:
                self.on_message(upd["message"])
        except TelegramError as e:
            log.warning("Telegram error on update %s: %s", upd.get("update_id"), e)

    def on_member(self, m):
        chat = m["chat"]
        status = m.get("new_chat_member", {}).get("status")
        active = status in ("member", "administrator", "creator", "restricted")
        if chat.get("type") == "private":
            return
        db.upsert_chat(self.conn, chat["id"], chat.get("title", ""), chat.get("type", ""), active,
                       self.cfg.post_to_all_chats)
        log.info("chat %s (%s): %s", chat["id"], chat.get("title", ""), status)

    def on_message(self, msg):
        chat = msg["chat"]
        if msg.get("migrate_to_chat_id"):
            db.migrate_chat(self.conn, chat["id"], msg["migrate_to_chat_id"])
            return
        if chat.get("type") in ("group", "supergroup"):
            db.upsert_chat(self.conn, chat["id"], chat.get("title", ""), chat["type"], True,
                           self.cfg.post_to_all_chats)
        m = CMD_RE.match(msg.get("text") or "")
        if not m:
            return
        cmd, target = m.group(1).lower(), m.group(2)
        if target and self.username and target.lower() != self.username.lower():
            return
        thread = msg.get("message_thread_id") if msg.get("is_topic_message") else None
        if cmd in ("start", "help"):
            if chat.get("type") == "private" or target:
                self.api.call("sendMessage", chat_id=chat["id"], parse_mode="HTML",
                              message_thread_id=thread,
                              text=HELP.replace("{username}", esc(self.username or "bot")))
        elif cmd in COMMANDS:
            if self.post_question(chat["id"], thread_id=thread) is None:
                self.api.call("sendMessage", chat_id=chat["id"], message_thread_id=thread,
                              text="Вопросов пока нет. Добавь их в веб-панели.")

    def on_callback(self, cq):
        data = cq.get("data") or ""
        parts = data.split(":")
        if len(parts) != 3 or parts[0] != "v" or not parts[1].isdigit() or parts[2] not in ("1", "2"):
            self.api.call("answerCallbackQuery", callback_query_id=cq["id"])
            return
        qid, choice = int(parts[1]), int(parts[2])
        q = db.get_question(self.conn, qid)
        if q is None:
            self.api.call("answerCallbackQuery", callback_query_id=cq["id"],
                          text="Этот вопрос удалили.")
            return
        user = cq["from"]
        msg = cq.get("message")
        inline_id = cq.get("inline_message_id")
        if msg:
            key = db.post_key(msg["chat"]["id"], msg["message_id"])
        elif inline_id:
            key = db.post_key(inline_id=inline_id)
        else:
            self.api.call("answerCallbackQuery", callback_query_id=cq["id"])
            return

        new, was = db.record_vote(self.conn, key, qid, user["id"], display_name(user), choice)
        if not new:
            self.api.call("answerCallbackQuery", callback_query_id=cq["id"],
                          text=f"Ты уже выбрал вариант {was}")
            return
        self.api.call("answerCallbackQuery", callback_query_id=cq["id"],
                      text=f"Записал: вариант {choice}")

        option = q["a"] if choice == 1 else q["b"]
        counts = db.vote_counts(self.conn, key)
        if msg:
            chat_id = msg["chat"]["id"]
            self.api.call("sendMessage", chat_id=chat_id, parse_mode="HTML",
                          text=vote_text(self.cfg.vote_template, display_name(user), choice, option),
                          reply_parameters={"message_id": msg["message_id"],
                                            "allow_sending_without_reply": True})
            try:
                self.api.call("editMessageReplyMarkup", chat_id=chat_id,
                              message_id=msg["message_id"], reply_markup=keyboard(qid, counts))
            except TelegramError as e:  # "message is not modified" and old messages
                log.debug("buttons not updated: %s", e)
        else:
            # inline message: the bot may not be in that chat and can't post there,
            # so the vote is appended to the message itself
            try:
                self.api.call("editMessageText", inline_message_id=inline_id, parse_mode="HTML",
                              text=inline_text(q, db.voters(self.conn, key)),
                              reply_markup=keyboard(qid, counts))
            except TelegramError as e:
                log.debug("inline message not updated: %s", e)

    def on_inline(self, iq):
        text = (iq.get("query") or "").strip()
        if text:
            rows = db.search_questions(self.conn, text, 10)
            first = None
        else:
            first = db.pick_question(self.conn, self.rng)
            rows = [r for r in db.random_questions(self.conn, 10, self.rng)
                    if not first or r["id"] != first["id"]][:9]
        results = []

        def article(q, title):
            results.append({
                "type": "article",
                "id": f"q{q['id']}-{len(results)}",
                "title": title[:100],
                "description": f"{q['a'][:60]} … или … {q['b'][:60]}",
                "input_message_content": {"message_text": question_text(q), "parse_mode": "HTML"},
                "reply_markup": keyboard(q["id"]),
            })

        if first:
            article(first, "🎲 Случайный вопрос")
        for q in rows:
            article(q, q["a"])
        self.api.call("answerInlineQuery", inline_query_id=iq["id"], results=results,
                      cache_time=0, is_personal=True)

    # ------------------------------------------------ loops
    def setup(self):
        me = self.api.call("getMe")
        self.username = me.get("username", "")
        db.set_meta(self.conn, "bot_username", self.username)
        if not me.get("supports_inline_queries"):
            log.warning("inline mode is off: enable it with /setinline in @BotFather")
        cmds = [{"command": "vopros", "description": "Случайный вопрос «что выберешь?»"},
                {"command": "help", "description": "Что умеет бот"}]
        try:
            self.api.call("setMyCommands", commands=cmds)
        except TelegramError as e:
            log.warning("setMyCommands: %s", e)
        log.info("bot @%s ready", self.username)

    def poll_forever(self, stop):
        offset = int(db.get_meta(self.conn, "tg_offset", "0"))
        backoff = 1
        while not stop.is_set():
            try:
                updates = self.api.call("getUpdates", http_timeout=70, offset=offset or None,
                                        timeout=50, allowed_updates=ALLOWED_UPDATES)
                backoff = 1
            except Exception as e:  # network, 409 from a second instance, etc.
                log.warning("getUpdates: %s", e)
                stop.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue
            for upd in updates:
                offset = upd["update_id"] + 1
                try:
                    self.handle(upd)
                except Exception:
                    log.exception("update %s failed", upd.get("update_id"))
                db.set_meta(self.conn, "tg_offset", offset)

    def schedule_forever(self, stop, every=60):
        while not stop.is_set():
            try:
                self.autopost()
            except Exception:
                log.exception("autopost failed")
            stop.wait(every)
