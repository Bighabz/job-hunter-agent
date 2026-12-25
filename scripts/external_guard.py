"""Persistent external-application accounting. No networking or form submission."""
import argparse
import datetime as dt
import json
import os
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit, urlunsplit, parse_qs, parse_qsl, urlencode
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
APPS = Path(os.environ.get('JOBHUNT_APPLICATIONS', str(HERE.parent / 'applications')))
POLICY = HERE / 'external_policy.json'      # private; copy external_policy.example.json


def hostname_is(url, domain):
    """Match an owned domain boundary, not text in a URL or lookalike hostname."""
    try:
        host = (urlsplit(url).hostname or '').lower().rstrip('.')
    except ValueError:
        return False
    return host == domain or host.endswith('.' + domain)



OTHER_ATS = ('jobs.ashbyhq.com', 'apply.workable.com', 'jobs.lever.co', 'jobs.eu.lever.co')


def greenhouse_number(parsed, host, query):
    """The Greenhouse job number in a link, or None. It is the same number in every link to one posting."""
    if host == 'greenhouse.io' or host.endswith('.greenhouse.io'):
        match = re.search(r'/jobs/(\d+)(?:/|$)', parsed.path)
        if match:
            return match[1]
        if '/embed/' in parsed.path + '/' and re.fullmatch(r'\d+', query.get('token', [''])[0]):
            return query['token'][0]
    value = query.get('gh_jid', [''])[0]
    return value if re.fullmatch(r'\d+', value) else None


@lru_cache(maxsize=20000)
def key(url):
    p = urlsplit(url.strip())
    host = (p.hostname or '').lower()
    if linkedin(url):
        return linkedin_job_key(p)
    q = parse_qs(p.query)
    if host == 'jobs.ashbyhq.com':
        return 'ashby:' + p.path.strip('/').lower()
    indeed = indeed_number(host, q)
    if indeed:
        return 'www.indeed.com:jobid:' + indeed
    number = None if host in OTHER_ATS else greenhouse_number(p, host, q)
    if number:
        return 'gh:' + number
    for param in ('gh_jid', 'jobId', 'job_id', 'requisitionId'):
        if q.get(param):
            return host + ':' + param.lower() + ':' + q[param][0]
    return host + p.path.rstrip('/')


def clean_url(url):
    """Same posting without '&' (the applier's shell rules refuse it). Unchanged if identity would change."""
    if '&' not in url:
        return url
    p = urlsplit(url.strip())
    q = parse_qs(p.query)
    indeed = indeed_number((p.hostname or '').lower(), q)
    if indeed:
        new = 'https://www.indeed.com/viewjob?jk=' + indeed
    elif 'greenhouse.io' in (p.hostname or '') and q.get('for') and q.get('token'):
        new = 'https://boards.greenhouse.io/' + q['for'][0] + '/jobs/' + q['token'][0]
    else:
        keep = next((n for n in ('gh_jid', 'jobId', 'job_id', 'requisitionId', 'currentJobId') if q.get(n)), None)
        if keep is None:
            pairs = [(n, v) for n, v in parse_qsl(p.query)
                     if not re.match(r'(?i)utm_|gh_src$|source$|src$|ref$|refid$|trk|tracking', n)]
            if len(pairs) > 1:
                return url
        else:
            pairs = [(keep, q[keep][0])]
        new = urlunsplit((p.scheme, p.netloc, p.path, urlencode(pairs), ''))
    return new if key(new) == key(url) else url


def indeed_number(host, query):
    """Indeed's job number (jk, or vjk on a search page), or None. Every Indeed job shares the path /viewjob."""
    if host == 'indeed.com' or host.endswith('.indeed.com'):
        for name in ('jk', 'vjk'):
            value = query.get(name, [''])[0].lower()
            if re.fullmatch(r'[0-9a-f]{8,32}', value):
                return value
    return None


# Sites that make every applicant create an account, which the applier may never do.
ACCOUNT_HOSTS = ('myworkdayjobs', 'icims', 'ultipro', 'ukg', 'oraclecloud', 'taleo', 'successfactors', 'brassring')


def needs_account(url):
    return any(part in ACCOUNT_HOSTS for part in (urlsplit(url).hostname or '').lower().split('.'))


# Written by close-batch. It must never match NOT_SENT: nobody knows whether the form was sent.
UNKNOWN_OUTCOME = 'outcome unknown: the batch ended while this attempt was still open; check for an employer receipt'

