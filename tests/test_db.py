import random
import unittest

from vyborka import db


class DbTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn, seed=False)
        self.addCleanup(self.conn.close)

    def test_seed_once(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.init(conn)
        db.init(conn)
        self.assertEqual(len(db.list_questions(conn)), 1)
        db.delete_question(conn, db.list_questions(conn)[0]["id"])
        db.init(conn)
        self.assertEqual(len(db.list_questions(conn)), 0)

    def test_add_validates(self):
        with self.assertRaises(db.DataError):
            db.add_question(self.conn, "  ", "b")
        with self.assertRaises(db.DataError):
            db.add_question(self.conn, "a" * 1001, "b")
        qid = db.add_question(self.conn, " много \n пробелов ", "b")
        self.assertEqual(db.get_question(self.conn, qid)["a"], "много пробелов")

    def test_parse_bulk(self):
        text = """ЧТОБЫ БРИСТЛБЕК КАЖДОЕ УТРО ПРИНОСИЛ КОФЕ
ИЛИ
ЧТОБЫ ВРКА ПИСАЛА «ДОБРОЕ УТРО»

кошка | собака
чай или кофе
Летать ИЛИ быть невидимым
непонятная строка"""
        pairs, bad = db.parse_bulk(text)
        self.assertEqual(pairs, [
            ("ЧТОБЫ БРИСТЛБЕК КАЖДОЕ УТРО ПРИНОСИЛ КОФЕ", "ЧТОБЫ ВРКА ПИСАЛА «ДОБРОЕ УТРО»"),
            ("кошка", "собака"), ("чай", "кофе"), ("Летать", "быть невидимым")])
        self.assertEqual(bad, ["непонятная строка"])

    def test_multiline_block(self):
        pairs, bad = db.parse_bulk("первая часть\nвторая часть\nили\nтретья")
        self.assertEqual(pairs, [("первая часть вторая часть", "третья")])
        self.assertEqual(bad, [])

    def test_pick_least_posted(self):
        ids = [db.add_question(self.conn, f"a{i}", f"b{i}") for i in range(4)]
        seen = []
        for _ in range(4):
            q = db.pick_question(self.conn, random.Random(1))
            seen.append(q["id"])
            db.mark_posted(self.conn, q["id"])
        self.assertEqual(sorted(seen), ids)  # a deck: each one exactly once
        db.set_enabled(self.conn, ids[0], False)
        for _ in range(10):
            self.assertNotEqual(db.pick_question(self.conn)["id"], ids[0])

    def test_pick_none(self):
        self.assertIsNone(db.pick_question(self.conn))

    def test_votes_once(self):
        qid = db.add_question(self.conn, "a", "b")
        key = db.post_key(-100, 5)
        self.assertEqual(db.record_vote(self.conn, key, qid, 1, "Аня", 2), (True, 2))
        self.assertEqual(db.record_vote(self.conn, key, qid, 1, "Аня", 1), (False, 2))
        db.record_vote(self.conn, key, qid, 2, "Боря", 1)
        self.assertEqual(db.vote_counts(self.conn, key), {1: 1, 2: 1})
        q = db.get_question(self.conn, qid)
        self.assertEqual((q["votes_a"], q["votes_b"]), (1, 1))
        with self.assertRaises(db.DataError):
            db.record_vote(self.conn, key, qid, 3, "x", 3)

    def test_chats_due(self):
        db.upsert_chat(self.conn, -1, "Группа", "group")
        db.upsert_chat(self.conn, -2, "Тихая", "group", autopost_default=False)
        now = 10_000_000
        self.conn.execute("UPDATE chats SET last_post_at=?", (now - 7 * 3600,))
        due = [c["chat_id"] for c in db.chats_due(self.conn, now, 6, ["@channel"])]
        self.assertEqual(sorted(due), ["-1", "@channel"])
        db.touch_chat(self.conn, -1, now)
        due = [c["chat_id"] for c in db.chats_due(self.conn, now + 3600, 6)]
        self.assertEqual(due, ["@channel"])
        db.set_chat_active(self.conn, "@channel", False)
        self.assertEqual(db.chats_due(self.conn, now + 3600, 6, ["@channel"]), [])

    def test_new_chat_waits_interval(self):
        db.upsert_chat(self.conn, -1, "Группа", "group")
        import time
        self.assertEqual(db.chats_due(self.conn, time.time(), 6), [])

    def test_migrate(self):
        db.upsert_chat(self.conn, -1, "Группа", "group")
        db.migrate_chat(self.conn, -1, -1001)
        self.assertEqual([c["chat_id"] for c in db.list_chats(self.conn)], ["-1001"])

    def test_search_cyrillic_case(self):
        db.add_question(self.conn, "Летать", "Плавать")
        self.assertEqual(len(db.search_questions(self.conn, "летать")), 1)
        self.assertEqual(len(db.search_questions(self.conn, "50%")), 0)


if __name__ == "__main__":
    unittest.main()
