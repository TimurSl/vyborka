import argparse
import logging
import secrets
import sys
import threading

from . import db
from .bot import VyborkaBot
from .config import Config
from .telegram import Bot, TelegramError

log = logging.getLogger("vyborka")


def _api(cfg):
    token = cfg.token()
    return Bot(token, cfg.api_url) if token else None


def serve(cfg):
    conn = db.connect(cfg.db)
    db.init(conn)
    salt = db.get_meta(conn, "session_salt")
    if salt is None:
        salt = secrets.token_hex(16)
        db.set_meta(conn, "session_salt", salt)
    conn.close()

    stop = threading.Event()
    api = _api(cfg)
    if api is None:
        log.warning("no bot token configured: running the panel only")
    else:
        poller = VyborkaBot(db.connect(cfg.db), cfg, api)
        scheduler = VyborkaBot(db.connect(cfg.db), cfg, api)

        def run_bot():
            backoff = 2
            while not stop.is_set():
                try:
                    poller.setup()
                    break
                except Exception as e:
                    log.warning("getMe failed (%s), retrying in %s s", e, backoff)
                    stop.wait(backoff)
                    backoff = min(backoff * 2, 120)
            scheduler.username = poller.username
            threading.Thread(target=scheduler.schedule_forever, args=(stop,), daemon=True,
                             name="scheduler").start()
            poller.poll_forever(stop)

        threading.Thread(target=run_bot, daemon=True, name="bot").start()

    from .panel import started
    httpd = started(cfg, lambda: _api(cfg), salt)
    log.info("panel at http://%s:%s", *httpd.server_address[:2])
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="vyborka", description="\"Would you rather\" Telegram bot")
    ap.add_argument("--db", help="database path (or VYBORKA_DB)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="bot + web panel + autoposting")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    sub.add_parser("init", help="create the database")
    a = sub.add_parser("add", help="add a question")
    a.add_argument("a")
    a.add_argument("b")
    i = sub.add_parser("import", help="add questions from a file (same format as the panel)")
    i.add_argument("file")
    sub.add_parser("list", help="list questions")
    p = sub.add_parser("post", help="post a random question to a chat now")
    p.add_argument("chat_id")
    args = ap.parse_args(argv)

    cfg = Config.from_env()
    if args.db:
        cfg.db = args.db
    if args.cmd == "serve":
        if args.host:
            cfg.host = args.host
        if args.port is not None:
            cfg.port = args.port
        serve(cfg)
        return 0

    conn = db.connect(cfg.db)
    db.init(conn)
    if args.cmd == "init":
        print("Database ready:", cfg.db)
    elif args.cmd == "add":
        print("Added question", db.add_question(conn, args.a, args.b))
    elif args.cmd == "import":
        with open(args.file, encoding="utf-8") as f:
            added, bad = db.import_bulk(conn, f.read())
        print("Added:", added)
        for b in bad:
            print("Could not parse:", b, file=sys.stderr)
    elif args.cmd == "list":
        for q in db.list_questions(conn):
            mark = " " if q["enabled"] else "×"
            print(f"{mark}{q['id']:>4}  {q['a']}  OR  {q['b']}  [{q['votes_a']}:{q['votes_b']}]")
    elif args.cmd == "post":
        api = _api(cfg)
        if api is None:
            print("Bot token required: VYBORKA_TELEGRAM_TOKEN_FILE", file=sys.stderr)
            return 1
        try:
            msg = VyborkaBot(conn, cfg, api).post_question(args.chat_id)
        except TelegramError as e:
            print(e, file=sys.stderr)
            return 1
        print("Sent" if msg else "No enabled questions")
    return 0
