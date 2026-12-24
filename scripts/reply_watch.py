#!/usr/bin/env python3
"""Text the candidate when a person at an employer writes back. A systemd timer runs this every 5 minutes.

Why: on 2026-10-21 a head of security invited him to interview and the email sat unanswered for a
month. This reads only the 20 newest unread message headers (gmail_feed) and texts him for
"interview" and "question" messages. Receipts, rejections, scams and marketing never text.

An alert waits in QUEUE until it was really delivered; only then is its email marked seen. A long queue
goes out as a short digest. Three failed reads in a row are one incident and give one alert; when all
three were browser timeouts, Chrome is restarted (at most hourly, never while a batch holds its lock).
Exit codes: 0 fine, 3 the mailbox could not be read (this script alerts about it itself, so the unit
treats 3 as handled), 4 the queue could not be delivered.

    /opt/pw-venv/bin/python scripts/reply_watch.py          # normal run
    /opt/pw-venv/bin/python scripts/reply_watch.py --dry    # print classifications, send and save nothing
"""
import argparse
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, '/home/clawd/me/asks')
import gmail_feed  # noqa: E402

SEEN = Path('/var/lib/clawd-notify/reply_watch_seen.json')
QUEUE = Path('/var/lib/clawd-notify/reply_watch_queue.json')
HEALTH = Path('/var/lib/clawd-notify/reply_watch_health.json')
BATCH_LOCK = Path('/home/clawd/me/job-autopilot/batch.lock')    # the lock external_batch.py takes
MAX_TEXTS_PER_RUN = 3
DIGEST_LINES = 10               # alerts in one digest; the rest go out on the next run
FAILURES_FOR_INCIDENT = 3
RESTART_EVERY = 3600            # seconds between Chrome restarts
INCIDENT = 'incident:'          # queue id prefix of the "reply alerts are paused" alert

SCAM = re.compile(r'telegram|whatsapp|signal app|data entry|personal assistant|payroll (clerk|processing)|'
                  r'ultrahire|check deposit|mystery shopper|reshipping|kindly (send|provide|reply)', re.I)
RECEIPT = re.compile(r"application (was |has been )?(received|submitted|sent)|thank(s| you) for (applying|your "
                     r"(application|interest))|we('ve| have) received your|received your application|"
                     r"application confirmation|security code for your application", re.I)
REJECT = re.compile(r'unfortunately|not (be )?moving forward|other candidates|not (been )?selected|decided not to|'
                    r'regret to|will not be (moving|proceeding)|position has been filled|pursue other', re.I)
INVITE = re.compile(r'\binterview|phone screen|schedule (a|an|your|some|time)|your availability|availability (for|to)|'
                    r'next steps?|assessment|would like to (set up|speak|talk|chat|meet|connect)|set up a (call|time)|'
                    r'calendly|are you (still )?(available|interested)', re.I)
INVITE_SUBJECT = re.compile(r'\binterview|phone screen|schedule|next steps?|assessment|invitation', re.I)
JOBISH = re.compile(r'application|applicant|position|\brole\b|opportunity|candidate|resume|interview|hiring|recruit|'
                    r'\bjob\b|employment', re.I)
BULK = re.compile(r'no-?reply|do-?not-?reply|notification|newsletter|marketing|mailer|\bnews@|alerts?@|jobalert|'
                  r'jobs-listings|digest|updates?@|promo|deals', re.I)


def classify(sender, subject, summary):
    """Return 'interview', 'question', 'rejection', 'receipt', 'scam' or 'other'."""
    text = subject + ' ' + summary
    if SCAM.search(text):
        return 'scam'
    bulk = bool(BULK.search(sender))
    if bulk:
        # Automated mail only counts when its SUBJECT says so: receipts mention interviews hypothetically.
        if REJECT.search(text) and JOBISH.search(text):
            return 'rejection'
        if INVITE_SUBJECT.search(subject) and JOBISH.search(text) and not RECEIPT.search(subject):
            return 'interview'
        return 'receipt' if RECEIPT.search(text) else 'other'
    if not JOBISH.search(text):
        return 'other'
    if INVITE.search(text):
        return 'interview'          # a person inviting him wins over thank-you wording in the same email
    if REJECT.search(text):
        return 'rejection'
    if RECEIPT.search(text):
        return 'receipt'
    return 'question' if '?' in text else 'other'


