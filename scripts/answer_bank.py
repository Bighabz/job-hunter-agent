"""Candidate-owned, versioned answers shared by the dashboard and application runner."""
from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from interview_qa import HERE, SENSITIVE


def normalize(question):
    # Deliberately conservative: punctuation and wording remain meaningful.
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', question)).strip().rstrip('*').strip().casefold()


def question_id(question):
    return hashlib.sha256(normalize(question).encode()).hexdigest()


def connect(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / '_dashboard.sqlite3', timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE IF NOT EXISTS answers (
        question_id TEXT PRIMARY KEY, question TEXT NOT NULL, answer TEXT NOT NULL,
        enabled INTEGER NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS answer_revisions (
        question_id TEXT NOT NULL, version INTEGER NOT NULL, answer TEXT NOT NULL,
        enabled INTEGER NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(question_id, version));
      CREATE TABLE IF NOT EXISTS application_details (
        job_key TEXT PRIMARY KEY, job_type TEXT NOT NULL DEFAULT 'Unclassified',
        is_favorite INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS replies (
        id TEXT PRIMARY KEY, job_key TEXT NOT NULL, received_at TEXT NOT NULL,
        kind TEXT NOT NULL, reason TEXT NOT NULL, note TEXT NOT NULL,
        source TEXT NOT NULL, recorded_at TEXT NOT NULL);
    ''')
    return db


class ConflictError(ValueError):
    pass


def save(root, question, answer, enabled=True, expected_version=0):
    if not isinstance(question, str) or not normalize(question) or len(question) > 10000:
        raise ValueError('Enter the complete question (up to 10,000 characters).')
    if SENSITIVE.search(question):
        raise ValueError('Credentials and financial identifiers cannot be saved as reusable answers.')
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 50000:
        raise ValueError('Enter an answer (up to 50,000 characters).')
    if not isinstance(enabled, bool) or type(expected_version) is not int:
        raise ValueError('Invalid answer version or reuse setting.')
    qid = question_id(question)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    with closing(connect(root)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT version FROM answers WHERE question_id=?', (qid,)).fetchone()
        version = old['version'] if old else 0
        if version != expected_version:
            raise ConflictError('This answer changed in another session. Refresh before saving.')
        db.execute('INSERT OR REPLACE INTO answers VALUES (?,?,?,?,?,?)',
                   (qid, question, answer, int(enabled), version + 1, stamp))
        db.execute('INSERT INTO answer_revisions VALUES (?,?,?,?,?)',
                   (qid, version + 1, answer, int(enabled), stamp))
    return {'question_id': qid, 'version': version + 1}


def all_answers(root):
    with closing(connect(root)) as db:
        return {r['question_id']: dict(r) for r in db.execute('SELECT * FROM answers')}


def revisions(root, qid):
    with closing(connect(root)) as db:
        return [dict(r) for r in db.execute(
            'SELECT * FROM answer_revisions WHERE question_id=? ORDER BY version DESC', (qid,))]


def resolve(root, question):
    row = all_answers(root).get(question_id(question))
    return row if row and row['enabled'] else None


def prepare_config(cfg, root):
    """Resolve complete known labels before the existing personal-answer gate."""
    import copy
    cfg = copy.deepcopy(cfg)
    remaining = []
    for question in cfg.get('unmapped_required', []):
        saved = resolve(root, question.get('label', ''))
        if saved and question.get('name'):
            cfg.setdefault('text', {})[question['name']] = saved['answer']
            cfg.setdefault('_saved_question_ids', {})[question['name']] = saved['question_id']
        else:
            remaining.append(question)
    cfg['unmapped_required'] = remaining
    return cfg


def verify_config_questions(page, cfg):
    """A config field ID alone never authorizes using a saved personal answer."""
    expected = cfg.get('_saved_question_ids', {})
    if not expected:
        return
    rows = page.evaluate((HERE / 'interview_qa_capture.js').read_text(encoding='utf-8'))
    for field, qid in expected.items():
        matches = [r for r in rows if r['field'] == field]
        if len(matches) != 1 or question_id(matches[0]['question']) != qid:
            raise ValueError('The visible question differs from the approved answer mapping; review required.')


def apply_saved_answers(page, root):
    """Override text fields by full captured label, then verify exact browser values.

    Unsupported matching controls stop the run instead of paraphrasing, truncating,
    or silently falling back. Called after ordinary filling and before every submit.
    """
    bank = all_answers(root)
    if not any(r['enabled'] for r in bank.values()):
        return 0
    capture_js = (HERE / 'interview_qa_capture.js').read_text(encoding='utf-8')
    rows = page.evaluate(capture_js)
    expected = []
    for row in rows:
        saved = bank.get(question_id(row['question']))
        if not saved or not saved['enabled']:
            continue
        if SENSITIVE.search(row['question'] + ' ' + row['field']):
            raise ValueError('Saved answer matched a protected field; manual review required.')
        # IDs and names are data, never interpolated as executable selectors.
        field = json.dumps(row['field'])
        loc = page.locator(f'[id={field}], [name={field}]').filter(visible=True)
        if loc.count() != 1:
            raise ValueError('Saved answer requires one unambiguous visible field: ' + row['question'])
        kind = loc.evaluate("e => ({tag:e.tagName, type:e.type, role:e.getAttribute('role'), max:e.maxLength})")
        if kind['tag'] not in ('INPUT', 'TEXTAREA') or kind['type'] not in ('text', 'textarea', 'email', 'tel', 'url', 'search') or kind['role'] == 'combobox':
            raise ValueError('Saved verbatim answer needs a text field; review this control: ' + row['question'])
        if kind['max'] >= 0 and len(saved['answer'].encode('utf-16-le')) // 2 > kind['max']:
            raise ValueError('Saved answer exceeds the employer character limit: ' + row['question'])
        loc.fill(saved['answer'])
        if loc.input_value() != saved['answer']:
            raise ValueError('The employer form changed the saved answer: ' + row['question'])
        expected.append((row['field'], saved['answer']))
    actual = {r['field']: r['answer'] for r in page.evaluate(capture_js)}
    if any(actual.get(field) != answer for field, answer in expected):
        raise ValueError('Saved answer readback mismatch; submission blocked.')
    return len(expected)