# One retry is allowed only when the saved evidence says nothing was sent AND the reason can have changed.
NOT_SENT = re.compile(r'skipped|no submission|not submitted|without submitting', re.I)
FIXABLE = re.compile(r'ungrounded|below-80k|sms-consent', re.I)
NOT_FIXABLE = re.compile(r'not held|captcha|turnstile|proficiency', re.I)


def same_title(value):
    return re.sub(r'[^a-z0-9]+', ' ', re.sub(r'\band\b|&', ' ', (value or '').casefold())).strip()


def same_company(a, b):
    """'Acme Space' and the board name 'acmespace' are one employer."""
    a, b = (re.sub(r'[^a-z0-9]', '', (x or '').casefold()) for x in (a, b))
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a))))


def linkedin(url):
    host = (urlsplit(url).hostname or '').lower()
    return host == 'linkedin.com' or host.endswith('.linkedin.com')


def linkedin_job_key(parsed):
    """Return the posting identity, or None for missing/conflicting job IDs."""
    path = parsed.path.rstrip('/')
    parts = path.split('/')
    ids = []
    if path == '/jobs/view':
        pass
    elif (len(parts) in (4, 5) and parts[:3] == ['', 'jobs', 'view']
          and (len(parts) == 4 or (parts[3].isdigit() and not parts[4].isdigit()))):
        match = re.search(r'(?:^|-)(\d+)$', parts[3])
        if match:
            ids.append(match[1])
        elif not parse_qs(parsed.query, keep_blank_values=True).get('currentJobId'):
            return None
    elif path not in ('/jobs/search', '/jobs/collections') and not path.startswith('/jobs/collections/'):
        return None
    query_ids = parse_qs(parsed.query, keep_blank_values=True).get('currentJobId', [])
    if any(not re.fullmatch(r'\d+', value) for value in query_ids):
        return None
    ids.extend(query_ids)
    return 'linkedin:job:' + ids[0] if ids and len(set(ids)) == 1 else None


def attempt_key(row):
    """Read old SQLite rows with the current LinkedIn and Greenhouse identity rules."""
    url = row['url'] or ''
    current = key(url)
    return current if linkedin(url) or (current or '').startswith('gh:') else row['job_key']


def company_names(company, url):
    """Comparable names for an employer: the given name, the Greenhouse board and the site's own domain."""
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    words = [w for w in re.findall(r'\w+', (company or '').casefold())
             if w not in ('inc', 'llc', 'ltd', 'corp', 'corporation', 'co', 'company', 'the')]
    names = {''.join(words)}
    if host.endswith('greenhouse.io'):
        board = re.search(r'/([^/]+)/jobs/\d', parts.path)
        names.add(board[1].lower() if board else parse_qs(parts.query).get('for', [''])[0].lower())
    elif host.count('.'):
        names.add(host.split('.')[-2])
    return names - {''}


def known_numbers(records):
    """{(employer name, job number)} for every (company, url) whose link shows a Greenhouse number."""
    return {(name, k[3:]) for company, url in records for k in [key(url) or ''] if k.startswith('gh:')
            for name in company_names(company, url)}


def identity(url, company, known, stored=None):
    """key(), plus: a plain employer link is the Greenhouse posting whose number is in its path."""
    k = stored or key(url)
    parts = urlsplit(url)
    if k is None or k.startswith(('gh:', 'linkedin:')) or (parts.hostname or '').lower() in OTHER_ATS:
        return k
    names = company_names(company, url)
    for number in re.findall(r'(?<!\d)\d{6,}(?!\d)', parts.path):
        if any((name, number) in known for name in names):
            return 'gh:' + number
    return k


def linkedin_allowed(policy):
    """Fail closed unless all LinkedIn policy controls are present and valid.

    Exactly one mode must be on. easy-apply-only: the applier submits LinkedIn Easy Apply forms.
    skip-easy-apply (the candidate, 2026-11-20): Easy Apply is left to him, and for LinkedIn postings that
    link out the applier applies on the employer's own site. The reservation still uses the LinkedIn
    job URL, so the LinkedIn daily limit and spacing below apply either way."""
    if not isinstance(policy, dict):
        return False
    limit = policy.get('linkedin_daily_limit')
    interval = policy.get('linkedin_min_submit_interval_seconds')
    easy_only = policy.get('linkedin_easy_apply_only') is True
    skip_easy = policy.get('linkedin_skip_easy_apply') is True
    return (policy.get('linkedin_enabled') is True
            and easy_only != skip_easy
            and type(limit) is int and limit > 0
            and type(interval) is int and interval > 0)


