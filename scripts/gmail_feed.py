"""Read the newest unread Gmail headers through the browser already signed in on this server.

No password, token or app password is stored anywhere: the request rides on the live Chrome
session the candidate signed in himself (remote debugging on 127.0.0.1:9222). Gmail's Atom feed returns
at most the 20 newest unread inbox messages: sender, subject, a 200-character summary, the time.
Added 2026-11-20 for one-time application codes (fetch_email_code.py) and reply alerts
(reply_watch.py). Run with /opt/pw-venv/bin/python (Playwright lives there).
"""
import datetime as dt
import xml.etree.ElementTree as ET

FEED = 'https://mail.google.com/mail/u/0/feed/atom'
CDP = 'http://127.0.0.1:9222'


class FeedError(RuntimeError):
    """The feed could not be read. The message is safe to log and to text."""


def parse_feed(xml_text):
    """Return [{id, sender, name, subject, summary, received}], newest first.

    received is a timezone-aware datetime. Raises FeedError when the text is not a mail feed,
    which is what a signed-out browser returns (an HTML sign-in page)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        raise FeedError('Gmail did not return a mail feed (signed out?)') from None
    if not root.tag.endswith('feed'):
        raise FeedError('Gmail did not return a mail feed (signed out?)')
    ns = root.tag[:root.tag.index('}') + 1] if root.tag.startswith('{') else ''

    def text(node, *path):
        for name in path:
            node = node.find(ns + name) if node is not None else None
        return (node.text or '').strip() if node is not None else ''

    entries = []
    for entry in root.findall(ns + 'entry'):
        try:
            received = dt.datetime.fromisoformat(text(entry, 'issued').replace('Z', '+00:00'))
        except ValueError:
            continue
        if received.tzinfo is None:
            received = received.replace(tzinfo=dt.timezone.utc)
        entries.append({'id': text(entry, 'id'), 'sender': text(entry, 'author', 'email').casefold(),
                        'name': text(entry, 'author', 'name'), 'subject': text(entry, 'title'),
                        'summary': text(entry, 'summary'), 'received': received})
    entries.sort(key=lambda e: e['received'], reverse=True)
    return entries


def fetch_feed(cdp=CDP, timeout_ms=30000):
    """Fetch and parse the feed through the signed-in browser. Raises FeedError on any failure."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise FeedError('Playwright is missing: run with /opt/pw-venv/bin/python') from None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(cdp)
            response = browser.contexts[0].request.get(FEED, timeout=timeout_ms)
            status, body = response.status, response.text()
    except FeedError:
        raise
    except Exception as exc:
        raise FeedError('could not reach the server browser: ' + type(exc).__name__) from None
    if status != 200:
        raise FeedError(f'Gmail feed answered HTTP {status} (signed out?)')
    return parse_feed(body)
