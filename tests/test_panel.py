"""End-to-end panel test: a real HTTP server on a random port."""

import http.cookiejar
import os
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

from vyborka import db, panel
from vyborka.config import Config


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cfg = Config(db=os.path.join(cls.tmp.name, "p.sqlite3"), port=0, panel_password="секрет")
        conn = db.connect(cls.cfg.db)
        db.init(conn)
        conn.close()
        cls.httpd = panel.started(cls.cfg, lambda: None, "salt")
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, path, data=None, opener=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        try:
            with (opener or self.op).open(self.base + path, body) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def login(self):
        code, page = self.req("/login", {"password": "секрет"})
        self.assertEqual(code, 200)
        return re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)

    def test_requires_login(self):
        op = urllib.request.build_opener(NoRedirect)
        code, _ = self.req("/", opener=op)
        self.assertEqual(code, 303)
        code, _ = self.req("/q/add", {"a": "x", "b": "y"}, opener=op)
        self.assertEqual(code, 403)

    def test_wrong_password(self):
        code, page = self.req("/login", {"password": "нет"})
        self.assertEqual(code, 401)
        self.assertIn("Неверный пароль", page)

    def test_add_edit_toggle_delete(self):
        csrf = self.login()
        code, page = self.req("/q/add", {"csrf": csrf, "a": "Летать <b>", "b": "Плавать"})
        self.assertIn("Вопрос добавлен", page)
        self.assertIn("Летать &lt;b&gt;", page)
        self.assertIn("БРИСТЛБЕК", page)  # the example seeded on first run
        qid = re.search(r'/edit\?id=(\d+)"', page).group(1)
        code, page = self.req(f"/edit?id={qid}")
        self.assertIn("Плавать", page)
        code, page = self.req("/q/save", {"csrf": csrf, "id": qid, "a": "Летать", "b": "Нырять"})
        self.assertIn("Нырять", page)
        code, page = self.req("/q/toggle", {"csrf": csrf, "id": qid})
        self.assertIn("Выключено", page)
        code, page = self.req("/q/delete", {"csrf": csrf, "id": qid, "sure": "1"})
        self.assertIn("Вопрос удалён", page)
        self.assertNotIn("Нырять", page)

    def test_csrf_required(self):
        self.login()
        code, _ = self.req("/q/add", {"csrf": "bad", "a": "x", "b": "y"})
        self.assertEqual(code, 403)

    def test_import(self):
        csrf = self.login()
        code, page = self.req("/q/import", {"csrf": csrf, "text": "чай | кофе\nсок ИЛИ морс\nерунда"})
        self.assertIn("Добавлено вопросов: 2", page)
        self.assertIn("ерунда", page)

    def test_empty_option_error(self):
        csrf = self.login()
        code, page = self.req("/q/add", {"csrf": csrf, "a": " ", "b": "y"})
        self.assertIn("Оба варианта", page)

    def test_chats_and_post_without_token(self):
        conn = db.connect(self.cfg.db)
        db.upsert_chat(conn, -42, "Друзья", "group")
        conn.close()
        csrf = self.login()
        code, page = self.req("/chats")
        self.assertIn("Друзья", page)
        code, page = self.req("/chat/post", {"csrf": csrf, "chat_id": "-42"})
        self.assertIn("Токен бота не задан", page)
        code, page = self.req("/chat/toggle", {"csrf": csrf, "chat_id": "-42"})
        self.assertIn("Включить автопост", page)

    def test_logout(self):
        csrf = self.login()
        self.req("/logout", {"csrf": csrf})
        code, page = self.req("/")
        self.assertIn("Вход в панель", page)

    def test_headers(self):
        with urllib.request.urlopen(self.base + "/login") as r:
            self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])


    def raw_login(self, headers=None):
        req = urllib.request.Request(self.base + "/login", data=b"password=%D1%81%D0%B5%D0%BA%D1%80%D0%B5%D1%82",
                                     headers=headers or {})
        op = urllib.request.build_opener(NoRedirect)
        try:
            op.open(req)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 303)
            return e.headers["Set-Cookie"], e.headers["Location"]
        self.fail("no redirect")

    def test_cookie_secure_only_over_https(self):
        cookie, loc = self.raw_login()
        self.assertNotIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(loc, "/?from=login")
        cookie, _ = self.raw_login({"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", cookie)

    def test_cookie_missing_hint(self):
        code, page = self.req("/?from=login")
        self.assertIn("не сохранил куки", page)
        code, page = self.req("/login", {"password": "  секрет\n"})  # spaces around are ignored
        self.assertIn("Новый вопрос", page)

    def test_search_and_send_question(self):
        csrf = self.login()
        self.req("/q/add", {"csrf": csrf, "a": "Уникальный кот", "b": "Пёс"})
        code, page = self.req("/?q=" + urllib.parse.quote("уникальный"))
        self.assertIn("Уникальный кот", page)
        self.assertNotIn("БРИСТЛБЕК", page)
        conn = db.connect(self.cfg.db)
        db.upsert_chat(conn, -77, "Чатик", "group")
        conn.close()
        qid = re.search(r'/edit\?id=(\d+)"', page).group(1)
        code, page = self.req(f"/edit?id={qid}")
        self.assertIn("Чатик", page)
        code, page = self.req("/q/post", {"csrf": csrf, "id": qid, "chat_id": "-77"})
        self.assertIn("Токен бота не задан", page)

    def test_no_inline_styles(self):
        csrf = self.login()
        conn = db.connect(self.cfg.db)
        qid = db.add_question(conn, "x", "y")
        db.record_vote(conn, "k:1", qid, 1, "a", 1)
        conn.close()
        for path in ("/", "/chats", f"/edit?id={qid}", "/login"):
            code, page = self.req(path)
            self.assertNotIn("style=", page, path)
            self.assertNotIn("<script", page, path)


class AlwaysSecureTest(unittest.TestCase):
    def test_always(self):
        tmp = tempfile.TemporaryDirectory()
        cfg = Config(db=os.path.join(tmp.name, "s.sqlite3"), port=0, panel_password="p", secure_cookie="always")
        c = db.connect(cfg.db)
        db.init(c)
        c.close()
        httpd = panel.started(cfg, lambda: None, "s")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            op = urllib.request.build_opener(NoRedirect)
            with self.assertRaises(urllib.error.HTTPError) as e:
                op.open(f"http://127.0.0.1:{httpd.server_address[1]}/login", b"password=p")
            self.assertIn("Secure", e.exception.headers["Set-Cookie"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            tmp.cleanup()


class NoPasswordTest(unittest.TestCase):
    def test_closed_without_password(self):
        tmp = tempfile.TemporaryDirectory()
        cfg = Config(db=os.path.join(tmp.name, "x.sqlite3"), port=0)
        c = db.connect(cfg.db)
        db.init(c)
        c.close()
        httpd = panel.started(cfg, lambda: None, "s")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            for path, data in (("/login", None), ("/login", b"password=")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(base + path, data)
                self.assertEqual(e.exception.code, 503)
        finally:
            httpd.shutdown()
            httpd.server_close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