def alert_text(entry, kind):
    who = entry['name'] or entry['sender']
    label = 'Interview or next step' if kind == 'interview' else 'An employer asked you something'
    return f"{label}: {who[:40]} ({entry['sender'].split('@')[-1][:30]}): \"{entry['subject'][:70]}\". It is in your Gmail; reply today."


def load_seen(path=SEEN):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    return [x for x in data if isinstance(x, str)] if isinstance(data, list) else []


def load_queue(path=QUEUE):
    """Alerts not delivered yet: [{'id', 'text', 'line'}], oldest first."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    return [x for x in data if isinstance(x, dict) and all(isinstance(x.get(k), str) for k in ('id', 'text', 'line'))
            ] if isinstance(data, list) else []


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(value))
    os.replace(temp, path)


def queue_item(entry, kind):
    who = (entry['name'] or entry['sender'])[:30]
    label = 'interview' if kind == 'interview' else 'question'
    return {'id': entry['id'], 'text': alert_text(entry, kind),
            'line': f"{entry['received']:%b %d} {label}, {who}: {entry['subject'][:50]}"}


def digest_text(items):
    return f'{len(items)} alerts were waiting. The emails are in your Gmail:\n' + '\n'.join('- ' + x['line'] for x in items)


def was_delivered(result):
    """send() returns 'sent:...' on delivery. None is a plain callback without a status, which counts as done."""
    return result is None or (isinstance(result, str) and result.startswith('sent'))


def deliver(queue, seen, send, save=lambda: None, limit=MAX_TEXTS_PER_RUN):
    """Send queued alerts, at most `limit` messages; the last one is a digest when more are waiting.

    Changes queue and seen in place, and calls save() after each delivery. Stops at the first message that
    was not delivered. Returns (messages delivered, error text or None)."""
    count = 0
    while queue and count < limit:
        batch = queue[:DIGEST_LINES] if count == limit - 1 and len(queue) > 1 else queue[:1]
        try:
            result = send(digest_text(batch) if len(batch) > 1 else batch[0]['text'])
        except Exception as exc:        # a refused or unreachable service: keep everything for the next run
            return count, str(exc) or type(exc).__name__
        if not was_delivered(result):
            return count, None
        del queue[:len(batch)]
        seen.extend(x['id'] for x in batch if not x['id'].startswith(INCIDENT))
        save()
        count += 1
    return count, None


def collect(entries, seen, queue):
    """Classify new entries: important ones join the queue, all others are marked seen. Returns [(kind, entry)]."""
    known, results = set(seen) | {x['id'] for x in queue}, []
    for entry in reversed(entries):     # oldest first, so alerts arrive in order
        if not entry['id'] or entry['id'] in known:
            continue
        kind = classify(entry['sender'], entry['subject'], entry['summary'])
        results.append((kind, entry))
        known.add(entry['id'])
        if kind in ('interview', 'question'):
            queue.append(queue_item(entry, kind))
        else:
            seen.append(entry['id'])
    return results


def run(entries, seen, send, limit=MAX_TEXTS_PER_RUN, queue=None, save=lambda: None):
    """Classify unseen entries and deliver the queue. Returns (seen list, [(kind, entry)]).

    An email is in the returned seen list only when it needs no alert or its alert was delivered."""
    queue = [] if queue is None else queue
    results = collect(entries, seen, queue)
    save()
    deliver(queue, seen, send, save, limit)
    return seen[-600:], results


def load_health(path=HEALTH):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {'failures': int(data.get('failures') or 0), 'timeouts': int(data.get('timeouts') or 0),
            'alerted': bool(data.get('alerted')), 'last_restart': float(data.get('last_restart') or 0)}


def browser_ready(seconds=40):
    for _ in range(seconds):
        try:
            with urllib.request.urlopen('http://127.0.0.1:9222/json/version', timeout=2):
                return True
        except OSError:
            time.sleep(1)
    return False


def restart_chrome(health, save, now=None, lock_path=BATCH_LOCK, call=subprocess.run, ready=browser_ready):
    """Restart Chrome while holding the batch lock. Returns 'restarted', 'failed', 'busy' or 'too-soon'."""
    now = time.time() if now is None else now
    if now - health['last_restart'] < RESTART_EVERY:
        return 'too-soon'
    with Path(lock_path).open('a') as lock:         # closing the file releases the lock
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'busy'
        # run.sh works a moment before and after the lock; stopping Chrome then would still kill that unit
        state = call(['systemctl', 'is-active', 'job-autopilot.service'], capture_output=True, text=True, timeout=20)
        if (state.stdout or '').strip() not in ('inactive', 'failed'):
            return 'busy'
        health['last_restart'] = now
        save()                                      # saved first, so a crash here cannot cause a restart loop
        try:
            done = call(['systemctl', 'restart', 'chrome.service'], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            return 'failed'
        return 'restarted' if done.returncode == 0 and ready() else 'failed'


def incident_text(reason, action):
    note = {'restarted': ' The server browser was restarted, but the mailbox still cannot be read.',
            'failed': ' Restarting the server browser failed.',
            'busy': ' The browser restart is waiting for an application batch to finish.'}.get(action, '')
    return f'Reply alerts are paused: {reason}.{note} Check that Gmail is signed in on the server browser.'


def read_mailbox(fetch, health, queue, save, heal=restart_chrome):
    """Return the entries, or None when the mailbox cannot be read. Keeps the incident state up to date."""
    action = None
    while True:
        try:
            entries = fetch()
        except gmail_feed.FeedError as exc:
            reason = str(exc)
        else:
            if health['failures'] >= FAILURES_FOR_INCIDENT:
                queue[:] = [x for x in queue if not x['id'].startswith(INCIDENT)]   # over: an unsent alert is stale
                if action == 'restarted' and not health['alerted']:
                    queue.append(incident_item('The server browser had stopped answering. It was restarted and '
                                               'reply alerts work again. Nothing to do.'))
            health.update(failures=0, timeouts=0, alerted=False)
            save()
            return entries
        print('feed unavailable: ' + reason, file=sys.stderr)
        if action is None:              # the second read after a restart belongs to the same failure
            health['failures'] += 1
            health['timeouts'] = health['timeouts'] + 1 if 'TimeoutError' in reason else 0
            save()
            if health['timeouts'] >= FAILURES_FOR_INCIDENT:
                action = heal(health, save)
                print('browser restart: ' + action, file=sys.stderr)
                if action == 'restarted':
                    continue
        if health['failures'] >= FAILURES_FOR_INCIDENT and not health['alerted']:
            queue[:] = [x for x in queue if not x['id'].startswith(INCIDENT)]
            queue.append(incident_item(incident_text(reason, action)))
            health['alerted'] = True    # it is in the queue now, which delivers it exactly once
            save()
        return None


def incident_item(text):
    return {'id': INCIDENT + dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'), 'text': text,
            'line': text[:160]}


def main(argv=None, fetch=None, send=None, heal=restart_chrome):
    parser = argparse.ArgumentParser(description='Text the candidate about employer replies.')
    parser.add_argument('--dry', action='store_true')
    args = parser.parse_args(argv)
    fetch = fetch or gmail_feed.fetch_feed
    if args.dry:
        try:
            entries = fetch()
        except gmail_feed.FeedError as exc:
            print('feed unavailable: ' + str(exc), file=sys.stderr)
            return 3
        for entry in entries:
            print(f"{classify(entry['sender'], entry['subject'], entry['summary']):9s} | {entry['sender'][:34]:34s} | "
                  f"{entry['subject'][:60]}")
        return 0
    if send is None:
        import notify_sms
        send = notify_sms.send
    first_run = not SEEN.exists()
    seen, health = load_seen(SEEN), load_health(HEALTH)
    queue = [x for x in load_queue(QUEUE) if x['id'] not in set(seen)]
    read = False

    def save():
        if not first_run or read:       # the file's existence is what ends the first run
            write_json(SEEN, seen[-600:])
        write_json(QUEUE, queue)
        write_json(HEALTH, health)

    entries, results = read_mailbox(fetch, health, queue, save, heal), []
    read = entries is not None
    if entries is not None and first_run:
        results = collect(entries, seen, queue)
        seen.extend(x['id'] for x in queue if not x['id'].startswith(INCIDENT))     # old mail is never texted
        queue[:] = [x for x in queue if x['id'].startswith(INCIDENT)]
    elif entries is not None:
        results = collect(entries, seen, queue)
    save()
    messages, error = deliver(queue, seen, send, save)
    counts = {}
    for kind, _entry in results:
        counts[kind] = counts.get(kind, 0) + 1
    print(json.dumps({'new': len(results), 'by_kind': counts, 'first_run_no_texts': first_run,
                      'messages_sent': messages, 'waiting': len(queue)}))
    if error:
        print('alerts not delivered, kept for the next run: ' + error, file=sys.stderr)
    return 3 if entries is None else 4 if error else 0


if __name__ == '__main__':
    sys.exit(main())
