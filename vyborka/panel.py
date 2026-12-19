"""Web panel: questions and chats. Server-rendered HTML, no JavaScript."""

import hashlib
import hmac
import html
import logging
import secrets
import threading
import time
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import db
from .bot import VyborkaBot
from .telegram import TelegramError

log = logging.getLogger("vyborka.panel")

COOKIE = "vyborka_session"
SESSION_DAYS = 30
MAX_BODY = 256 * 1024
LOGIN_FAILS_LIMIT = 20
LOGIN_WINDOW = 15 * 60

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self' data:; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}

MESSAGES = {
    "added": "Вопрос добавлен.",
    "saved": "Сохранено.",
    "deleted": "Вопрос удалён.",
    "posted": "Вопрос отправлен в чат.",
    "noquestions": "Нет включённых вопросов.",
    "notoken": "Токен бота не задан, отправить не получится.",
    "toggled": "Готово.",
}

CSS = """
:root{color-scheme:light dark;--bg:#f6f6f4;--card:#fff;--fg:#1d1d1b;--mut:#6b6b66;--line:#e3e2de;--acc:#2f6fdf;--bad:#c0392b}
@media (prefers-color-scheme:dark){:root{--bg:#17181a;--card:#212226;--fg:#ececea;--mut:#9a9a95;--line:#34353a;--acc:#6aa0ff;--bad:#ff7b6b}}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
header{display:flex;gap:16px;align-items:center;padding:12px 20px;border-bottom:1px solid var(--line);background:var(--card);flex-wrap:wrap}
header b{font-size:17px}header nav{display:flex;gap:14px;flex:1}header a{color:var(--fg);text-decoration:none}header a.on{color:var(--acc);font-weight:600}
main{max-width:1000px;margin:0 auto;padding:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:18px}
h2{font-size:16px;margin:0 0 12px}.mut{color:var(--mut);font-size:13px}
textarea,input[type=text],input[type=password]{width:100%;font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg)}
textarea{min-height:64px;resize:vertical}
button{font:inherit;padding:7px 14px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
button.pri{background:var(--acc);border-color:var(--acc);color:#fff}button.bad{color:var(--bad)}
.row{display:grid;grid-template-columns:1fr auto 1fr;gap:10px;align-items:center}.or{color:var(--mut);font-weight:600}
.actions{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
table{width:100%;border-collapse:collapse}td,th{padding:9px 6px;border-top:1px solid var(--line);vertical-align:top;text-align:left}
th{font-size:12px;color:var(--mut);font-weight:500;border-top:none}
td.n{white-space:nowrap;color:var(--mut);font-size:13px}.s{display:block}form.inl{display:inline}
.off td:not(:last-child){opacity:.45}
code{font:13px ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--bg);border:1px solid var(--line);padding:0 5px;border-radius:5px;overflow-wrap:anywhere}
a{color:var(--acc)}.flash{padding:10px 14px;border-radius:8px;background:var(--card);border:1px solid var(--acc);margin-bottom:16px}
.err{border-color:var(--bad)}.stats{display:flex;gap:28px;flex-wrap:wrap}.stats div b{font-size:22px;display:block}
.login{max-width:360px;margin:80px auto}.q{white-space:pre-wrap;word-break:break-word}
@media (max-width:640px){main{padding:12px}.card{padding:14px}.row{grid-template-columns:1fr}.or{text-align:center}.stats{gap:16px}
table,tbody,tr,td{display:block;width:100%}tr:first-child{display:none}tr{border-top:1px solid var(--line);padding:8px 0}td{border:none;padding:4px 0}td.n{white-space:normal}td.n br{display:none}.s{display:inline;margin-right:12px}td.n a,td.n form{margin-right:10px}}
"""


def esc(v):
    return html.escape(str(v), quote=True)


class Auth:
    """HMAC sessions: the key depends on the password, so changing it logs everyone out."""

    def __init__(self, password, salt):
        self.password = password
        self.key = hashlib.sha256(f"vyborka:{salt}:{password}".encode()).digest() if password else None
        self.fails = []
        self.lock = threading.Lock()

    def check_password(self, given):
        if not self.password:
            return False
        return hmac.compare_digest(hashlib.sha256(given.encode()).digest(),
                                   hashlib.sha256(self.password.encode()).digest())

    def too_many_fails(self, now=None):
        now = now or time.time()
        with self.lock:
            self.fails = [t for t in self.fails if now - t < LOGIN_WINDOW]
            return len(self.fails) >= LOGIN_FAILS_LIMIT

    def add_fail(self):
        with self.lock:
            self.fails.append(time.time())

    def _sign(self, msg):
        return hmac.new(self.key, msg.encode(), hashlib.sha256).hexdigest()

    def new_session(self, now=None):
        exp = int((now or time.time()) + SESSION_DAYS * 86400)
        nonce = secrets.token_hex(8)
        body = f"{exp}.{nonce}"
        return f"{body}.{self._sign(body)}"

    def valid(self, token, now=None):
        if not self.key or not token or token.count(".") != 2:
            return False
        exp, nonce, sig = token.split(".")
        if not hmac.compare_digest(sig, self._sign(f"{exp}.{nonce}")):
            return False
        try:
            return int(exp) > (now or time.time())
        except ValueError:
            return False

    def csrf(self, token):
        return self._sign("csrf:" + token)[:32]


