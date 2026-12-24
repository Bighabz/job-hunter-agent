"""Questions JobHunter could not answer, and the evening check-in counts. One small SQLite file.

the candidate, 2026-11-20: "it should text me every time it has an answer that it doesn't know the answer to and
ask for my response. And then save it for next time." He answers on a private link, not by text reply:
texts sent to the 855 number are read by another assistant (the SAM session on Beeep).
"""
import datetime as dt
import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

import answer_bank

HERE = Path(__file__).resolve().parent
APPS = Path(os.environ.get('JOBHUNT_APPLICATIONS', str(HERE.parent / 'applications')))
DB_NAME = '_questions.sqlite3'
BASE_URL = 'https://j4digital.net/ask'


def now_iso(now=None):
    return (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec='seconds')


def connect(root=None):
    root = Path(root or APPS)
    path = root / DB_NAME
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE NOT NULL, qid TEXT UNIQUE NOT NULL,
        question TEXT NOT NULL, company TEXT NOT NULL, role TEXT NOT NULL, options TEXT NOT NULL,
        state TEXT NOT NULL, created_at TEXT NOT NULL, asked_at TEXT, answered_at TEXT, answer TEXT);
      CREATE TABLE IF NOT EXISTS checkins (
        day TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, count INTEGER, answered_at TEXT);
      CREATE TABLE IF NOT EXISTS links (name TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL);
    ''')
    db.commit()
    # The applier runs as root and the answer page runs as clawd: keep the file owned like its folder.
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        owner = root.stat()
        os.chown(path, owner.st_uid, owner.st_gid)
    return db


def open_question(root, question, company='', role='', options=''):
    """Return (row, created). The same question (same normalized wording) is only ever stored once."""
    qid = answer_bank.question_id(question)
    with closing(connect(root)) as db, db:
        row = db.execute('SELECT * FROM questions WHERE qid=?', (qid,)).fetchone()
        if row:
            return dict(row), False
        db.execute('INSERT INTO questions (token,qid,question,company,role,options,state,created_at) VALUES (?,?,?,?,?,?,?,?)',
                   (secrets.token_urlsafe(18), qid, question.strip(), company.strip(), role.strip(), options.strip(),
                    'new', now_iso()))
        return dict(db.execute('SELECT * FROM questions WHERE qid=?', (qid,)).fetchone()), True


def set_state(root, question_id, state, now=None):
    with closing(connect(root)) as db, db:
        if state == 'asked':
            db.execute('UPDATE questions SET state=?, asked_at=? WHERE id=?', (state, now_iso(now), question_id))
        else:
            db.execute('UPDATE questions SET state=? WHERE id=?', (state, question_id))


def by_token(root, token):
    with closing(connect(root)) as db:
        row = db.execute('SELECT * FROM questions WHERE token=?', (token,)).fetchone()
    return dict(row) if row else None


def set_answer(root, token, answer, now=None):
    with closing(connect(root)) as db, db:
        db.execute("UPDATE questions SET state='answered', answer=?, answered_at=? WHERE token=?",
                   (answer, now_iso(now), token))


def inbox_token(root):
    """The one private link that lists every unanswered question (created on first use, then never changes).
    the candidate, 2026-11-24: make all the questions I haven't answered one link, so I don't tap a hundred times."""
    with closing(connect(root)) as db, db:
        row = db.execute("SELECT token FROM links WHERE name='inbox'").fetchone()
        if row:
            return row['token']
        token = secrets.token_urlsafe(18)
        db.execute("INSERT INTO links (name, token) VALUES ('inbox', ?)", (token,))
        return token


def is_inbox(root, token):
    with closing(connect(root)) as db:
        return db.execute("SELECT 1 FROM links WHERE name='inbox' AND token=?", (token,)).fetchone() is not None


def inbox_url(root):
    return f'{BASE_URL}/all/{inbox_token(root)}'


def unanswered(root):
    """Every question still waiting for the candidate (texted, held, or new), oldest first."""
    with closing(connect(root)) as db:
        return [dict(r) for r in db.execute("SELECT * FROM questions WHERE state!='answered' ORDER BY id")]


def answered_count(root):
    with closing(connect(root)) as db:
        return db.execute("SELECT COUNT(*) FROM questions WHERE state='answered'").fetchone()[0]


def asked_on(root, day):
    """How many questions were texted on that Pacific calendar day (ISO date string)."""
    with closing(connect(root)) as db:
        rows = [r['asked_at'] for r in db.execute('SELECT asked_at FROM questions WHERE asked_at IS NOT NULL')]
    return sum(1 for stamp in rows if local_day(stamp) == day)


def queued(root):
    with closing(connect(root)) as db:
        return [dict(r) for r in db.execute("SELECT * FROM questions WHERE state='queued' ORDER BY id")]


def local_day(stamp):
    from zoneinfo import ZoneInfo
    return dt.datetime.fromisoformat(stamp).astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat()


def checkin_token(root, day):
    """The private link token for that day's check-in (created on first use). day is an ISO date string."""
    with closing(connect(root)) as db, db:
        row = db.execute('SELECT token FROM checkins WHERE day=?', (day,)).fetchone()
        if row:
            return row['token']
        token = secrets.token_urlsafe(18)
        db.execute('INSERT INTO checkins (day, token) VALUES (?,?)', (day, token))
        return token


def record_checkin(root, token, count, now=None):
    """Store the number for the day that token belongs to. Returns the day, or None for an unknown token."""
    with closing(connect(root)) as db, db:
        row = db.execute('SELECT day FROM checkins WHERE token=?', (token,)).fetchone()
        if not row:
            return None
        db.execute('UPDATE checkins SET count=?, answered_at=? WHERE token=?', (int(count), now_iso(now), token))
        return row['day']


def checkin_count(root, day):
    with closing(connect(root)) as db:
        row = db.execute('SELECT count FROM checkins WHERE day=?', (day,)).fetchone()
    return row['count'] if row and row['count'] is not None else None


def checkin_day(root, token):
    with closing(connect(root)) as db:
        row = db.execute('SELECT day, count FROM checkins WHERE token=?', (token,)).fetchone()
    return dict(row) if row else None
