import random
import unittest

from vyborka import db
from vyborka.bot import VyborkaBot, vote_text
from vyborka.config import Config
from vyborka.telegram import TelegramError


class FakeApi:
    def __init__(self):
        self.calls = []
        self.next_id = 100
        self.fail = {}

    def call(self, method, http_timeout=20, **params):
        self.calls.append((method, params))
        if method in self.fail:
            raise self.fail[method]
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id, "chat": {"id": int(params["chat_id"])
                    if str(params["chat_id"]).lstrip("-").isdigit() else -777}}
        if method == "getMe":
            return {"username": "vybor_bot", "supports_inline_queries": True}
        return True

    def of(self, method):
        return [p for m, p in self.calls if m == method]


class BotTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn, seed=False)
        self.addCleanup(self.conn.close)
        self.qid = db.add_question(self.conn, "Кофе в постель", "Доброе утро <без подтекста>")
        self.api = FakeApi()
        self.cfg = Config()
        self.bot = VyborkaBot(self.conn, self.cfg, self.api, random.Random(0))
        self.bot.username = "vybor_bot"

    def press(self, user_id, choice, msg_id=None, inline=None, name="Аня"):
        cq = {"id": f"cb{user_id}{choice}", "from": {"id": user_id, "first_name": name},
              "data": f"v:{self.qid}:{choice}"}
        if inline:
            cq["inline_message_id"] = inline
        else:
            cq["message"] = {"message_id": msg_id, "chat": {"id": -100, "type": "supergroup"}}
        self.bot.handle({"update_id": 1, "callback_query": cq})

    def test_post_has_buttons_and_escapes(self):
        msg = self.bot.post_question(-100)
        sent = self.api.of("sendMessage")[0]
        self.assertIn("&lt;без подтекста&gt;", sent["text"])
        btns = sent["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["callback_data"] for b in btns], [f"v:{self.qid}:1", f"v:{self.qid}:2"])
        self.assertEqual(db.get_question(self.conn, self.qid)["posted"], 1)
        self.assertIsNotNone(self.conn.execute("SELECT 1 FROM posts WHERE key=?",
                                               (f"-100:{msg['message_id']}",)).fetchone())

    def test_vote_in_group_writes_to_chat(self):
        msg = self.bot.post_question(-100)
        self.press(1, 1, msg["message_id"], name="Аня")
        votes = self.api.of("sendMessage")[1]
        self.assertEqual(votes["text"], "<b>Аня</b> выбрал вариант 1: Кофе в постель")
        self.assertEqual(votes["reply_parameters"]["message_id"], msg["message_id"])
        markup = self.api.of("editMessageReplyMarkup")[-1]["reply_markup"]
        self.assertEqual(markup["inline_keyboard"][0][0]["text"], "1️⃣ Вариант 1 · 1")
        # second press: only a toast, nothing in the chat
        self.press(1, 2, msg["message_id"], name="Аня")
        self.assertEqual(len(self.api.of("sendMessage")), 2)
        self.assertEqual(self.api.of("answerCallbackQuery")[-1]["text"], "Ты уже выбрал вариант 1")

    def test_inline_vote_edits_message(self):
        self.press(5, 2, inline="AAA", name="Боря")
        self.press(6, 1, inline="AAA", name="Вика")
        self.assertEqual(self.api.of("sendMessage"), [])
        edit = self.api.of("editMessageText")[-1]
        self.assertEqual(edit["inline_message_id"], "AAA")
        self.assertIn("2️⃣ Боря", edit["text"])
        self.assertIn("1️⃣ Вика", edit["text"])

    def test_bad_callback(self):
        self.bot.handle({"update_id": 1, "callback_query": {"id": "x", "from": {"id": 1}, "data": "v:zz:9"}})
        self.assertEqual(self.api.of("answerCallbackQuery"), [{"callback_query_id": "x"}])
        self.bot.handle({"update_id": 2, "callback_query": {
            "id": "y", "from": {"id": 1}, "data": "v:999:1",
            "message": {"message_id": 1, "chat": {"id": -1}}}})
        self.assertEqual(self.api.of("answerCallbackQuery")[-1]["text"], "Этот вопрос удалили.")

    def test_inline_query(self):
        for i in range(15):
            db.add_question(self.conn, f"a{i}", f"b{i}")
        self.bot.handle({"update_id": 1, "inline_query": {"id": "iq", "query": "", "from": {"id": 1}}})
        res = self.api.of("answerInlineQuery")[0]
        self.assertEqual(res["results"][0]["title"], "🎲 Случайный вопрос")
        self.assertEqual(len(res["results"]), 10)
        self.assertEqual(len({r["id"] for r in res["results"]}), 10)
        self.bot.handle({"update_id": 2, "inline_query": {"id": "iq2", "query": "КОФЕ", "from": {"id": 1}}})
        res = self.api.of("answerInlineQuery")[1]
        self.assertEqual([r["title"] for r in res["results"]], ["Кофе в постель"])

    def test_chat_membership(self):
        self.bot.handle({"update_id": 1, "my_chat_member": {
            "chat": {"id": -5, "title": "Друзья", "type": "group"},
            "new_chat_member": {"status": "member"}}})
        self.assertEqual(db.list_chats(self.conn)[0]["active"], 1)
        self.bot.handle({"update_id": 2, "my_chat_member": {
            "chat": {"id": -5, "title": "Друзья", "type": "group"},
            "new_chat_member": {"status": "kicked"}}})
        self.assertEqual(db.list_chats(self.conn)[0]["active"], 0)

    def test_command(self):
        self.bot.handle({"update_id": 1, "message": {"message_id": 1, "text": "/vopros@vybor_bot",
                                                     "chat": {"id": -5, "type": "group", "title": "G"}}})
        self.assertEqual(len(self.api.of("sendMessage")), 1)
        self.bot.handle({"update_id": 2, "message": {"message_id": 2, "text": "/vopros@other_bot",
                                                     "chat": {"id": -5, "type": "group"}}})
        self.assertEqual(len(self.api.of("sendMessage")), 1)
        self.bot.handle({"update_id": 3, "message": {"message_id": 3, "text": "/start",
                                                     "chat": {"id": 9, "type": "private"}}})
        self.assertIn("@vybor_bot", self.api.of("sendMessage")[-1]["text"])

    def test_autopost_interval(self):
        db.upsert_chat(self.conn, -1, "A", "group")
        self.conn.execute("UPDATE chats SET last_post_at=0")
        now = 1_000_000
        self.assertEqual(self.bot.autopost(now), 1)
        self.assertEqual(self.bot.autopost(now + 5 * 3600), 0)
        self.assertEqual(self.bot.autopost(now + 6 * 3600), 1)

    def test_autopost_kicked_disables(self):
        db.upsert_chat(self.conn, -1, "A", "group")
        self.conn.execute("UPDATE chats SET last_post_at=0")
        self.api.fail["sendMessage"] = TelegramError("Forbidden: bot was kicked from the group chat", 403)
        self.bot.autopost(1_000_000)
        self.assertEqual(db.list_chats(self.conn)[0]["active"], 0)

    def test_autopost_migrate(self):
        db.upsert_chat(self.conn, -1, "A", "group")
        self.conn.execute("UPDATE chats SET last_post_at=0")
        self.api.fail["sendMessage"] = TelegramError("migrated", 400, {"migrate_to_chat_id": -1009})
        self.bot.autopost(1_000_000)
        self.assertEqual(db.list_chats(self.conn)[0]["chat_id"], "-1009")

    def test_vote_template(self):
        self.assertEqual(vote_text("{name} → {n} ({text})", "<Аня>", 2, "a&b"),
                         "<b>&lt;Аня&gt;</b> → 2 (a&amp;b)")
        self.assertIn("выбрал вариант", vote_text("без имени", "x", 1, "y"))


if __name__ == "__main__":
    unittest.main()
