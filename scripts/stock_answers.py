"""Basic facts JobHunter must never ask the candidate again (his words, 2026-12-22: "It should already know that").

answer(question) returns the text to enter, or None when the question is not one of these basics.
Several questions packed into one are never matched: one stock answer cannot cover them all.
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo

DECLINE = 'Decline to self-identify (choose the option that means this)'


def next_monday(today=None):
    today = today or dt.datetime.now(ZoneInfo('America/Los_Angeles')).date()
    return today + dt.timedelta(days=7 - today.weekday())


PAST = (r'\bdid\b|\b(last|previous|prior|former|past|most recent|current|first)\s+(\w+\s+){0,2}(job|role|position|employer|employment|company)\b'
        r'|\b(was|were|started|began|degree|school|college|university)\b')
FUTURE = r'\b(can|could|would|will|able|available|availability|earliest|soon|soonest|desired|new)\b'
IT_ROLE = (r'\bIT\b|(?i:information technology|help ?desk|service desk|desktop|(technical|application|tech|cloud) support|sys ?admin'
           r'|\bsystems? (support|admin\w*|engineer|analyst|technician|specialist|operations)|\bnetwork(ing)? (support|admin\w*|engineer|analyst'
           r'|technician|specialist|operations|security)|\bnoc\b|\bsoc\b|cyber|security)')
NOT_IT = r'(?i)\bguard|security officer|\barmed|\bsales\b|\baccount\b|marketing|recruit'
AMOUNT = r'(\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?k\b|\d{5,6})'
ASK, FLOOR = 60000, 50000                 # EXAMPLE numbers: set your own desired salary and minimum


def money(text):
    text = text.lower().replace(',', '').replace(' ', '')
    return float(text[:-1]) * 1000 if text.endswith('k') else float(text)


def salary(question, options=''):
    """The desired salary, or the top of a lower listed range. None when the listed top is under his floor: never enter less."""
    text = re.sub(r'\b40[13]\s?\(?[kb]\)?', ' ', f'{question} | {options}', flags=re.I)
    pair = rf'\$?\s?(\d{{2,3}}(?:\.\d+)?|{AMOUNT[1:-1]})\s?(?:-|\u2013|\u2014|to|and)\s?\$?\s?{AMOUNT}'
    tops = [money(m[2]) for m in re.finditer(pair, text, re.I)]
    if re.search(rf'{AMOUNT}\s?(\+|or more|or above|and above|and up)|(over|above|more than)\s\$?\s?{AMOUNT}', text, re.I):
        return str(ASK)                    # the list has an open top
    if not tops:
        tops = [money(m[1]) for m in re.finditer(rf'(?:up to|maximum(?: of)?|max(?: of)?|pays|salary is|budget is|capped at)\s\$?\s?{AMOUNT}', text, re.I)]
    top = max(tops, default=ASK)
    return None if top < FLOOR else str(int(min(ASK, top)))


def answer(question, today=None, options='', role=''):
    q = ' '.join(str(question or '').lower().split())
    has = lambda pattern: re.search(pattern, q) is not None
    if not q or has(r'\(2\)|\b2\)') or q.count('?') > 2:
        return None
    if has(r'non-?\s?compete|non-?\s?solicit|post-?employment restriction|employment (agreements?|restrictions?)'):
        return None if has(r'willing|agree to|would you sign') else 'No'
    if has(r'accommodat'):
        return None
    if has(r'transgender|sexual orientation|lgbt|\brace\b|racial|ethnic|hispanic|latin[oax]|veteran|disabilit'):
        return DECLINE
    if has(r'\bpronouns?\b'):
        return DECLINE
    if has(r'\bgender\b|\bsex\b'):
        return DECLINE
    if has(r'sponsor'):
        return 'Yes' if has(r'authori[sz]ed.*without') else ('No' if has(r'requir|need') else None)
    if has(r'(legally )?authori[sz]ed to work'):
        return 'Yes'
    start = f'No notice period (0 days). Available to start Monday {next_monday(today).isoformat()}'
    if has(r'notice period|(days?|weeks?|much|amount) (of )?notice|notice .{0,40}(employer|provide)'):
        return None if has(r'\bdid\b') else start
    if has(r'(when|how soon|how many days|earliest|date).{0,80}\bstart(ing|ed)?\b|availab\w* to start|start date'):
        # "When did you start your last job?" is history, not availability (2026-12-22).
        return None if has(r'\bdid\b') or (has(PAST) and not has(FUTURE)) else start
    off_hours = has(r'\bweekends?\b|\bevenings?\b|\bsaturdays?\b|\bsundays?\b')
    if not has(r'\bnights?\b|overnight|graveyard|on-?call|shift|travel|24/7|holiday|overtime'):
        # the candidate, 2026-12-22: "For the right IT job I would work evenings or weekends"; other jobs: weekday daytime.
        it_job = bool(re.search(IT_ROLE, role or '')) and not re.search(NOT_IT, role or '')
        if off_hours and has(r'availab|willing|\bable\b|can you|open to|comfortable'):
            if not (role or '').strip():
                return None
            return 'Yes' if it_job else 'No. Available Monday to Friday, 9 a.m. to 5 p.m. Pacific'
        if not off_hours and has(r'availab') and has(r'hours|schedule|days'):
            return 'Monday to Friday, 9 a.m. to 5 p.m. Pacific' + ('; evenings and weekends also work' if it_job else '')
    if has(r'(desired|expected|minimum|target).{0,30}(salary|compensation|pay\b)|(salary|compensation|pay) (expectation|requirement)') \
            and not has(r'\b(low|high|top|bottom) end of\b|hourly|per hour|an hour|/ ?h(ou)?r|per month|monthly') \
            and (not has(r'\bend of\b|\bmaximum\b') or has(r'\d{2}')):
        return salary(question, options)
    return None