def ledger_records(path, include_linkedin=False):
    if not Path(path).exists():
        return []
    rows = []
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        c = [x.strip() for x in line.strip().strip('|').split('|')]
        if len(c) < 7 or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', c[0]):
            continue
        status = c[4].lower()
        if not re.search(r'\b(applied|submitted)\b', status) or 'confirmed' not in status:
            continue
        if any(w in status for w in ('not-confirmed','unconfirmed','not-submitted','uncertain')):
            continue
        match = re.search(r'https?://[^\s|)>]+', c[6])
        if not match:
            continue
        url = match[0]
        is_linkedin = linkedin(url) or ('linkedin' in c[3].lower() and 'external' not in c[3].lower())
        if is_linkedin and not include_linkedin:
            continue
        job_key = key(url)
        if job_key is None:
            continue
        rows.append({'day':c[0], 'company':c[1].casefold(), 'key':job_key, 'linkedin':is_linkedin, 'url':url})
    return rows


def unresolved_keys(path, include_linkedin=False):
    return {key(url) for _, url in unresolved_records(path, include_linkedin)}


def unresolved_records(path, include_linkedin=False):
    """(company, url) of every ledger line whose outcome was never settled."""
    if not Path(path).exists():return []
    result=[]
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        c=[x.strip() for x in line.strip().strip('|').split('|')]
        if len(c)<7 or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',c[0]):continue
        s=c[4].lower()
        if s=='attempting' or 'unconfirmed' in s or 'no confirmation' in s or ('filled-not-submitted' in s and 'submit attempts' in s):
            m=re.search(r'https?://[^\s|)>]+',c[6])
            if m and (include_linkedin or not linkedin(m[0])):
                if key(m[0]) is not None:result.append((c[1],m[0]))
    return result


ANSWER_SOURCES = ('profile', 'resume', 'policy', 'answer_bank', 'stock')
# An open question on one of these topics blocks every wording of it.
TOPICS = {
    'non-compete': r'non-?\s?compete|non-?\s?solicit|restrictive covenant|post-?employment restriction|employment (agreement|restriction)',
    'notice period': r'notice period|(days?|weeks?|much|amount) (of )?notice|notice .{0,40}(employer|provide)',
    'start date': r'start date|(when|how soon|earliest|date).{0,80}\bstart(ing)?\b|availab\w* to start',
    'travel': r'\btravel',
    'citizenship': r'\bcitizen|permanent resident|green card|nationality',
}


def topics(question):
    text = ' '.join(str(question).split())
    return {name for name, pattern in TOPICS.items() if re.search(pattern, text, re.I)}


def read_answers(path):
    """The --answers file: a JSON list saved under applications/."""
    path = Path(path).resolve()
    if not path.is_relative_to(APPS.resolve()):
        raise ValueError('the --answers file must be under ' + str(APPS))
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('cannot read the --answers file as JSON (' + type(exc).__name__ + ')') from exc


