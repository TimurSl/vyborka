"""SQLite storage: questions, chats, posts and votes. Standard library only."""

import random
import re
import sqlite3
import time
from contextlib import contextmanager

MAX_OPTION = 1000

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    posted INTEGER NOT NULL DEFAULT 0,
    votes_a INTEGER NOT NULL DEFAULT 0,
    votes_b INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    chat_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    autopost INTEGER NOT NULL DEFAULT 1,
    last_post_at INTEGER NOT NULL DEFAULT 0,
    added_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
    key TEXT PRIMARY KEY,
    question_id INTEGER NOT NULL,
    chat_id TEXT,
    message_id INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS votes (
    post_key TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    choice INTEGER NOT NULL,
    name TEXT NOT NULL,
    at INTEGER NOT NULL,
    PRIMARY KEY (post_key, user_id)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

EXAMPLE = (
    "ЧТОБЫ БРИСТЛБЕК КАЖДОЕ УТРО ПРИНОСИЛ ТЕБЕ КОФЕ В ПОСТЕЛЬ С ЗАПИСКОЙ «ЛЮБЛЮ ТЕБЯ БОЛЬШЕ, ЧЕМ ВЧЕРА»",
    "ЧТОБЫ ВРКА ИНОГДА ПИСАЛА ТЕБЕ «ДОБРОЕ УТРО», БЕЗ ВСЯКОГО ПОДТЕКСТА",
)


class DataError(Exception):
    pass


def connect(path):
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def tx(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init(conn, seed=True):
    conn.executescript(SCHEMA)
    if seed and get_meta(conn, "seeded") is None:
        with tx(conn):
            if conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0:
                _insert_question(conn, *EXAMPLE)
            set_meta(conn, "seeded", "1")


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


# ---------------------------------------------------------------- questions

def _clean(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        raise DataError("Оба варианта должны быть заполнены")
    if len(text) > MAX_OPTION:
        raise DataError(f"Вариант длиннее {MAX_OPTION} символов")
    return text


def _insert_question(conn, a, b):
    cur = conn.execute("INSERT INTO questions(a, b, created_at) VALUES(?, ?, ?)",
                       (_clean(a), _clean(b), int(time.time())))
    return cur.lastrowid


def add_question(conn, a, b):
    a, b = _clean(a), _clean(b)
    with tx(conn):
        return _insert_question(conn, a, b)


def update_question(conn, qid, a, b):
    a, b = _clean(a), _clean(b)
    with tx(conn):
        cur = conn.execute("UPDATE questions SET a=?, b=? WHERE id=?", (a, b, qid))
        if cur.rowcount == 0:
            raise DataError("Нет такого вопроса")


def set_enabled(conn, qid, enabled):
    conn.execute("UPDATE questions SET enabled=? WHERE id=?", (1 if enabled else 0, qid))


def delete_question(conn, qid):
    conn.execute("DELETE FROM questions WHERE id=?", (qid,))


def get_question(conn, qid):
    return conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()


def list_questions(conn):
    return conn.execute("SELECT * FROM questions ORDER BY id DESC").fetchall()


def search_questions(conn, text, limit=10):
    like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = conn.execute(
        "SELECT * FROM questions WHERE enabled=1 AND (a LIKE ? ESCAPE '\\' OR b LIKE ? ESCAPE '\\')",
        (like, like)).fetchall()
    # SQLite LIKE is case-sensitive for Cyrillic, so fall back to filtering in Python
    if not rows:
        low = text.lower()
        rows = [r for r in conn.execute("SELECT * FROM questions WHERE enabled=1").fetchall()
                if low in r["a"].lower() or low in r["b"].lower()]
    return rows[:limit]


def pick_question(conn, rng=random, exclude=()):
    """Random question among the least shown ones: a deck without repeats."""
    rows = conn.execute("SELECT id, posted FROM questions WHERE enabled=1").fetchall()
    rows = [r for r in rows if r["id"] not in exclude] or rows
    if not rows:
        return None
    least = min(r["posted"] for r in rows)
    qid = rng.choice([r["id"] for r in rows if r["posted"] == least])
    return get_question(conn, qid)


def random_questions(conn, n, rng=random):
    rows = conn.execute("SELECT * FROM questions WHERE enabled=1").fetchall()
    rng.shuffle(rows)
    return rows[:n]


def mark_posted(conn, qid):
    conn.execute("UPDATE questions SET posted=posted+1 WHERE id=?", (qid,))


SEP_LINE = re.compile(r"^\s*(или|or|ИЛИ|OR|Или)\s*$")
SEP_INLINE = re.compile(r"\s+\|\s+|\s+(?:ИЛИ|или|Или)\s+")


def parse_bulk(text):
    """Parse pasted text into option pairs.

    Accepted forms:
      option 1 | option 2              (one line)
      option 1 ИЛИ option 2            (one line; "или" in any case)
      option 1                         (a block; blocks are separated by blank lines)
      ИЛИ
      option 2
    """
    pairs, bad = [], []
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        # an "A / OR / B" block (options may span several lines)
        j = i
        block = []
        while j < len(lines) and lines[j].strip():
            block.append(lines[j].strip())
            j += 1
        seps = [k for k, l in enumerate(block) if SEP_LINE.match(l)]
        if len(seps) == 1 and 0 < seps[0] < len(block) - 1:
            k = seps[0]
            pairs.append((" ".join(block[:k]), " ".join(block[k + 1:])))
            i = j
            continue
        # otherwise every line of the block stands on its own
        for l in block:
            parts = SEP_INLINE.split(l, maxsplit=1)
            if len(parts) == 2 and parts[0].strip() and parts[1].strip():
                pairs.append((parts[0].strip(), parts[1].strip()))
            else:
                bad.append(l)
        i = j
    return pairs, bad


def import_bulk(conn, text):
    pairs, bad = parse_bulk(text)
    added = 0
    with tx(conn):
        for a, b in pairs:
            try:
                _insert_question(conn, a, b)
                added += 1
            except DataError:
                bad.append(f"{a} | {b}"[:80])
    return added, bad


# ---------------------------------------------------------------- chats

def upsert_chat(conn, chat_id, title="", type_="", active=True, autopost_default=True):
    now = int(time.time())
    conn.execute(
        "INSERT INTO chats(chat_id, title, type, active, autopost, last_post_at, added_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(chat_id) DO UPDATE SET "
        "title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE chats.title END, "
        "type=CASE WHEN excluded.type<>'' THEN excluded.type ELSE chats.type END, "
        "active=excluded.active",
        # last_post_at = now: the first autopost comes one interval after joining, not right away
        (str(chat_id), title or "", type_ or "", 1 if active else 0,
         1 if autopost_default else 0, now, now))


def migrate_chat(conn, old_id, new_id):
    with tx(conn):
        conn.execute("DELETE FROM chats WHERE chat_id=?", (str(new_id),))
        conn.execute("UPDATE chats SET chat_id=?, type='supergroup' WHERE chat_id=?",
                     (str(new_id), str(old_id)))


def set_chat_active(conn, chat_id, active):
    conn.execute("UPDATE chats SET active=? WHERE chat_id=?", (1 if active else 0, str(chat_id)))


def set_autopost(conn, chat_id, on):
    conn.execute("UPDATE chats SET autopost=? WHERE chat_id=?", (1 if on else 0, str(chat_id)))


def list_chats(conn):
    return conn.execute("SELECT * FROM chats ORDER BY active DESC, added_at DESC").fetchall()


def chats_due(conn, now, interval_hours, fixed=()):
    """Chats due for a post: active, autopost on, at least one interval since the last post.

    Chats from `fixed` (set in the config) are added automatically and get a post on first run.
    """
    for cid in fixed:
        conn.execute("INSERT OR IGNORE INTO chats(chat_id, active, autopost, last_post_at, added_at) "
                     "VALUES(?, 1, 1, 0, ?)", (str(cid), int(now)))
    cutoff = now - interval_hours * 3600
    rows = conn.execute("SELECT * FROM chats WHERE active=1 AND autopost=1 AND last_post_at<=?",
                        (cutoff,)).fetchall()
    return rows


def touch_chat(conn, chat_id, now=None):
    conn.execute("UPDATE chats SET last_post_at=? WHERE chat_id=?",
                 (int(now or time.time()), str(chat_id)))


# ---------------------------------------------------------------- posts and votes

def post_key(chat_id=None, message_id=None, inline_id=None):
    if inline_id:
        return "i:" + str(inline_id)
    return f"{chat_id}:{message_id}"


def record_post(conn, key, qid, chat_id=None, message_id=None):
    conn.execute("INSERT OR IGNORE INTO posts(key, question_id, chat_id, message_id, created_at) "
                 "VALUES(?, ?, ?, ?, ?)", (key, qid, None if chat_id is None else str(chat_id),
                                           message_id, int(time.time())))


def record_vote(conn, key, qid, user_id, name, choice):
    """One vote per person per post. Returns (is_new_vote, recorded_choice)."""
    if choice not in (1, 2):
        raise DataError("Нет такого варианта")
    with tx(conn):
        conn.execute("INSERT OR IGNORE INTO posts(key, question_id, created_at) VALUES(?, ?, ?)",
                     (key, qid, int(time.time())))
        row = conn.execute("SELECT choice FROM votes WHERE post_key=? AND user_id=?",
                           (key, user_id)).fetchone()
        if row:
            return False, row["choice"]
        conn.execute("INSERT INTO votes(post_key, user_id, choice, name, at) VALUES(?, ?, ?, ?, ?)",
                     (key, user_id, choice, name[:64], int(time.time())))
        col = "votes_a" if choice == 1 else "votes_b"
        conn.execute(f"UPDATE questions SET {col}={col}+1 WHERE id=?", (qid,))
        return True, choice


def vote_counts(conn, key):
    c = {1: 0, 2: 0}
    for row in conn.execute("SELECT choice, COUNT(*) n FROM votes WHERE post_key=? GROUP BY choice",
                            (key,)):
        c[row["choice"]] = row["n"]
    return c


def voters(conn, key):
    return conn.execute("SELECT name, choice FROM votes WHERE post_key=? ORDER BY at, rowid",
                        (key,)).fetchall()


def stats(conn):
    q = conn.execute("SELECT COUNT(*), COALESCE(SUM(enabled),0), COALESCE(SUM(votes_a+votes_b),0) "
                     "FROM questions").fetchone()
    c = conn.execute("SELECT COUNT(*) FROM chats WHERE active=1").fetchone()[0]
    p = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    return {"questions": q[0], "enabled": q[1], "votes": q[2], "chats": c, "posts": p}
