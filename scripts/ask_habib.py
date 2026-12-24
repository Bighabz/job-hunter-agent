#!/usr/bin/env python3
"""Ask the candidate a form question JobHunter cannot answer, by text, and reuse his answer next time.

    python3 scripts/ask_habib.py --input applications/_ask_1.json     # the applier calls this
    python3 scripts/ask_habib.py --flush                              # send questions held overnight

The input file is JSON: {"question": "...", "company": "...", "role": "...", "options": "A | B | C"}.
It prints exactly one line:
    ANSWER <text>     an approved answer exists: enter it exactly
    PENDING Q<n> ...  he was already texted and has not answered: skip this application
    QUEUED Q<n> ...   held for the once-a-day digest: skip this application
    REFUSED <reason>  never asked (too short, or a password/bank/SSN style question)
He answers on a private link (questions_db.BASE_URL), and the answer goes into the answer bank.
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, '/home/clawd/me/asks')
import answer_bank  # noqa: E402
import answers_cli  # noqa: E402
import questions_db as qdb  # noqa: E402
import stock_answers  # noqa: E402

PT = ZoneInfo('America/Los_Angeles')
QUIET_BEFORE, QUIET_FROM = 8, 22          # no texts before 08:00 or from 22:00 Pacific


def quiet(now):
    hour = now.astimezone(PT).hour
    return hour < QUIET_BEFORE or hour >= QUIET_FROM


def decide(root, payload, now, send):
    """Handle one unknown question. Returns the single output line."""
    question = str(payload.get('question') or '').strip()
    if len(question) < 8 or len(question) > 2000:
        return 'REFUSED the question must be between 8 and 2000 characters'
    if answer_bank.SENSITIVE.search(question):
        return 'REFUSED credentials and financial or identity numbers are never asked for or stored'
    saved = answer_bank.resolve(root, question)
    if saved:
        options = str(payload.get('options') or '') or answers_cli.saved_options(root).get(saved['question_id'], '')
        return 'ANSWER ' + answers_cli.option_text(question, options, saved['answer'])
    basic = stock_answers.answer(question, options=str(payload.get('options') or ''), role=str(payload.get('role') or ''))
    if basic:
        return 'ANSWER ' + basic
    row, _created = qdb.open_question(root, question, str(payload.get('company') or ''),
                                      str(payload.get('role') or ''), str(payload.get('options') or ''))
    tag = f"Q{row['id']}"
    if row['state'] == 'answered' and row['answer']:
        return 'ANSWER ' + answers_cli.option_text(question, row['options'], row['answer'])
    if row['state'] == 'asked':
        return f'PENDING {tag}: the candidate was already asked and has not answered yet; skip this application for now'
    qdb.set_state(root, row['id'], 'queued')          # one digest a day, never one message per question (2026-12-22)
    return f'QUEUED {tag}: the question is held until texts are allowed; skip this application for now'


def flush(root, now, send):
    """Send ONE message covering every held question. Returns how many questions it covered."""
    rows = qdb.queued(root)
    if not rows or quiet(now):
        return 0
    waiting = len(qdb.unanswered(root))
    try:
        result = send(f'JobHunter: {len(rows)} new question(s), {waiting} waiting. Answer them on one page: {qdb.inbox_url(root)}')
    except Exception:
        return 0
    if result == 'muted':
        return 0
    for row in rows:
        qdb.set_state(root, row['id'], 'asked', now)
    return len(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Ask the candidate one unanswered form question by text.')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--input', type=Path, help='JSON file with question, company, role, options')
    group.add_argument('--flush', action='store_true', help='send questions that were held')
    args = parser.parse_args(argv)
    import notify_sms
    now = dt.datetime.now(dt.timezone.utc)
    if args.flush:
        print(json.dumps({'sent': flush(qdb.APPS, now, notify_sms.send)}))
        return 0
    try:
        payload = json.loads(args.input.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        print('REFUSED the input file could not be read: ' + type(exc).__name__)
        return 2
    if not isinstance(payload, dict):
        print('REFUSED the input file must hold one JSON object')
        return 2
    print(decide(qdb.APPS, payload, now, notify_sms.send))
    return 0


if __name__ == '__main__':
    sys.exit(main())