class Guard:
    def __init__(self, db=None, ledger=None, policy=None, now=None):
        self.policy = policy if policy is not None else json.loads(POLICY.read_text())
        self.fixed_now = now
        self.now = time.time() if now is None else now
        self.day = dt.datetime.fromtimestamp(self.now, ZoneInfo(self.policy['timezone'])).date().isoformat()
        self.ledger = Path(ledger or APPS / '_run_log.md')
        path = Path(db or APPS / '_external_applications.sqlite3')
        path.parent.mkdir(parents=True, exist_ok=True)
        self.root = path.parent               # the question list and answer bank live beside this database
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS attempts (
            job_key TEXT PRIMARY KEY, url TEXT, company TEXT, title TEXT,
            batch TEXT, day TEXT, state TEXT, started REAL, confirmed REAL,
            evidence TEXT, proof TEXT);
            CREATE TABLE IF NOT EXISTS blocks (host TEXT PRIMARY KEY, until REAL, reason TEXT);
            CREATE TABLE IF NOT EXISTS retries (job_key TEXT PRIMARY KEY, at REAL, old_batch TEXT, old_day TEXT, old_evidence TEXT);
            CREATE TABLE IF NOT EXISTS skips (job_key TEXT PRIMARY KEY, url TEXT, company TEXT, title TEXT,
            batch TEXT, at REAL, reason TEXT);
            CREATE TABLE IF NOT EXISTS fits (job_key TEXT PRIMARY KEY, url TEXT, company TEXT, title TEXT,
            batch TEXT, at REAL, verdict TEXT, score INTEGER, detail TEXT);''')
        self._scan = None

    def identities(self, url='', company=''):
        """Return (identity of url, [(identity, attempt row)], ledger records, unresolved ledger identities)."""
        rows = self.db.execute('SELECT * FROM attempts').fetchall()
        include = linkedin_allowed(self.policy)
        legacy, unresolved = ledger_records(self.ledger, include), unresolved_records(self.ledger, include)
        raw = key(url) if url else None
        if raw and not company:              # finish() and retry_row() may be called with only the URL
            company = next((r['company'] for r in rows if key(r['url'] or '') == raw), '')
        known = known_numbers([(r['company'], r['url'] or '') for r in rows]
                              + [(r['company'], r['url']) for r in legacy] + unresolved + [(company, url)])
        attempts = [(identity(r['url'] or '', r['company'], known, attempt_key(r) or r['job_key']), r) for r in rows]
        for r in legacy:
            r['key'] = identity(r['url'], r['company'], known)
        return (identity(url, company, known) if raw else None, attempts, legacy,
                {identity(u, c, known) for c, u in unresolved})

    def retry_row(self, url, company=''):
        """The one old attempt that may be tried again, or None."""
        k, attempts, _, _ = self.identities(url, company)
        rows = [r for i, r in attempts if i == k] if k else []
        if len(rows) != 1 or rows[0]['state'] != 'unconfirmed':
            return None
        row = rows[0]
        evidence = row['evidence'] or ''
        if not (NOT_SENT.search(evidence) and FIXABLE.search(evidence)) or NOT_FIXABLE.search(evidence):
            return None
        if self.db.execute('SELECT 1 FROM retries WHERE job_key=?', (row['job_key'],)).fetchone():
            return None
        for other in self.db.execute("SELECT title FROM attempts WHERE company=? AND state IN ('confirmed','pending')", (row['company'],)):
            if same_title(other['title']) == same_title(row['title']):
                return None               # already applied through another link
        return row

    def fit_verdict(self, url):
        """('apply'|'ask'|'skip'|None, reason) from the last scan, else from a posting judged with the fit action."""
        k = key(url)
        if self._scan is None:
            try:
                jobs = json.loads((self.root / '_scan_results_latest.json').read_text(encoding='utf-8')).get('jobs', [])
            except (OSError, ValueError):
                jobs = []
            self._scan = {key(j['url']): j['fit'] for j in jobs if j.get('url') and j.get('fit')}
        found = self._scan.get(k)
        if found is None:
            row = self.db.execute('SELECT verdict, detail FROM fits WHERE job_key=? AND at>?', (k, self.now - 7 * 86400)).fetchone()
            return (row['verdict'], row['detail']) if row else (None, '')
        return found['verdict'], '; '.join(found.get('ask' if found['verdict'] == 'ask' else 'against') or [])

    def judge(self, url, company, title, location, posting, batch):
        """Score a posting that is not in the scan (LinkedIn, or an employer page found by hand) with the same rules."""
        import best_fit
        import scan_portals as sp
        places = sp.load_config()['location']
        job = {'url': url, 'company': company, 'title': title, 'location': location, 'desc': posting}
        job['workplace'], job['local_tier'] = sp.classify_workplace(
            job, {k: [s.lower() for s in places.get(k, [])] for k in ('local_cities', 'local_borderline')})
        grade, _, _, reasons = sp.grade_job(job, sp.load_config()['scoring'])     # also finds lanes, years and pay
        fit = best_fit.assess(job)
        if job['workplace'] != 'remote' and not job['local_tier'] and fit['verdict'] != 'skip':
            fit['verdict'], fit['against'] = 'skip', ['not remote and not near home']
        if fit['verdict'] != 'skip':        # the scanner's own hard drops: excluded employers, clearance, pay floor
            if grade == 'F':
                fit['verdict'], fit['against'] = 'skip', reasons
        if fit['verdict'] in ('apply', 'stretch') and self.policy.get('form_check'):
            import form_check
            store = form_check.load()
            only_he = form_check.check(job, store)
            form_check.save(store)
            if only_he:
                fit['verdict'], fit['against'] = 'skip', ['only the candidate can finish this form: ' + only_he[0]]
        detail = '; '.join(fit['ask'] if fit['verdict'] == 'ask' else fit['against'])
        self.db.execute('INSERT OR REPLACE INTO fits VALUES (?,?,?,?,?,?,?,?,?)',
                        (key(url), url, company.casefold(), title, batch, self.now, fit['verdict'], fit['score'], detail))
        return fit

    def applied_before(self, url, company, title):
        """True when the same title at the same employer already went out in the last 120 days, through any link."""
        k = key(url)
        rows = self.db.execute("SELECT job_key, company, title FROM attempts WHERE state IN ('confirmed','pending') AND started>?", (self.now - 120 * 86400,))
        return any(r['job_key'] != k and same_title(r['title']) == same_title(title) and same_company(r['company'], company) for r in rows)

    def stretch_left(self):
        """How many more stretch jobs may go out today."""
        import best_fit
        allowed = int((best_fit.load_profile().get('stretch') or {}).get('per_day') or 0)
        used = self.db.execute("SELECT count(*) FROM attempts a JOIN fits f ON f.job_key=a.job_key WHERE a.day=? AND f.verdict='stretch'", (self.day,)).fetchone()[0]
        return allowed - used

    def fit_stop(self, url):
        """'' when this job may be applied to, else the STOP line."""
        only = {key(u) for u in os.environ.get('JOBHUNT_ONLY_URLS', '').split() if u}
        if only and key(url) not in only:
            return 'STOP: this run is limited to the jobs the candidate chose; go to the next job'
        if not self.policy.get('best_fit_required'):
            return ''
        verdict, reason = self.fit_verdict(url)
        if verdict in ('apply', 'stretch') and self.policy.get('form_check'):
            import form_check
            for held, row in form_check.load().items():
                if row.get('reasons') and key(held) == key(url):
                    return 'STOP: only the candidate can finish this form: ' + row['reasons'][0]
        if verdict == 'apply':
            return ''
        if verdict == 'stretch':
            k = key(url)
            row = self.db.execute('SELECT 1 FROM attempts WHERE job_key=? AND day=?', (k, self.day)).fetchone()
            if row is None and self.stretch_left() <= 0:
                return 'STOP: today\'s stretch jobs are used up; go to the next job'
            self.db.execute('INSERT OR REPLACE INTO fits VALUES (?,?,?,?,?,?,?,?,?)', (k, url, '', '', '', self.now, 'stretch', 0, reason))
            return ''
        if verdict is None:
            return 'STOP: not judged yet; run the fit action with the full posting text, or go to the next job'
        return ('STOP: needs the candidate\'s yes first: ' if verdict == 'ask' else 'STOP: not a best-fit job: ') + (reason or 'low score')

    def refresh(self):
        self.now = time.time() if self.fixed_now is None else self.fixed_now
        self.day = dt.datetime.fromtimestamp(self.now, ZoneInfo(self.policy['timezone'])).date().isoformat()

    def status(self, batch=None):
        self.refresh()
        _, attempts, legacy, _ = self.identities()
        today = [(i, r) for i, r in attempts if r['day'] == self.day]
        confirmed = {r['key'] for r in legacy if r['day'] == self.day}
        confirmed.update(i for i, r in today if r['state'] == 'confirmed')
        pending = {i for i, r in today if r['state'] == 'pending'}
        batch_count, batch_pending = (len({i for i, r in today if batch and r['batch'] == batch and r['state'] == state})
                                      for state in ('confirmed', 'pending'))
        return {'date':self.day, 'confirmed':len(confirmed), 'pending':len(pending),
                'target':self.policy['daily_target'], 'remaining':max(0,self.policy['daily_target']-len(confirmed)),
                'batch_confirmed':batch_count, 'batch_pending':batch_pending, 'batch_target':self.policy['batch_target']}

    def check(self, url, company, batch):
        self.refresh()
        is_linkedin = linkedin(url)
        if is_linkedin and not linkedin_allowed(self.policy):
            return 'STOP: LinkedIn disabled by user'
        if urlsplit(url).scheme != 'https' or not company.strip():
            return 'STOP: valid HTTPS employer URL and company required'
        if needs_account(url):
            return 'STOP: skipped: needs_account (' + urlsplit(url).hostname + ' requires an account); go to the next job'
        if is_linkedin and key(url) is None:
            return 'STOP: LinkedIn URL requires one unambiguous job ID'
        k, attempts, legacy, unresolved = self.identities(url, company)
        existing = any(i == k for i, _ in attempts) and self.retry_row(url, company) is None
        if any(r['key'] == k for r in legacy) or k in unresolved or existing:
            return 'STOP: existing application or unresolved attempt; inspect evidence before any manual retry'
        not_fit = self.fit_stop(url)
        if not_fit:
            return not_fit
        status = self.status(batch)
        if status['confirmed'] + status['pending'] >= status['target']:
            return 'STOP: daily target reached or reserved'
        if status['batch_confirmed'] + status['batch_pending'] >= status['batch_target']:
            return 'STOP: batch target reached'
        if is_linkedin:
            confirmed_linkedin = {r['key'] for r in legacy if r['day'] == self.day and r['linkedin']}
            linkedin_attempts = [r for _, r in attempts if linkedin(r['url'])]
            confirmed_linkedin.update(attempt_key(r) or r['job_key'] for r in linkedin_attempts
                                      if r['state'] == 'confirmed' and r['day'] == self.day)
            pending_linkedin = {attempt_key(r) or r['job_key'] for r in linkedin_attempts
                                if r['state'] == 'pending' and r['day'] == self.day}
            if len(confirmed_linkedin | pending_linkedin) >= self.policy['linkedin_daily_limit']:
                return 'STOP: LinkedIn daily limit reached or reserved'
            last_linkedin = max((r['started'] for r in linkedin_attempts), default=None)
            if last_linkedin is not None and last_linkedin + self.policy['linkedin_min_submit_interval_seconds'] > self.now:
                return 'STOP: LinkedIn minimum submission interval not elapsed'
        host = urlsplit(url).hostname
        block = self.db.execute('SELECT until,reason FROM blocks WHERE host=?',(host,)).fetchone()
        if block and block['until'] > self.now:
            return 'STOP: source cooldown: ' + block['reason']
        company = company.casefold()
        daily = {r['key'] for r in legacy if r['day']==self.day and r['company']==company}
        daily.update(i for i, r in attempts if r['company'] == company and r['day'] == self.day
                     and r['state'] in ('pending', 'confirmed'))
        if len(daily) >= self.policy['per_employer_daily_limit']:
            return 'STOP: employer daily limit'
        last = self.db.execute('SELECT max(started) FROM attempts').fetchone()[0]
        wait = int(last + self.policy['min_submit_interval_seconds'] - self.now + 0.999) if last else 0
        if wait > 0:
            return f'WAIT:{wait}: submission spacing'
        return 'GO'

    def check_answers(self, answers, contact_only=False):
        """Return '' when every answer has a source that holds up, else one line saying what to fix."""
        import answer_bank, questions_db, stock_answers
        if contact_only:
            return 'STOP: use either --answers or --contact-only, not both' if answers else ''
        if not answers:
            return ('STOP: no answers given; pass --answers <json file under applications/>, or --contact-only '
                    'if the form asks only for contact details and the resume')
        if not isinstance(answers, list):
            return 'STOP: answers must be a JSON list of {question, answer, source}'
        same = lambda a, b: ' '.join(str(a).split()).casefold() == ' '.join(str(b).split()).casefold()
        waiting = questions_db.unanswered(self.root)
        for n, item in enumerate(answers, 1):
            question, reply, source = ((item.get(f) if isinstance(item, dict) else None) for f in ('question', 'answer', 'source'))
            if not isinstance(question, str) or not question.strip() or reply is None or not str(reply).strip():
                return f'STOP: answer {n} needs both a question and an answer'
            label = '"' + ' '.join(question.split())[:120] + '"'
            if source not in ANSWER_SOURCES:
                return f'STOP: {label} has no valid source; use one of ' + ', '.join(ANSWER_SOURCES) + ', or run ask_habib.py and skip this job'
            verified = False
            if source in ('answer_bank', 'stock'):
                if source == 'answer_bank':
                    saved = (answer_bank.resolve(self.root, question) or {}).get('answer')
                else:
                    saved = stock_answers.answer(question, dt.date.fromisoformat(self.day))
                if not saved:
                    return f'STOP: {source} has no answer for {label}; use the exact form wording or the true source'
                declined = saved == stock_answers.DECLINE and re.search(
                    r"declin|prefer not|(don.?t|do not) (wish|want)|choose not", str(reply), re.I)
                if not same(reply, saved) and not declined:
                    return f'STOP: {label} differs from {source}; put exactly this in the answers file: ' + ' '.join(saved.split())
                verified = True
            if verified:
                continue                      # the candidate's own answer for this exact question settles it
            for row in waiting:
                shared = topics(question) & topics(row['question'])
                if answer_bank.question_id(row['question']) == answer_bank.question_id(question) or shared:
                    about = f' ({", ".join(sorted(shared))})' if shared else ''
                    return f'STOP: {label} is still waiting for the candidate as Q{row["id"]}{about}; use a stock or answer_bank answer if one exists, else skip this job'
        return ''

    def reserve(self, url, company, title, batch, answers=None, contact_only=False):
        """answers: list of {question, answer, source}. contact_only: the form asks nothing beyond contact and resume."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            answer = self.check(url, company, batch)
            if answer == 'GO' and self.applied_before(url, company, title):
                answer = 'STOP: already applied to this title at this employer through another link'
            if needs_account(url) and 'needs_account' in answer:
                self.db.execute('INSERT OR IGNORE INTO skips VALUES (?,?,?,?,?,?,?)',
                    (key(url), url, company.casefold(), title, batch, self.now, 'skipped: needs_account'))
            if answer == 'GO':
                answer = self.check_answers(answers, contact_only) or 'GO'
            old = self.retry_row(url, company) if answer == 'GO' else None
            if old is not None:
                self.db.execute('INSERT INTO retries VALUES (?,?,?,?,?)', (old['job_key'], self.now, old['batch'], old['day'], old['evidence']))
                self.db.execute("UPDATE attempts SET batch=?,day=?,state='pending',started=?,evidence=NULL WHERE job_key=?",
                    (batch, self.day, self.now, old['job_key']))
            elif answer == 'GO':
                self.db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (self.identities(url, company)[0],url,company.casefold(),title,batch,self.day,'pending',self.now,None,None,None))
            self.db.execute('COMMIT')
            return answer
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def finish(self, url, confirmed=False, evidence='', proof=''):
        self.refresh()
        if confirmed and (not evidence or not Path(proof).is_file() or Path(proof).stat().st_size == 0):
            raise ValueError('Confirmed applications require observed confirmation URL/text and a saved evidence file')
        k, attempts, _, _ = self.identities(url)
        matches = [r['job_key'] for i, r in attempts if r['state'] == 'pending' and i == k]
        if len(matches) != 1 or k is None:
            raise ValueError('Exactly one pending reservation is required')
        changed = self.db.execute("UPDATE attempts SET state=?,confirmed=?,evidence=?,proof=? WHERE job_key=? AND state='pending'",
            ('confirmed' if confirmed else 'unconfirmed',self.now if confirmed else None,evidence.strip() or 'no reason recorded',proof,matches[0])).rowcount
        if changed != 1:
            raise ValueError('Exactly one pending reservation is required')

    def close_batch(self, batch):
        """Settle a finished batch: its leftover pending rows become unconfirmed. Returns how many."""
        if not batch:
            raise ValueError('close-batch requires --batch')
        return self.db.execute("UPDATE attempts SET state='unconfirmed',evidence=? WHERE state='pending' AND batch=?",
                               (UNKNOWN_OUTCOME, batch)).rowcount

    def resume_email_verification(self, url, company, code_file):
        from email_verification import matching_code
        self.refresh()
        item = matching_code(code_file, company, now=self.now)
        if not item or not item.get('gmail_message_id'):
            return 'STOP: matching recent application email code required'
        self.db.execute('CREATE TABLE IF NOT EXISTS email_resumes (job_key TEXT PRIMARY KEY, message_id TEXT, started REAL)')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            k, attempts, _, _ = self.identities(url, company)
            rows = [r for i, r in attempts if k and i == k]
            row = rows[0] if len(rows) == 1 else None
            if not row or row['state'] != 'unconfirmed' or row['company'] != company.casefold():
                answer = 'STOP: exactly one matching unconfirmed attempt required'
            elif self.db.execute('SELECT 1 FROM email_resumes WHERE job_key=?',(row['job_key'],)).fetchone():
                answer = 'STOP: email verification continuation already attempted'
            elif self.status()['confirmed'] + self.status()['pending'] >= self.policy['daily_target']:
                answer = 'STOP: daily target reached or reserved'
            else:
                self.db.execute('INSERT INTO email_resumes VALUES (?,?,?)',(row['job_key'],item['gmail_message_id'],self.now))
                self.db.execute("UPDATE attempts SET state='pending',evidence='Continuing same application after matching email verification request' WHERE job_key=?",(row['job_key'],))
                answer = 'GO'
            self.db.execute('COMMIT')
            return answer
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def block(self, url, seconds=3600, reason='site challenge or rate limit'):
        self.refresh()
        host = urlsplit(url).hostname
        self.db.execute('INSERT INTO blocks VALUES (?,?,?) ON CONFLICT(host) DO UPDATE SET until=max(until,excluded.until),reason=excluded.reason',
            (host,self.now+max(3600,seconds),reason))


def validate_personal_answers(cfg, policy):
    confirmed = policy.get('confirmed_personal_answers', {})
    sensitive = {
        'essential_functions': r'essential functions',
        'employment_restrictions': r'employment agreements|post.employment restrictions|non.compete',
        'start_date': r'when.*start|earliest.*start|start date',
        'notice_period': r'notice period',
    }
    for q in cfg.get('unmapped_required', []):
        for name, pattern in sensitive.items():
            if re.search(pattern, q.get('label',''), re.I) and name not in confirmed:
                return 'User answer needed: ' + q['label']
    return ''


def validate_review(review, policy):
    if not review.get('fit_reviewed') or not review.get('schedule_notes'):
        return 'Missing qualification and schedule review'
    if review.get('schedule_conflict') is not False:
        return 'Schedule must fit Monday-Friday 09:00-17:00 Pacific (evenings and weekends only in the IT and security lanes)'
    late = review.get('evenings_weekends')
    if late is None and re.search(r'evening|weekend|saturday|sunday', str(review['schedule_notes']), re.I):
        return 'Set review.evenings_weekends to true or false: does the job require evenings or weekends?'
    if late not in (None, False):
        lanes = policy.get('evening_weekend_lanes') or []
        if late is not True or review.get('lane') not in lanes:
            return 'Evenings and weekends are allowed only when review.lane is one of: ' + ', '.join(lanes)
    wp = review.get('workplace')
    if wp == 'remote':
        return '' if review.get('ca_eligible') is True else 'Remote role must accept California residents'
    if wp in ('onsite','hybrid'):
        miles = review.get('distance_miles')
        if isinstance(miles,(int,float)) and not isinstance(miles,bool) and 0 <= miles <= policy['max_commute_miles'] and review.get('distance_evidence'):
            return ''
        return 'Verify worksite within the allowed commute distance and save distance evidence'
    return 'Workplace must be reviewed'


def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['status','check','fit','reserve','finish','block','close-batch'])
    p.add_argument('--url',default='');p.add_argument('--company',default='');p.add_argument('--title',default='')
    p.add_argument('--batch')
    p.add_argument('--confirmed',action='store_true');p.add_argument('--evidence',default='');p.add_argument('--proof',default='')
    p.add_argument('--seconds',type=int,default=3600)
    p.add_argument('--answers',default='',help='reserve: JSON list of {question, answer, source} under applications/')
    p.add_argument('--contact-only',action='store_true',help='reserve: the form asks only for contact details and the resume')
    p.add_argument('--location',default='',help='fit: the location exactly as the posting shows it')
    p.add_argument('--posting',default='',help='fit: text file under applications/ with the full posting text')
    args=p.parse_args()
    if args.action=='fit' and not (args.url and args.company and args.title and args.posting):p.error('fit requires --url, --company, --title, --location and --posting')
    if args.action=='close-batch' and not args.batch:p.error('close-batch requires --batch <id>')
    if args.action=='finish' and not args.confirmed and not args.evidence.strip():
        p.error('finish without --confirmed requires --evidence "<why it was not confirmed>"')
    args.batch=args.batch or os.environ.get('JOBHUNT_BATCH_ID','manual');g=Guard()
    if args.action=='close-batch':print(json.dumps({'batch':args.batch,'closed':g.close_batch(args.batch)}));return 0
    if args.action=='status':print(json.dumps(g.status(args.batch),indent=2));return 0
    if args.action=='fit':
        path=Path(args.posting).resolve()
        if not path.is_relative_to(APPS.resolve()) or not path.is_file():print('STOP: the --posting file must be under '+str(APPS));return 2
        fit=g.judge(args.url,args.company,args.title,args.location,path.read_text(encoding='utf-8'),args.batch)
        print(fit['verdict'].upper(),fit['score'],'; '.join(fit['ask'] if fit['verdict']=='ask' else fit['against'] or fit['why']));return 0 if fit['verdict'] in ('apply','stretch') else 2
    if args.action in ('check','reserve'):
        if args.action=='check':value=g.check(args.url,args.company,args.batch)
        else:
            try:value=g.reserve(args.url,args.company,args.title,args.batch,read_answers(args.answers) if args.answers else None,args.contact_only)
            except ValueError as exc:value='STOP: '+str(exc)
        print(value);return 0 if value=='GO' else 2
    if args.action=='finish':g.finish(args.url,args.confirmed,args.evidence,args.proof)
    if args.action=='block':g.block(args.url,args.seconds,args.evidence or 'site challenge/rate limit')
    print(json.dumps(g.status(args.batch)));return 0

if __name__=='__main__':raise SystemExit(main())
