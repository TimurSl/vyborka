"""Web panel: questions and chats. Server-rendered HTML, no JavaScript."""

import hashlib
import hmac
import html
import ipaddress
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
    "on": "Включено.",
    "off": "Выключено.",
}

COOKIE_HINT = (
    "Пароль подошёл, но браузер не сохранил куки входа. Так бывает, если панель открыта "
    "в режиме, где куки запрещены, или с принудительным флагом Secure по http "
    "(опция secureCookie = \"always\"). Открой панель по https или оставь secureCookie = \"auto\"."
)

CSS = """
:root{color-scheme:light dark;--bg:#f5f5f3;--card:#fff;--fg:#1c1c1a;--mut:#6d6d68;--line:#e4e3df;--acc:#2f6fdf;--acc2:#e9f0fd;--bad:#c0392b;--ok:#1e8e4f}
@media (prefers-color-scheme:dark){:root{--bg:#161719;--card:#202125;--fg:#ececea;--mut:#9b9b96;--line:#33343a;--acc:#6aa0ff;--acc2:#1f2a3d;--bad:#ff7b6b;--ok:#4fd18b}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
header{position:sticky;top:0;z-index:2;display:flex;gap:14px;align-items:center;padding:10px 20px;border-bottom:1px solid var(--line);background:var(--card);flex-wrap:wrap}
header .logo{font-weight:700;font-size:16px;color:var(--fg)}header .bot{color:var(--mut);font-size:13px}
header nav{display:flex;gap:4px;flex:1}header nav a{color:var(--fg);padding:6px 10px;border-radius:8px}
header nav a.on{background:var(--acc2);color:var(--acc);font-weight:600}header nav a:hover{text-decoration:none;background:var(--acc2)}
main{max-width:980px;margin:0 auto;padding:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-bottom:16px}
h2{font-size:16px;margin:0 0 12px}.mut{color:var(--mut);font-size:13px}
textarea,input[type=text],input[type=password],input[type=search],select{width:100%;font:inherit;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:var(--bg);color:var(--fg)}
textarea:focus,input:focus,select:focus{outline:2px solid var(--acc);outline-offset:-1px}
textarea{min-height:70px;resize:vertical}
button,.btn{display:inline-block;font:inherit;line-height:1.45;padding:7px 14px;border-radius:9px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer;white-space:nowrap}
button:hover,.btn:hover{border-color:var(--mut);text-decoration:none}button.pri{background:var(--acc);border-color:var(--acc);color:#fff}button.bad{color:var(--bad)}
button.sm,.btn.sm{padding:4px 10px;font-size:13px}
.row{display:grid;grid-template-columns:1fr auto 1fr;gap:10px;align-items:center}.or{color:var(--mut);font-weight:700;font-size:13px}
.actions{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap;align-items:center}
.inline{display:flex;gap:8px;align-items:center}.inline select{width:auto;flex:1}
form.inl{display:inline}
.flash{padding:10px 14px;border-radius:10px;background:var(--card);border:1px solid var(--ok);margin-bottom:16px}
.err{border-color:var(--bad)}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.stats b{font-size:24px;display:block;line-height:1.2}
.q{display:grid;grid-template-columns:1fr auto;gap:12px;padding:12px 0;border-top:1px solid var(--line)}
.q:first-of-type{border-top:none}.q.off .opts{opacity:.45}
.opts div{word-break:break-word}.opts .or{display:block;margin:2px 0}
.meta{text-align:right;white-space:nowrap;font-size:13px;color:var(--mut)}.meta .act{margin-top:6px;display:flex;gap:6px;justify-content:flex-end}
progress{width:150px;height:8px;accent-color:var(--acc);margin:6px 0 0}
.chat{display:grid;grid-template-columns:1fr auto;gap:12px;padding:12px 0;border-top:1px solid var(--line);align-items:center}
.chat:first-of-type{border-top:none}.chat.off .name{opacity:.45}
.badge{display:inline-block;font-size:12px;padding:1px 8px;border-radius:20px;border:1px solid var(--line);color:var(--mut);margin-left:6px}
.badge.on{border-color:var(--ok);color:var(--ok)}
details summary{cursor:pointer;font-weight:600}details[open] summary{margin-bottom:10px}
code{font:13px ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--bg);border:1px solid var(--line);padding:0 5px;border-radius:5px;overflow-wrap:anywhere}
.login{max-width:380px;margin:70px auto}.login .logo{font-size:40px;text-align:center}
.search{display:flex;gap:8px;margin-bottom:6px}
@media (max-width:640px){main{padding:12px}.card{padding:14px}.row{grid-template-columns:1fr}.or{text-align:center}
.stats{grid-template-columns:repeat(2,1fr)}.q,.chat{grid-template-columns:1fr}.meta{text-align:left}.meta .act{justify-content:flex-start}}
"""


