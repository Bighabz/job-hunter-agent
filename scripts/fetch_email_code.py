#!/usr/bin/env python3
"""Print the Greenhouse security code for ONE application, taken from the newest unread mail.

    /opt/pw-venv/bin/python scripts/fetch_email_code.py --company "Samsara"

Waits up to --wait seconds (default 180) for a message from Greenhouse whose subject is exactly
"Security code for your application to <company>" and that arrived in the last --fresh-minutes
(default 10). Prints "CODE <8 characters>" and exits 0, or "NO_CODE: <reason>" and exits 3.
Nothing else from the mailbox is printed, stored or logged, and each message is handed out once.
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmail_feed  # noqa: E402

SENDER = 'no-reply@us.greenhouse-mail.io'
CODE_RE = re.compile(r'on your application:\s*#?\s*([A-Za-z0-9]{8})(?![A-Za-z0-9])')
USED = HERE.parent / 'applications' / '_email_codes_used.json'
EMAIL_NAMES = {'vardaspace': 'Varda Space Industries'}   # board name -> the name Greenhouse puts in the subject


def normalize(text):
    """Compare names the way a person would: case, '&' versus 'and', punctuation and spacing do not matter."""
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', text.casefold().replace('&', ' and ')).split())


def find_code(entries, company, now, fresh_minutes=10, used=frozenset()):
    """Return (message id, code) for the newest matching unused message, or None."""
    company = EMAIL_NAMES.get(company.casefold().strip(), company)
    wanted = normalize('Security code for your application to ' + company)
    for entry in entries:  # newest first
        if entry['sender'] != SENDER or normalize(entry['subject']) != wanted:
            continue
        age = (now - entry['received']).total_seconds()
        if age < -60 or age > fresh_minutes * 60:
            continue
        if digest(entry['id']) in used:
            continue
        match = CODE_RE.search(entry['summary'])
        if match:
            return entry['id'], match.group(1)
    return None


def digest(message_id):
    return hashlib.sha256(message_id.encode()).hexdigest()[:24]


def load_used(path=None):
    try:
        data = json.loads(Path(path or USED).read_text())
    except (OSError, ValueError):
        return []
    return [x for x in data if isinstance(x, str)] if isinstance(data, list) else []


def remember(message_id, path=None):
    path = Path(path or USED)
    used = (load_used(path) + [digest(message_id)])[-200:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(used))


def main(argv=None, fetch=gmail_feed.fetch_feed, sleep=time.sleep, clock=time.monotonic):
    parser = argparse.ArgumentParser(description='Print one Greenhouse application security code.')
    parser.add_argument('--company', required=True, help='employer name exactly as the application page shows it')
    parser.add_argument('--wait', type=int, default=180)
    parser.add_argument('--fresh-minutes', type=int, default=10)
    args = parser.parse_args(argv)
    deadline = clock() + max(0, min(args.wait, 300))
    reason = 'no matching message arrived'
    while True:
        try:
            found = find_code(fetch(), args.company, dt.datetime.now(dt.timezone.utc), args.fresh_minutes,
                              frozenset(load_used()))
        except gmail_feed.FeedError as exc:
            found, reason = None, str(exc)
        if found:
            remember(found[0])
            print('CODE ' + found[1])
            return 0
        if clock() >= deadline:
            print('NO_CODE: ' + reason)
            return 3
        sleep(8)


if __name__ == '__main__':
    sys.exit(main())