def layout(title, body, nav="", csrf=""):
    links = [("/", "Вопросы", "q"), ("/chats", "Чаты", "c")]
    menu = ""
    if csrf:
        menu = "<nav>" + "".join(
            f'<a href="{h}" class="{"on" if k == nav else ""}">{t}</a>' for h, t, k in links) + "</nav>"
        menu += (f'<form method="post" action="/logout" class="inl">'
                 f'<input type="hidden" name="csrf" value="{csrf}"><button>Выйти</button></form>')
    return (f"<!doctype html><html lang=ru><head><meta charset=utf-8>"
            f'<meta name=viewport content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)} · Что выберешь?</title><link rel=stylesheet href=/style.css></head>"
            f"<body><header><b>🤔 Что выберешь?</b>{menu}</header><main>{body}</main></body></html>")


def make_handler(cfg, auth, api_factory):
    class Handler(BaseHTTPRequestHandler):
        server_version = "vyborka"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        # ------------------------------------------------ helpers
        def send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def redirect(self, to, cookie=None):
            self.send_response(303)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()

        def session(self):
            c = cookies.SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except cookies.CookieError:
                return None
            tok = c[COOKIE].value if COOKIE in c else None
            return tok if auth.valid(tok) else None

        def cookie(self, value, max_age):
            flags = "; Secure" if cfg.secure_cookie else ""
            return f"{COOKIE}={value}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Strict{flags}"

        def form(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("Слишком много текста за раз")
            raw = self.rfile.read(n).decode("utf-8", "replace")
            return {k: v[-1] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

        def flash(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            out = ""
            if "m" in q and q["m"][0] in MESSAGES:
                out += f'<div class="flash">{esc(MESSAGES[q["m"][0]])}</div>'
            if "i" in q:
                out += f'<div class="flash">{esc(q["i"][0][:300])}</div>'
            if "e" in q:
                out += f'<div class="flash err">{esc(q["e"][0][:300])}</div>'
            return out

        def conn(self):
            c = db.connect(cfg.db)
            return c

        # ------------------------------------------------ GET
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/style.css":
                return self.send(200, CSS, "text/css; charset=utf-8")
            if path == "/healthz":
                return self.send(200, "ok", "text/plain")
            if path == "/login":
                return self.page_login()
            tok = self.session()
            if not tok:
                return self.redirect("/login")
            csrf = auth.csrf(tok)
            conn = self.conn()
            try:
                if path == "/":
                    return self.page_questions(conn, csrf)
                if path == "/chats":
                    return self.page_chats(conn, csrf)
                if path == "/edit":
                    return self.page_edit(conn, csrf)
            finally:
                conn.close()
            self.send(404, layout("Нет такой страницы", "<p>Нет такой страницы.</p>", csrf=csrf))

        do_HEAD = do_GET

        def page_login(self, error=""):
            if not auth.password:
                body = ('<div class="card login"><h2>Пароль панели не задан</h2>'
                        '<p class="mut">Укажи файл с паролем: <code>services.vyborka.panelPasswordFile</code> '
                        "или переменную VYBORKA_PANEL_PASSWORD_FILE.</p></div>")
                return self.send(503, layout("Вход", body))
            err = f'<div class="flash err">{esc(error)}</div>' if error else ""
            body = (f'<div class="card login"><h2>Вход в панель</h2>{err}'
                    '<form method="post" action="/login">'
                    '<input type="password" name="password" placeholder="Пароль" autofocus required>'
                    '<div class="actions"><button class="pri">Войти</button></div></form></div>')
            self.send(401 if error else 200, layout("Вход", body))

        def page_questions(self, conn, csrf):
            s = db.stats(conn)
            hid = f'<input type="hidden" name="csrf" value="{csrf}">'
            rows = []
            for q in db.list_questions(conn):
                total = q["votes_a"] + q["votes_b"]
                pa = f" ({round(100 * q['votes_a'] / total)}%)" if total else ""
                pb = f" ({round(100 * q['votes_b'] / total)}%)" if total else ""
                rows.append(
                    f'<tr class="{"" if q["enabled"] else "off"}">'
                    f'<td class="q">1️⃣ {esc(q["a"])}<br><span class="mut">или</span><br>2️⃣ {esc(q["b"])}</td>'
                    f'<td class="n"><span class="s">показан {q["posted"]}×</span><span class="s">1️⃣ {q["votes_a"]}{pa}</span>'
                    f'<span class="s">2️⃣ {q["votes_b"]}{pb}</span></td>'
                    f'<td class="n"><a href="/edit?id={q["id"]}">Изменить</a><br>'
                    f'<form method="post" action="/q/toggle" class="inl">{hid}'
                    f'<input type="hidden" name="id" value="{q["id"]}">'
                    f'<button>{"Выключить" if q["enabled"] else "Включить"}</button></form></td></tr>')
            table = ("<table><tr><th>Вопрос</th><th>Статистика</th><th></th></tr>" + "".join(rows) + "</table>"
                     if rows else '<p class="mut">Пока пусто. Добавь первый вопрос выше.</p>')
            body = f"""{self.flash()}
<div class="card stats">
 <div><b>{s['enabled']}</b><span class="mut">включённых вопросов из {s['questions']}</span></div>
 <div><b>{s['chats']}</b><span class="mut">чатов с ботом</span></div>
 <div><b>{s['posts']}</b><span class="mut">постов</span></div>
 <div><b>{s['votes']}</b><span class="mut">голосов</span></div>
</div>
<div class="card"><h2>Новый вопрос</h2>
<form method="post" action="/q/add">{hid}
 <div class="row"><textarea name="a" placeholder="Чтобы…" required></textarea><span class="or">ИЛИ</span>
 <textarea name="b" placeholder="Чтобы…" required></textarea></div>
 <div class="actions"><button class="pri">Добавить</button></div>
</form></div>
<div class="card"><h2>Добавить пачкой</h2>
<p class="mut">Каждый вопрос в одну строку: <code>вариант 1 | вариант 2</code> или <code>вариант 1 ИЛИ вариант 2</code>.
Либо блоками через пустую строку: вариант 1, строка <code>ИЛИ</code>, вариант 2.</p>
<form method="post" action="/q/import">{hid}
 <textarea name="text" rows="6" required></textarea>
 <div class="actions"><button class="pri">Импортировать</button></div>
</form></div>
<div class="card"><h2>Вопросы</h2>{table}</div>"""
            self.send(200, layout("Вопросы", body, "q", csrf))

        def page_edit(self, conn, csrf):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                qid = int(q.get("id", ["0"])[0])
            except ValueError:
                qid = 0
            row = db.get_question(conn, qid)
            if row is None:
                return self.redirect("/?e=" + urllib.parse.quote("Нет такого вопроса"))
            hid = f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="id" value="{qid}">'
            body = f"""{self.flash()}
<div class="card"><h2>Вопрос #{qid}</h2>
<form method="post" action="/q/save">{hid}
 <div class="row"><textarea name="a" required>{esc(row['a'])}</textarea><span class="or">ИЛИ</span>
 <textarea name="b" required>{esc(row['b'])}</textarea></div>
 <div class="actions"><button class="pri">Сохранить</button> <a href="/">Отмена</a></div>
</form></div>
<div class="card"><h2>Удалить</h2>
<p class="mut">Статистика вопроса пропадёт. Можно просто выключить его, тогда бот перестанет его показывать.</p>
<form method="post" action="/q/delete">{hid}<label><input type="checkbox" name="sure" value="1" required> да, удалить</label>
 <div class="actions"><button class="bad">Удалить вопрос</button></div></form></div>"""
            self.send(200, layout("Изменить", body, "q", csrf))

        def page_chats(self, conn, csrf):
            hid = f'<input type="hidden" name="csrf" value="{csrf}">'
            rows = []
            for c in db.list_chats(conn):
                last = time.strftime("%d.%m %H:%M", time.localtime(c["last_post_at"])) if c["last_post_at"] else "—"
                state = "бот в чате" if c["active"] else "бота удалили"
                cid = esc(c["chat_id"])
                rows.append(
                    f'<tr class="{"" if c["active"] and c["autopost"] else "off"}">'
                    f'<td>{esc(c["title"] or c["chat_id"])}<br><span class="mut">{cid} · {esc(c["type"])}</span></td>'
                    f'<td class="n">{state}<br>последний пост: {last}</td>'
                    f'<td class="n"><form method="post" action="/chat/toggle" class="inl">{hid}'
                    f'<input type="hidden" name="chat_id" value="{cid}">'
                    f'<button>{"Выключить автопост" if c["autopost"] else "Включить автопост"}</button></form><br>'
                    f'<form method="post" action="/chat/post" class="inl">{hid}'
                    f'<input type="hidden" name="chat_id" value="{cid}"><button>Запостить сейчас</button></form></td></tr>')
            table = ("<table><tr><th>Чат</th><th>Состояние</th><th></th></tr>" + "".join(rows) + "</table>"
                     if rows else '<p class="mut">Бота ещё никуда не добавили. Добавь его в группу, и чат появится здесь.</p>')
            interval = f"{cfg.interval_hours:g}"
            body = f"""{self.flash()}
<div class="card"><h2>Чаты</h2>
<p class="mut">Бот постит случайный вопрос раз в {interval} ч в каждый чат с включённым автопостом.
Новые чаты {"сразу получают автопост" if cfg.post_to_all_chats else "добавляются с выключенным автопостом"}.</p>
{table}</div>"""
            self.send(200, layout("Чаты", body, "c", csrf))

        # ------------------------------------------------ POST
        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            try:
                f = self.form()
            except ValueError as e:
                return self.send(413, layout("Ошибка", f"<p>{esc(e)}</p>"))
            if path == "/login":
                return self.post_login(f)
            tok = self.session()
            if not tok or not hmac.compare_digest(f.get("csrf", ""), auth.csrf(tok)):
                return self.send(403, layout("Ошибка", '<p>Сессия устарела. <a href="/login">Войти снова</a></p>'))
            if path == "/logout":
                return self.redirect("/login", self.cookie("", 0))
            conn = self.conn()
            try:
                return self.post_action(conn, path, f)
            except db.DataError as e:
                back = "/edit?id=" + f.get("id", "") if path == "/q/save" else "/"
                sep = "&" if "?" in back else "?"
                return self.redirect(f"{back}{sep}e=" + urllib.parse.quote(str(e)))
            finally:
                conn.close()

        def post_login(self, f):
            if not auth.password:
                return self.page_login()
            if auth.too_many_fails():
                return self.send(429, layout("Вход", '<div class="card login"><h2>Слишком много попыток</h2>'
                                                     '<p class="mut">Попробуй через 15 минут.</p></div>'))
            if not auth.check_password(f.get("password", "")):
                auth.add_fail()
                time.sleep(0.5)
                return self.page_login("Неверный пароль")
            return self.redirect("/", self.cookie(auth.new_session(), SESSION_DAYS * 86400))

        def post_action(self, conn, path, f):
            def qid():
                try:
                    return int(f.get("id", ""))
                except ValueError:
                    raise db.DataError("Нет такого вопроса") from None

            if path == "/q/add":
                db.add_question(conn, f.get("a", ""), f.get("b", ""))
                return self.redirect("/?m=added")
            if path == "/q/import":
                added, bad = db.import_bulk(conn, f.get("text", ""))
                msg = f"Добавлено вопросов: {added}."
                if bad:
                    msg += " Не понял строки: " + "; ".join(b[:60] for b in bad[:5])
                    if len(bad) > 5:
                        msg += f" и ещё {len(bad) - 5}"
                return self.redirect(("/?e=" if bad or not added else "/?i=") + urllib.parse.quote(msg))
            if path == "/q/save":
                db.update_question(conn, qid(), f.get("a", ""), f.get("b", ""))
                return self.redirect("/?m=saved")
            if path == "/q/toggle":
                row = db.get_question(conn, qid())
                if row:
                    db.set_enabled(conn, row["id"], not row["enabled"])
                return self.redirect("/?m=toggled")
            if path == "/q/delete":
                if f.get("sure") == "1":
                    db.delete_question(conn, qid())
                    return self.redirect("/?m=deleted")
                return self.redirect(f"/edit?id={qid()}")
            if path == "/chat/toggle":
                cid = f.get("chat_id", "")
                row = conn.execute("SELECT autopost FROM chats WHERE chat_id=?", (cid,)).fetchone()
                if row:
                    db.set_autopost(conn, cid, not row["autopost"])
                return self.redirect("/chats?m=toggled")
            if path == "/chat/post":
                cid = f.get("chat_id", "")
                if not conn.execute("SELECT 1 FROM chats WHERE chat_id=?", (cid,)).fetchone():
                    return self.redirect("/chats?e=" + urllib.parse.quote("Нет такого чата"))
                api = api_factory()
                if api is None:
                    return self.redirect("/chats?m=notoken")
                try:
                    msg = VyborkaBot(conn, cfg, api).post_question(cid)
                except TelegramError as e:
                    return self.redirect("/chats?e=" + urllib.parse.quote(f"Telegram ответил: {e}"))
                if msg is None:
                    return self.redirect("/chats?m=noquestions")
                return self.redirect("/chats?m=posted")
            self.send(404, layout("Нет такой страницы", "<p>Нет такой страницы.</p>"))

    return Handler


def started(cfg, api_factory, salt):
    auth = Auth(cfg.password(), salt)
    if not auth.password:
        log.warning("no panel password configured: the panel is locked")
    return ThreadingHTTPServer((cfg.host, cfg.port), make_handler(cfg, auth, api_factory))