def esc(v):
    return html.escape(str(v), quote=True)


def ago(ts, now=None):
    """Human-friendly relative time in Russian."""
    if not ts:
        return "—"
    d = int((now or time.time()) - ts)
    future = d < 0
    d = abs(d)
    if d < 60:
        s = "меньше минуты"
    elif d < 3600:
        s = f"{d // 60} мин"
    elif d < 86400:
        h, m = divmod(d // 60, 60)
        s = f"{h} ч {m} мин" if m else f"{h} ч"
    else:
        s = f"{d // 86400} дн"
    return f"через {s}" if future else f"{s} назад"


def is_loopback(ip):
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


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
        return hmac.compare_digest(hashlib.sha256(given.strip().encode()).digest(),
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
        body = f"{exp}.{secrets.token_hex(8)}"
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


def layout(title, body, nav="", csrf="", bot=""):
    menu = ""
    if csrf:
        links = [("/", "Вопросы", "q"), ("/chats", "Чаты", "c")]
        menu = "<nav>" + "".join(
            f'<a href="{h}" class="{"on" if k == nav else ""}">{t}</a>' for h, t, k in links) + "</nav>"
        if bot:
            menu += f'<span class="bot">@{esc(bot)}</span>'
        menu += (f'<form method="post" action="/logout" class="inl">'
                 f'<input type="hidden" name="csrf" value="{csrf}"><button class="sm">Выйти</button></form>')
    return (f"<!doctype html><html lang=ru><head><meta charset=utf-8>"
            f'<meta name=viewport content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)} · Что выберешь?</title><link rel=stylesheet href=/style.css></head>"
            f'<body><header><a class="logo" href="/">🤔 Что выберешь?</a>{menu}</header>'
            f"<main>{body}</main></body></html>")


def make_handler(cfg, auth, api_factory):
    mode = str(cfg.secure_cookie).strip().lower()
    if mode in ("1", "true", "yes", "on"):
        mode = "always"
    elif mode in ("0", "false", "no", "off", ""):
        mode = "never"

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
            self.send_header("Cache-Control", "no-store")
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()

        def is_https(self):
            """Was this request made over https? Trust X-Forwarded-Proto only from a local proxy."""
            if mode == "always":
                return True
            if mode == "never":
                return False
            if is_loopback(self.client_address[0]):
                return self.headers.get("X-Forwarded-Proto", "").strip().lower() == "https"
            return False

        def session(self):
            c = cookies.SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except cookies.CookieError:
                return None
            tok = c[COOKIE].value if COOKIE in c else None
            return tok if auth.valid(tok) else None

        def cookie(self, value, max_age):
            flags = "; Secure" if self.is_https() else ""
            return f"{COOKIE}={value}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Lax{flags}"

        def form(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("Слишком много текста за раз")
            raw = self.rfile.read(n).decode("utf-8", "replace")
            return {k: v[-1] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

        def query(self):
            return {k: v[-1] for k, v in
                    urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}

        def flash(self):
            q = self.query()
            out = ""
            if q.get("m") in MESSAGES:
                out += f'<div class="flash">{esc(MESSAGES[q["m"]])}</div>'
            if "i" in q:
                out += f'<div class="flash">{esc(q["i"][:300])}</div>'
            if "e" in q:
                out += f'<div class="flash err">{esc(q["e"][:300])}</div>'
            return out

        def page(self, conn, title, body, nav, csrf, code=200):
            bot = db.get_meta(conn, "bot_username", "")
            self.send(code, layout(title, body, nav, csrf, bot))

        # ------------------------------------------------ GET
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/style.css":
                return self.send(200, CSS, "text/css; charset=utf-8", {"Cache-Control": "max-age=3600"})
            if path == "/healthz":
                return self.send(200, "ok", "text/plain")
            if path == "/login":
                return self.page_login()
            tok = self.session()
            if not tok:
                if self.query().get("from") == "login":
                    return self.page_login(COOKIE_HINT)
                return self.redirect("/login")
            csrf = auth.csrf(tok)
            conn = db.connect(cfg.db)
            try:
                if path == "/":
                    return self.page_questions(conn, csrf)
                if path == "/chats":
                    return self.page_chats(conn, csrf)
                if path == "/edit":
                    return self.page_edit(conn, csrf)
                self.page(conn, "Нет такой страницы", "<p>Нет такой страницы.</p>", "", csrf, 404)
            finally:
                conn.close()

        do_HEAD = do_GET

        def page_login(self, error=""):
            if not auth.password:
                body = ('<div class="card login"><div class="logo">🔒</div><h2>Пароль панели не задан</h2>'
                        '<p class="mut">Укажи файл с паролем: <code>services.vyborka.panelPasswordFile</code> '
                        "или переменную VYBORKA_PANEL_PASSWORD_FILE.</p></div>")
                return self.send(503, layout("Вход", body))
            if self.session():
                return self.redirect("/")
            err = f'<div class="flash err">{esc(error)}</div>' if error else ""
            body = (f'<div class="card login"><div class="logo">🤔</div><h2>Вход в панель</h2>{err}'
                    '<form method="post" action="/login">'
                    '<input type="password" name="password" placeholder="Пароль" autocomplete="current-password" '
                    'autofocus required>'
                    '<div class="actions"><button class="pri">Войти</button></div></form></div>')
            self.send(401 if error else 200, layout("Вход", body))

        def page_questions(self, conn, csrf):
            s = db.stats(conn)
            hid = f'<input type="hidden" name="csrf" value="{csrf}">'
            search = self.query().get("q", "").strip()
            rows = db.list_questions(conn)
            if search:
                low = search.lower()
                rows = [q for q in rows if low in q["a"].lower() or low in q["b"].lower()]
            items = []
            for q in rows:
                total = q["votes_a"] + q["votes_b"]
                if total:
                    pa = round(100 * q["votes_a"] / total)
                    bar = (f'<progress value="{pa}" max="100" title="1️⃣ {pa}% · 2️⃣ {100 - pa}%"></progress><br>'
                           f'1️⃣ {q["votes_a"]} ({pa}%) · 2️⃣ {q["votes_b"]} ({100 - pa}%)')
                else:
                    bar = "голосов пока нет"
                items.append(
                    f'<div class="q {"" if q["enabled"] else "off"}">'
                    f'<div class="opts"><div>1️⃣ {esc(q["a"])}</div><span class="or">ИЛИ</span>'
                    f'<div>2️⃣ {esc(q["b"])}</div></div>'
                    f'<div class="meta">показан {q["posted"]}×{"" if q["enabled"] else " · выключен"}<br>{bar}'
                    f'<div class="act"><a class="btn sm" href="/edit?id={q["id"]}">Изменить</a>'
                    f'<form method="post" action="/q/toggle" class="inl">{hid}'
                    f'<input type="hidden" name="id" value="{q["id"]}">'
                    f'<button class="sm">{"Выключить" if q["enabled"] else "Включить"}</button></form></div>'
                    f'</div></div>')
            if items:
                listing = "".join(items)
            elif search:
                listing = '<p class="mut">Ничего не нашлось.</p>'
            else:
                listing = '<p class="mut">Пока пусто. Добавь первый вопрос выше.</p>'
            body = f"""{self.flash()}
<div class="card stats">
 <div><b>{s['enabled']}</b><span class="mut">вопросов включено из {s['questions']}</span></div>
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
<div class="card"><details><summary>Добавить пачкой</summary>
<p class="mut">Каждый вопрос в одну строку: <code>вариант 1 | вариант 2</code> или <code>вариант 1 ИЛИ вариант 2</code>.
Либо блоками через пустую строку: вариант 1, строка <code>ИЛИ</code>, вариант 2.</p>
<form method="post" action="/q/import">{hid}
 <textarea name="text" rows="6" required></textarea>
 <div class="actions"><button class="pri">Импортировать</button></div>
</form></details></div>
<div class="card"><h2>Вопросы</h2>
<form method="get" action="/" class="search"><input type="search" name="q" value="{esc(search)}" placeholder="Поиск по вопросам">
<button>Найти</button>{'<a class="btn" href="/">Сбросить</a>' if search else ''}</form>
{listing}</div>"""
            self.page(conn, "Вопросы", body, "q", csrf)

        def page_edit(self, conn, csrf):
            try:
                qid = int(self.query().get("id", "0"))
            except ValueError:
                qid = 0
            row = db.get_question(conn, qid)
            if row is None:
                return self.redirect("/?e=" + urllib.parse.quote("Нет такого вопроса"))
            hid = f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="id" value="{qid}">'
            chats = [c for c in db.list_chats(conn) if c["active"]]
            if chats:
                opts = "".join(f'<option value="{esc(c["chat_id"])}">{esc(c["title"] or c["chat_id"])}</option>'
                               for c in chats)
                send = (f'<form method="post" action="/q/post" class="inline">{hid}'
                        f'<select name="chat_id">{opts}</select><button>Отправить</button></form>')
            else:
                send = '<p class="mut">Бота ещё никуда не добавили.</p>'
            body = f"""{self.flash()}
<div class="card"><h2>Вопрос #{qid}</h2>
<form method="post" action="/q/save">{hid}
 <div class="row"><textarea name="a" required>{esc(row['a'])}</textarea><span class="or">ИЛИ</span>
 <textarea name="b" required>{esc(row['b'])}</textarea></div>
 <div class="actions"><button class="pri">Сохранить</button> <a href="/">Назад</a></div>
</form></div>
<div class="card"><h2>Отправить в чат сейчас</h2>{send}</div>
<div class="card"><h2>Удалить</h2>
<p class="mut">Статистика вопроса пропадёт. Можно просто выключить его, тогда бот перестанет его показывать.</p>
<form method="post" action="/q/delete">{hid}<label><input type="checkbox" name="sure" value="1" required> да, удалить</label>
 <div class="actions"><button class="bad">Удалить вопрос</button></div></form></div>"""
            self.page(conn, "Изменить", body, "q", csrf)

        def page_chats(self, conn, csrf):
            hid = f'<input type="hidden" name="csrf" value="{csrf}">'
            now = time.time()
            items = []
            for c in db.list_chats(conn):
                cid = esc(c["chat_id"])
                if not c["active"]:
                    state = '<span class="badge">бота удалили</span>'
                    nxt = ""
                elif c["autopost"]:
                    state = '<span class="badge on">автопост</span>'
                    due = c["last_post_at"] + cfg.interval_hours * 3600
                    nxt = f" · следующий {ago(due, now) if due > now else 'в ближайшую минуту'}"
                else:
                    state = '<span class="badge">автопост выключен</span>'
                    nxt = ""
                last = ago(c["last_post_at"], now) if c["last_post_at"] else "ещё не было"
                items.append(
                    f'<div class="chat {"" if c["active"] and c["autopost"] else "off"}">'
                    f'<div><div class="name">{esc(c["title"] or c["chat_id"])}{state}</div>'
                    f'<div class="mut">последний пост: {last}{nxt}</div>'
                    f'<div class="mut">{cid} · {esc(c["type"] or "чат")}</div></div>'
                    f'<div class="meta"><div class="act">'
                    f'<form method="post" action="/chat/toggle" class="inl">{hid}'
                    f'<input type="hidden" name="chat_id" value="{cid}">'
                    f'<button class="sm">{"Выключить автопост" if c["autopost"] else "Включить автопост"}</button></form>'
                    f'<form method="post" action="/chat/post" class="inl">{hid}'
                    f'<input type="hidden" name="chat_id" value="{cid}"><button class="sm">Запостить сейчас</button></form>'
                    f'</div></div></div>')
            listing = "".join(items) or ('<p class="mut">Бота ещё никуда не добавили. Добавь его в группу, '
                                         'и чат появится здесь.</p>')
            body = f"""{self.flash()}
<div class="card"><h2>Чаты</h2>
<p class="mut">Бот постит случайный вопрос раз в {cfg.interval_hours:g} ч в каждый чат с включённым автопостом.
Новые чаты {"сразу получают автопост" if cfg.post_to_all_chats else "добавляются с выключенным автопостом"}.</p>
{listing}</div>"""
            self.page(conn, "Чаты", body, "c", csrf)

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
                return self.send(403, layout("Ошибка", '<div class="card login"><h2>Сессия устарела</h2>'
                                                       '<p><a href="/login">Войти снова</a></p></div>'))
            if path == "/logout":
                return self.redirect("/login", self.cookie("", 0))
            conn = db.connect(cfg.db)
            try:
                return self.post_action(conn, path, f)
            except db.DataError as e:
                back = "/edit?id=" + f.get("id", "") if path in ("/q/save", "/q/post") else "/"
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
            # "from=login" lets the next page tell a missing cookie apart from a plain visit
            return self.redirect("/?from=login", self.cookie(auth.new_session(), SESSION_DAYS * 86400))

        def post_question(self, conn, cid, question, back):
            if not conn.execute("SELECT 1 FROM chats WHERE chat_id=?", (cid,)).fetchone():
                return self.redirect(back + "e=" + urllib.parse.quote("Нет такого чата"))
            api = api_factory()
            if api is None:
                return self.redirect(back + "m=notoken")
            try:
                msg = VyborkaBot(conn, cfg, api).post_question(cid, question)
            except TelegramError as e:
                return self.redirect(back + "e=" + urllib.parse.quote(f"Telegram ответил: {e}"))
            return self.redirect(back + ("m=posted" if msg else "m=noquestions"))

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
                    return self.redirect("/?m=" + ("off" if row["enabled"] else "on"))
                return self.redirect("/")
            if path == "/q/delete":
                if f.get("sure") == "1":
                    db.delete_question(conn, qid())
                    return self.redirect("/?m=deleted")
                return self.redirect(f"/edit?id={qid()}")
            if path == "/q/post":
                q = db.get_question(conn, qid())
                if q is None:
                    raise db.DataError("Нет такого вопроса")
                return self.post_question(conn, f.get("chat_id", ""), q, f"/edit?id={q['id']}&")
            if path == "/chat/toggle":
                cid = f.get("chat_id", "")
                row = conn.execute("SELECT autopost FROM chats WHERE chat_id=?", (cid,)).fetchone()
                if row:
                    db.set_autopost(conn, cid, not row["autopost"])
                    return self.redirect("/chats?m=" + ("off" if row["autopost"] else "on"))
                return self.redirect("/chats")
            if path == "/chat/post":
                return self.post_question(conn, f.get("chat_id", ""), None, "/chats?")
            self.send(404, layout("Нет такой страницы", "<p>Нет такой страницы.</p>"))

    return Handler


def started(cfg, api_factory, salt):
    auth = Auth(cfg.password(), salt)
    if not auth.password:
        log.warning("no panel password configured: the panel is locked")
    return ThreadingHTTPServer((cfg.host, cfg.port), make_handler(cfg, auth, api_factory))
