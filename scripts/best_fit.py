"""Decide which jobs are worth an application, and say why.

the candidate, 2026-12-23: "We need to figure out a way for it to only pick the best jobs. I want it to know
what's best for me." The scanner's letter grade only says a posting is in a target lane. This module
compares the whole posting with fit_profile.json (his rules, his skills, what he has not done) and returns:

  apply  every rule passes and the score reaches profile["apply_score"]
  stretch  every required item is met but the score is under the pass mark (two a day at most)
  ask    good score, but one thing needs his own yes (a little travel, a contract, rare on-call)
  skip   a rule is broken, or the score is too low

external_batch.py queues only "apply" jobs and external_guard.py refuses to reserve anything else.
No networking and no form submission here.

  python3 best_fit.py            the current shortlist, from the last scan
  python3 best_fit.py --all      include the skipped jobs and the reason for each
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

import scan_portals as sp

HERE = Path(__file__).resolve().parent
PROFILE = HERE / 'fit_profile.json'
APPS = Path(os.environ.get('JOBHUNT_APPLICATIONS', str(HERE.parent / 'applications')))
VERDICTS = ('apply', 'stretch', 'ask', 'skip')

_SENTENCE = r'[^\n.;•]'
_HARMLESS_TRAVEL = re.compile(r'travels\b|travel (?:with you|stipend|insurance|benefit|discount|perk|credit|industry|agenc|compan|expens|reimburs)|'
                              r'(?:\bno|without|not require|isn.t any) (?:\w+ )?travel|travel(?:ing)? (?:is )?not (?:required|expected)|business travel (?:and|accident)')
_TRAVEL = re.compile(r'\btravel(?:ing)?\b')
_TRAVEL_NEEDED = re.compile(r'\d{1,3}\s*%|requir|ability|able|willing|must|expect|occasional|frequent|extensive|up to|regular')
_ON_CALL = re.compile(r'\bon.?call\b|\bpager duty\b(?! experience)')
_NOT_ON_CALL = re.compile(r'\b(?:no|not|without|never)\b[^\n.;]{0,20}\bon.?call\b|on.?call (?:pay|doctor|physician)')
_OTHERS_ON_CALL = re.compile(r'\b(?:give|giving|help|helping|alert|alerting|page|paging|escalate to|hand off to)\s+(?:the |our )?on.?call (?:engineers|teams?)\b', re.I)
_NIGHTS = re.compile(r'\bovernights\b|\bovernight (?:shift|hours|coverage|work|schedule|position)|\bwork(?:ing)? (?:an? )?overnight\b|\bnight shifts?\b|\bgraveyard\b|(?:3rd|third) shift|(?:including|days?,|evenings?,?) (?:and )?nights\b|\bnights?,? (?:and |or )?weekends\b|'
                     r'\brotating (?:shifts?|schedules?)\b|(?:shift|schedule|rotation|work)' + _SENTENCE + r'{0,40}\b24\s?[/x]\s?7\b|'
                     r'\b24\s?[/x]\s?7\b' + _SENTENCE + r'{0,30}\b(?:shift|schedule|rotation|coverage)')
_NOT_NIGHTS = re.compile(r'\b(?:no|not|without)\b[^\n.;]{0,20}(?:overnight|night)')
_LIVE_IN = re.compile(r'\bmust (?:currently )?(?:live|reside|be (?:local|located|based))\s*(?:local(?:ly)?\s*)?(?:to|in|near|within|around)\s+(' + _SENTENCE + r'{2,70})')
_OFFICE_DAYS = re.compile(_SENTENCE + r'{0,60}(?:\bon-?site\b|\bin[- ](?:the |our )?office\b|\bhybrid\b)' + _SENTENCE + r'{0,40}\bdays?\b' + _SENTENCE + r'{0,70}|'
                          + _SENTENCE + r'{0,60}\bdays?\b' + _SENTENCE + r'{0,30}(?:\bon-?site\b|\bin[- ](?:the |our )?office\b)' + _SENTENCE + r'{0,70}')
_WIDE_AREA = re.compile(r'united states|\bu\.?s\.?a?\b|california|\bca\b|pacific|west coast|north america|americas|regions? that|time.?zone|'
                        r'country|anywhere|commut')
_STATE_LIST = re.compile(r'(?:following|these|listed|approved|eligible) (?:u\.?s\.? )?states?\b(?! of)([^\n]{0,500})')
_TITLE_PLACE = re.compile(r'[-–—,(|]\s*[A-Z][A-Za-z.]+(?: [A-Z][A-Za-z.]+)*,\s*([A-Z]{2})\b')
_TEMPORARY = re.compile(r'\btemporary (?:role|position|assignment|job|employee|opportunity|contract)|\btemp[- ]to[- ](?:hire|perm)|\bcontract[- ]to[- ]hire\b|\bfixed[- ]term\b|'
                        r'\b(?:\d{1,2}|three|six|nine|twelve)[- ]months? (?:contract|assignment|engagement|term)\b|\bcontract (?:role|position|assignment|opportunity|duration|length)\b|'
                        r'\bseasonal (?:role|position)|\bthis is a (?:temporary|contract|part[- ]time)\b')
_NOT_EMPLOYEE = re.compile(r'\b1099\b|\bcommission[- ]only\b|\bindependent contractor (?:role|position|agreement)')
_PUBLIC_TRUST = re.compile(r'\bpublic trust\b')
_SENIOR_WORDS = re.compile(r'\b(?:deep (?:expertise|experience|knowledge|understanding)|extensive (?:experience|knowledge)|expert[- ]level|'
                           r'proven track record|strong track record|subject matter expert|(?:lead|mentor)(?:ing)? (?:a team|engineers|junior))\b')
_ENTRY_WORDS = re.compile(r'\b(?:entry[- ]level|new grads?|recent graduates?|early[- ]career|junior|no (?:prior )?experience (?:required|necessary)|0\s*(?:-|–|to)\s*2 years)\b')

# 2026-12-24 ("do all"): security operations centers and camera or alarm systems, where security officer work counts
_PHYSICAL_TITLE = re.compile(r'\bgsoc\b|\bsecurity operations cent(?:er|re)\b|\b(?:corporate|physical|protective) (?:security|intelligence)\b|'
                             r'\bsecurity (?:systems?|technology) (?:analyst|specialist|technician|administrator|coordinator|support)\b|\baccess control\b|\bcctv\b', re.I)
_PHYSICAL_TEXT = re.compile(r'physical security|corporate security|access control|cctv|video surveillance|alarms?\b|executive protection|emergency management|security officers?')
_CLEARANCE = re.compile(r'\b(?:obtain|maintain|eligib\w+)\b[^\n.;]{0,60}\bclearance\b')
_REQUIRED_HEAD = re.compile(r"(?:^|\n)[^\w\n]*(?:(?:basic|minimum|required|key|job) )?(?:qualifications|requirements)\b[^\n.;\d]{0,45}(?=\n|:)|"
                            r"(?:^|\n)[^\w\n]*(?:about you|who you are|you have|what you.ll (?:bring|need)|must.haves?)[^\n.;\d]{0,45}(?=\n|:)")
_CHOICE = re.compile(r'\b(?:any|one or more|such as|including|like|or|either|e\.g|i\.e)\b')
_HIS_LANGUAGES = re.compile(r'\b(?:python|javascript|typescript)\b')
_WORKSITE = (r'(?:on-?site|in[- ](?:the |our )?office|office|headquarter\w*|\bhq|based|located|location|hybrid|commut\w*)[^\n.;]{0,60}\b(?:CITY)\b|'
             r'\b(?:CITY)\b[^\n.;]{0,25}\b(?:office|headquarters|hq|campus)')


# Good titles that the scanner has no lane tag for
_EXTRA_TITLE = re.compile(r'\bproduct support (?:specialist|representative|associate|analyst)\b|^\s*support specialist\b|\bcustomer onboarding specialist\b|'
                          r'\bimplementation specialist\b|\bai (?:software |automation |solutions )?(?:engineer|developer) i\b(?!i)|'
                          r'\bjunior (?:ai|implementation|automation|security|privacy)\b', re.I)
_NOT_EXTRA = re.compile(r'\b(?:billing|clinic\w*|sales|account|senior|sr|staff|lead|manager|ii|iii|contract|defense|cmmc)\b', re.I)
_MILITARY_ONLY = re.compile(r'(?:\bonly\b|\bmust\b|\bapproved\b)[^\n.]{0,80}\bskillbridge\b')


def extra_lane(title):
    return bool(TECH_SUPPORT_TITLE.search(title) or (_EXTRA_TITLE.search(title) and not _NOT_EXTRA.search(title)))


def far_office(job, text, profile):
    """The city when the real office is in far_places. "Los Angeles" alone can mean a far suburb."""
    far = profile.get('far_places') or []
    if job.get('workplace') == 'remote' or not far:
        return ''
    place = (job.get('location') or '').lower()
    near = [p for p in profile['local_places'] if p != 'los angeles']
    if _named(near, place):
        return ''
    named = _named(far, place + '\n' + job.get('title', '').lower())
    if named:
        return named[0]
    m = re.search(_WORKSITE.replace('CITY', '|'.join(far)), text)
    if not m or re.search(_WORKSITE.replace('CITY', '|'.join(near)), text):
        return ''
    return _named(far, m[0])[0]


def security_work(title, text):
    return bool(_PHYSICAL_TITLE.search(title)) and len(set(_PHYSICAL_TEXT.findall(text))) >= 2


def required_part(text):
    """The part of the posting under its own "required" heading, or '' when it has none."""
    head = _REQUIRED_HEAD.search(text)
    if not head:
        return ''
    after = [m.start() for m in sp._SECTION.finditer(text) if m.start() > head.end()]
    return text[head.end():after[0] if after else len(text)]


def optional_language(name, text, at):
    """"Python, Go, C++ or Rust" is a choice, not four demands."""
    if not name.startswith('Go, Java'):
        return False
    start = max(text.rfind(c, 0, at) for c in '\n.;•') + 1
    end = min([i for i in (text.find(c, at) for c in '\n;•') if i > 0] or [len(text)])
    line = text[start:end]
    return bool(_HIS_LANGUAGES.search(line) and _CHOICE.search(line))


def required_gaps(text, profile):
    """(tools he has, tools he lacks) among the REQUIRED items only."""
    part, found = required_part(text), ([], [])
    for i, table in enumerate((profile['skills_he_has'], profile['skills_he_lacks'])):
        for name, pattern in table.items():
            hits = [m.start() for m in re.finditer(r'(?<!\w)(?:' + pattern + r')(?!\w)', part)]
            if i:
                hits = [at for at in hits if not optional_language(name, part, at)]
            if hits:
                found[i].append(name)
    return found if len(part) >= 80 else ([], ['no list of required items'])


def load_profile(path=PROFILE):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _snippet(text, match):
    start = max(text.rfind(c, 0, match.start()) for c in '\n.;•') + 1
    return ' '.join(text[max(start, match.start() - 50):match.end() + 60].split('\n')[0].split())[:130]


def _named(words, text):
    return [w for w in words if re.search(r'(?<![\w])(?:' + w + r')(?![\w])', text)]


def travel(text, profile):
    """('skip'|'ask', reason) or None."""
    worst = None
    for m in _TRAVEL.finditer(text):
        a = max(text.rfind(c, 0, m.start()) for c in '\n.;•') + 1
        ends = [e for e in (text.find(c, m.end()) for c in '\n.;•') if e >= 0]
        line = text[a:min(ends or [len(text)])]
        if _HARMLESS_TRAVEL.search(line) or not _TRAVEL_NEEDED.search(line):
            continue
        near = text[max(a, m.start() - 70):m.end() + 70]
        share = [int(x) for x in re.findall(r'(\d{1,3})\s*%', near)]
        days = [int(x) for x in re.findall(r'(\d{1,3})\s*days?\b', near)]
        limit = profile['rules']['travel_percent_to_ask_about']
        heavy = re.search(r'frequent|extensive|heavy|regular(?:ly)? travel', near) or \
            (share and max(share) > limit) or (days and max(days) > limit)
        found = ('skip' if heavy else 'ask', 'travel: "' + _snippet(text, m) + '"')
        if worst is None or found[0] == 'skip':
            worst = found
        if heavy:
            break
    return worst


def rules(job, text, profile):
    """Return (reasons to skip, things that need his yes)."""
    stop, ask = [], []
    title = job.get('title', '')
    places = profile['local_places']
    r = profile['rules']
    found = travel(text, profile)
    if found:
        (stop if found[0] == 'skip' else ask).append(found[1])
    # 'give on-call engineers context' is about other people; blank it, same length, so snippets still line up
    m = _ON_CALL.search(_OTHERS_ON_CALL.sub(lambda x: ' ' * len(x.group(0)), text))
    if m and not r['on_call_ok'] and not _NOT_ON_CALL.search(text):
        rare = re.search(r'occasional|once a (?:quarter|year)|rare', text[max(0, m.start() - 80):m.end() + 80])
        (ask if rare else stop).append('on-call: "' + _snippet(text, m) + '"')
    m = _NIGHTS.search(text)
    if m and not r['nights_ok'] and not _NOT_NIGHTS.search(text):
        stop.append('night or rotating shifts: "' + _snippet(text, m) + '"')
    for m in _LIVE_IN.finditer(text):
        if not _WIDE_AREA.search(m[1]) and not _named(places, m[1]):
            stop.append('must live elsewhere: "' + _snippet(text, m) + '"')
            break
    if job.get('workplace') != 'onsite' and not job.get('is_local') and not job.get('local_tier'):
        for m in _OFFICE_DAYS.finditer(text):
            if re.search(r'\b(?:\d|one|two|three|four|five)\b[^\n.;]{0,12}\bdays?\b', m[0]) and not _named(places, m[0]) \
                    and not re.search(r'remote (?:employees|candidates|team)|optional|if you (?:live|are)|per year|a year|annual', m[0]):
                stop.append('office days in another city: "' + _snippet(text, m) + '"')
                break
        m = _TITLE_PLACE.search(title)
        if m and m[1] not in ('CA', 'US', 'IT', 'AI'):
            stop.append('the title names a place outside California')
    m = _STATE_LIST.search(text)
    if m and len(re.findall(r'\b(?:texas|florida|arizona|colorado|georgia|illinois|new york|ohio|virginia|utah|nevada|washington|north carolina)\b', m[1])) >= 2 \
            and not re.search(r'california|\bca\b', m[1]):
        stop.append('California is not on its list of states')
    m = _NOT_EMPLOYEE.search(text)
    if m:
        stop.append('not a regular employee job: "' + _snippet(text, m) + '"')
    m = _TEMPORARY.search(text) or re.search(r'\b(?:contract|temporary|part[- ]time)\b', title.lower())
    if m and not r['contract_ok']:
        ask.append('temporary or contract work')
    m = _CLEARANCE.search(text)
    if m:
        ask.append('needs a security clearance: "' + _snippet(text, m) + '"')
    far = far_office(job, text, profile)
    if far:
        stop.append('the office is in ' + far.title() + ', outside the commute distance')
    if _PUBLIC_TRUST.search(text):
        ask.append('needs a Public Trust background check')
    return stop, ask


TECH_SUPPORT_TITLE = re.compile(r'\b(?:customer |product |technical |application |platform )?support engineer\b'
                                r'|\bit (?:security|support) (?:specialist|analyst|technician)\b', re.I)


def lane_points(job, profile):
    title = job.get('title', '').lower()
    family = job.get('family') or sp.job_family(title)
    points = profile['lanes'].get(family, 0)
    if family == 'security-operations' and re.search(r'application security|product security|platform|cloud security|offensive|penetration|red team|software', title):
        points = profile['lanes']['specialist-engineering']
    elif family != 'it-support' and re.search(r'\bengineer\b', title):
        points -= profile['lanes']['engineer-title-minus']
    if family == 'other' and re.search(r'\b(?:junior|associate|entry|new grad)\b|\bi\b\s*$', title):
        points = profile['lanes']['junior-other']
    return family, max(0, points)


def experience_points(years, entry):
    points = {None: 14, 0: 25, 1: 25, 2: 12}.get(years, 0)
    return min(25, points + (6 if entry else 0))


def skill_points(text, profile):
    """25 points for the share of named tools he really has. Tools under "preferred" count a quarter."""
    sections = [(m.start(), bool(m.group('pref'))) for m in sp._SECTION.finditer(text)]
    have, lack, weight = [], [], {True: 0.0, False: 0.0}
    for owned, table in ((True, profile['skills_he_has']), (False, profile['skills_he_lacks'])):
        for name, pattern in table.items():
            hits = [m.start() for m in re.finditer(r'(?<!\w)(?:' + pattern + r')(?!\w)', text)]
            if not owned:
                hits = [at for at in hits if not optional_language(name, text, at)]
            if not hits:
                continue
            wanted = any(not sp._in_preferred(sections, at) for at in hits)
            weight[owned] += 1.0 if wanted else 0.25
            if wanted:
                (have if owned else lack).append(name)
    total = weight[True] + weight[False]
    return round(25 * (weight[True] + 1.5) / (total + 3.0), 1), have, lack


def assess(job, profile=None, desc=None):
    """Return {'verdict', 'score', 'why', 'against', 'ask', 'gaps'} for one posting. desc = the full posting text."""
    profile = profile or load_profile()
    text = (desc if desc is not None else job.get('desc') or '').lower().replace('’', "'")
    title = job.get('title', '')
    result = {'verdict': 'skip', 'score': 0, 'why': [], 'against': [], 'ask': [], 'gaps': []}
    if len(text) < 400:
        result['against'] = ['the posting text is missing or too short to judge']
        return result
    job_key = _key(job.get('url', ''))
    if job_key and job_key in {_key(u) for u in profile.get('he_said_no', [])}:
        result['against'] = ['he said no to this job']
        return result
    approved = bool(job_key) and job_key in {_key(u) for u in profile.get('he_said_yes', [])}
    stop, ask = rules(job, title.lower() + '.\n' + text, profile)
    # 2026-12-24: the scanner misses titles such as "Customer Support Engineer".
    if 'title_tracks' in job and not job['title_tracks'] and not extra_lane(title):
        stop.insert(0, 'not one of his target lanes')
    if re.search(r'experienced practitioner|(?:has|have|with|bring) (?:substantial|extensive|deep) experience', text, re.I):
        stop.append('wants an experienced specialist')
    if re.search(r'argentina|mexico(?! city, mo)|canada|india|emea|apac|latam|philippines', title.lower()) and not re.search(r'\bus\b|united states', title.lower()):
        stop.append('for people outside the United States')
    if 'skillbridge' in title.lower() or _MILITARY_ONLY.search(text):
        stop.append('only for people leaving the military (SkillBridge)')
    company = job.get('company', '').lower()
    if any(c.lower() in company for c in profile.get('avoid_companies', [])):
        stop.append('he does not want this company')
    if _named(profile.get('avoid_title_words', []), title.lower()):
        stop.append('he does not want this kind of title')

    family, lane = lane_points(job, profile)
    years = job['required_years'] if 'required_years' in job else sp.required_years(text)
    entry = bool(_ENTRY_WORDS.search(text) or _ENTRY_WORDS.search(title.lower()))
    if years is not None and years >= profile['rules']['too_many_years']:
        stop.append(f'asks for {years}+ years')
    exp = experience_points(years, entry)
    guarded = security_work(title, text)
    if guarded:
        lane = max(lane, profile['lanes']['security-systems'])
        if years == 2:                                   # time as a security officer counts here
            exp = max(exp, 20)
    skills, have, lack = skill_points(text, profile)
    local, remote = job.get('is_local') or job.get('local_tier'), job.get('workplace') == 'remote'
    place = 10 if local or remote else 3
    pay = job['pay_top'] if 'pay_top' in job else sp.parse_pay(text)
    good = profile['pay']['good_per_year']
    money = 5 if pay is None else 10 if pay >= good else 6
    senior = min(12, 4 * len(set(_SENIOR_WORDS.findall(text))))
    # High pay is not senior only when the posting lists what it requires and he has all of it.
    # Some postings state no years, but ask for things he has not done.
    have_req, lack_req = required_gaps(text, profile)
    if pay is not None and pay > profile['pay']['probably_senior_above'] and not entry and (senior or (years or 0) >= 2 or lack_req or not have_req):
        money = 0
        result['against'].append(f'pay up to ${int(pay):,} suggests a senior job')
    certs = _named(profile['his_certifications'], text)
    bonus = 5 if certs else 0
    score = max(0, min(100, round(lane + exp + skills + place + money + bonus - senior)))

    why = result['why']
    if lane >= 26:
        why.append('main target lane (' + family.replace('-', ' ') + ')')
    if years is not None and years <= 1:
        why.append(f'asks for only {years} year' + ('' if years == 1 else 's'))
    elif entry:
        why.append('entry-level wording')
    if have:
        why.append('uses what he knows: ' + ', '.join(have[:6]))
    if certs:
        why.append('names a certification he holds')
    if local:
        why.append('close to home')
    elif remote:
        why.append('remote')
    if pay is not None and pay >= good:
        why.append(f'pays up to ${int(pay):,}')
    if years == 2:
        result['against'].append('asks for 2 years; ' + profile['security_note' if guarded else 'experience_note'])
    if senior:
        result['against'].append('senior wording in the posting')
    result['gaps'] = lack[:10]
    result['score'] = score
    if stop:
        result['against'] = stop + result['against']
        return result
    if approved:
        why.insert(0, 'he said yes to this job')
        result['verdict'] = 'apply'
        return result
    result['ask'] = ask
    if score >= profile['apply_score']:
        result['verdict'] = 'ask' if ask else 'apply'
    else:
        result['against'].append(f'score {score} is under {profile["apply_score"]}')
        limits = profile.get('stretch') or {}
        if limits.get('per_day') and not ask and score >= limits['min_score'] and not senior and lane > profile['lanes']['other'] \
                and (years is None or years <= 1 or guarded) and have_req and not lack_req:
            result['verdict'] = 'stretch'
            why.append('meets every required item: ' + ', '.join(have_req[:6]))
    return result


def _key(url):
    if not url:
        return None
    from external_guard import key
    return key(url)


def shortlist(path=None):
    data = json.loads(Path(path or APPS / '_scan_results_latest.json').read_text(encoding='utf-8'))
    jobs = [j for j in data.get('jobs', []) if j.get('fit')]
    return data.get('scanned_at'), sorted(jobs, key=lambda j: (VERDICTS.index(j['fit']['verdict']), -j['fit']['score']))


def main(argv=None):
    ap = argparse.ArgumentParser(description='Show the best jobs from the last scan and why.')
    ap.add_argument('--all', action='store_true')
    args = ap.parse_args(argv)
    day, jobs = shortlist()
    print(f'Scan of {day}: ' + ', '.join(f"{sum(j['fit']['verdict'] == v for j in jobs)} {v}" for v in VERDICTS))
    for j in jobs:
        fit = j['fit']
        if fit['verdict'] == 'skip' and not args.all:
            continue
        note = '' if j.get('submittable', True) else ' [not queued: ' + j.get('submit_block', '') + ']'
        print(f"\n{fit['verdict'].upper()} {fit['score']}  {j['title'].strip()} at {j['company']} ({j['location']}){note}\n  {j['url']}")
        for label, items in (('Good', fit['why']), ('Ask him', fit['ask']), ('Against', fit['against']), ('Not on his resume', fit['gaps'])):
            if items:
                print(f'  {label}: ' + '; '.join(items))
    return 0


if __name__ == '__main__':
    sys.exit(main())
