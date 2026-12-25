"""Only the best jobs (the candidate, 2026-12-23): the scorer, the queue gate, the guard gate, and a slow scan."""
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import best_fit as bf
import external_batch as eb
import external_guard as eg
import polite_http

P = bf.load_profile(bf.HERE / 'fit_profile.example.json')
POLICY = json.loads((eg.HERE / 'external_policy.example.json').read_text())
NOW = 1798000000
FILL = ('We support a friendly team and care about clear notes. You will help staff with Windows laptops and Wi-Fi, '
        'answer questions in plain language, and write up what you fixed. ') * 3


def job(title='IT Support Specialist', extra='', **kw):
    base = {'title': title, 'company': 'acme', 'location': 'Torrance, CA', 'url': 'https://boards.greenhouse.io/acme/jobs/1234567',
            'workplace': 'onsite', 'is_local': True, 'desc': FILL + '\n' + extra}
    return dict(base, **kw)


REMOTE = {'workplace': 'remote', 'is_local': False, 'location': 'Remote - US'}


class RuleTests(unittest.TestCase):
    def verdict(self, extra, want, text="", **kw):
        fit = bf.assess(job(extra=extra, **kw), P)
        self.assertEqual(fit['verdict'], want, (extra, fit))
        if text:
            self.assertIn(text, ' '.join(fit['against'] + fit['ask']))

    def test_a_clean_local_it_job_is_applied_to(self):
        self.verdict('1+ years of experience in IT support. CompTIA A+ is a plus. Pay: $38 - $45', 'apply')

    def test_hard_stops_in_the_wording_of_real_postings(self):
        for extra, text, kw in (
                ('This role requires on-call rotation participation for P1 incidents.', 'on-call', {}),
                ('Support a shift-based role providing 24/7 coverage, including nights, weekends, and holidays.', 'night', {}),
                ('Must be able to work overnight shifts.', 'night', {}),
                ('This role will be onsite 1-2 days a week in our Chicago, IL office.', 'office days', REMOTE),
                ('Must live local to Chicago.', 'must live', REMOTE),
                ('All positions will require up to 20 days of travel per year.', 'travel', REMOTE),
                ('Ability to travel up to 25% of the time.', 'travel', {}),
                ('Frequent travel to customer sites is required.', 'travel', {}),
                ('This is a commission-only role.', 'regular employee', {}),
                ('5+ years of experience in IT support required.', '5+ years', {})):
            with self.subTest(extra=extra):
                self.verdict(extra, 'skip', text, **kw)

    def test_small_things_wait_for_his_yes(self):
        good = '1+ years of experience in IT support. Pay: $40 - $45. '
        for extra, text in (('Ability to travel up to 10% of the time.', 'travel'),
                            ('This is a contract-to-hire position.', 'temporary or contract'),
                            ('An occasional on-call shift, about once a quarter.', 'on-call'),
                            ('Must obtain a Public Trust.', 'Public Trust')):
            with self.subTest(extra=extra):
                self.verdict(good + extra, 'ask', text)

    def test_harmless_wording_does_not_stop_a_good_job(self):
        good = '1+ years of experience in IT support. Pay: $40 - $45. '
        for extra in ('The skills you build here travel with you.', 'Benefits include travel insurance.', 'No travel required.',
                      'No on-call.', 'You raise an incident and give on-call engineers the context they need.', 'Some issues need overnight support, so we prepare the offshore teams.', 'Our product is available 24/7, in every language.', 'You must be located in the United States.',
                      'Must live in California.', 'Weekends and evenings as needed.', 'We offer health and dental benefits to temporary visitors.'):
            with self.subTest(extra=extra):
                self.verdict(good + extra, 'apply')

    def test_local_office_days_are_fine(self):
        self.verdict('1+ years of experience in IT. Pay: $40 - $45. On-site 3 days a week in our Torrance office.', 'apply')

    def test_a_job_that_needs_tools_he_never_used_scores_lower(self):
        easy = bf.assess(job(extra='1+ years of experience. Windows, Linux, DNS.'), P)
        hard = bf.assess(job(extra='1+ years of experience. Active Directory, Intune, Okta, Cisco, VMware, PowerShell, ServiceNow.'), P)
        self.assertGreater(easy['score'], hard['score'] + 8)
        self.assertIn('Active Directory', hard['gaps'])

    def test_untagged_technical_support_titles_count_as_his_lane(self):
        for title in ('Customer Support Engineer', 'Technical Support Engineer', 'IT Security Specialist'):
            self.assertTrue(bf.TECH_SUPPORT_TITLE.search(title), title)
        for title in ('Customer Support Specialist', 'Billing Support Specialist', 'Sales Engineer'):
            self.assertFalse(bf.TECH_SUPPORT_TITLE.search(title), title)
        fit = bf.assess(job(title='Customer Support Engineer', title_tracks=[]), P)
        self.assertNotIn('not one of his target lanes', fit['against'])

    def test_a_job_for_an_experienced_specialist_is_skipped(self):
        self.verdict('Has substantial experience in IT security. ', 'skip', 'experienced specialist')

    def test_senior_engineering_never_reaches_the_queue(self):
        fit = bf.assess(job('Data Engineer', 'Deep expertise in Spark, Airflow, Kafka and Snowflake. Pay: $180,000 - $240,000', **REMOTE), P)
        self.assertEqual(fit['verdict'], 'skip')
        self.assertLess(fit['score'], 50)

    def test_his_own_yes_and_no_win(self):
        j = job(extra='1+ years of experience. Pay: $40 - $45. Ability to travel up to 10% of the time.')
        self.assertEqual(bf.assess(j, dict(P, he_said_yes=[j['url']]))['verdict'], 'apply')
        self.assertEqual(bf.assess(j, dict(P, he_said_no=[j['url']]))['verdict'], 'skip')
        night = job(extra='Must be able to work overnight shifts.')     # a yes does not cover a broken rule
        self.assertEqual(bf.assess(night, dict(P, he_said_yes=[night['url']]))['verdict'], 'skip')

    def test_wrong_lane_or_country_is_skipped(self):
        good = '1+ years of experience in IT support. Pay: $40 - $45. '
        self.verdict(good, 'skip', 'target lanes', title='Sales Associate', title_tracks=[])
        self.verdict(good, 'skip', 'outside the United States', title='IT Support Specialist (Remote - Argentina or Mexico)')
        self.verdict(good, 'ask', 'temporary', title='IT Support Specialist - Temp-to-Hire Opportunity')

    def test_too_little_text_is_never_good(self):
        self.assertEqual(bf.assess(job(desc='IT support'), P)['verdict'], 'skip')

    def test_no_skill_is_both_owned_and_missing(self):
        self.assertFalse(set(P['skills_he_has']) & set(P['skills_he_lacks']))


class GateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.d = Path(tmp.name)

    def guard(self, jobs=(), **policy):
        swap = mock.patch.object(bf, 'load_profile', return_value=P); swap.start(); self.addCleanup(swap.stop)   # never the private profile
        (self.d / '_scan_results_latest.json').write_text(json.dumps({'jobs': list(jobs)}))
        g = eg.Guard(db=self.d / 'a.sqlite3', ledger=self.d / 'log.md', policy=dict(POLICY, linkedin_enabled=True, **{'form_check': False, **policy}), now=NOW)
        self.addCleanup(g.db.close)
        return g

    def scored(self, n, verdict, score=80, **kw):
        return dict({'url': f'https://boards.greenhouse.io/acme/jobs/{n}', 'company': f'acme{n}', 'title': 'IT Support Specialist',
                     'grade': 'B', 'score': 3.9, 'title_tracks': ['it-support'], 'submittable': True, 'board': 'greenhouse',
                     'fit': {'verdict': verdict, 'score': score, 'ask': ['travel'], 'against': ['on-call']}}, **kw)

    def test_the_live_policy_asks_for_best_jobs_only(self):
        self.assertIs(POLICY['best_fit_required'], True)
        self.assertLessEqual(POLICY['batch_target'], 3)
        self.assertLessEqual(POLICY['daily_target'], 5)

    def test_the_guard_reserves_only_best_fit_jobs(self):
        g = self.guard([self.scored(1000001, 'apply'), self.scored(1000002, 'ask'), self.scored(1000003, 'skip')])
        url = 'https://boards.greenhouse.io/acme/jobs/{}'.format
        self.assertIn("needs the candidate's yes", g.reserve(url(1000002), 'acme', 'x', 'b', contact_only=True))
        self.assertIn('not a best-fit job: on-call', g.reserve(url(1000003), 'acme', 'x', 'b', contact_only=True))
        self.assertIn('not judged yet', g.reserve(url(1000009), 'acme', 'x', 'b', contact_only=True))
        self.assertEqual(g.db.execute('SELECT count(*) FROM attempts').fetchone()[0], 0)
        self.assertEqual(g.reserve(url(1000001), 'acme', 'x', 'b', contact_only=True), 'GO')

    def test_a_missing_or_broken_scan_file_refuses(self):
        g = self.guard()
        (self.d / '_scan_results_latest.json').write_text('{broken')
        self.assertIn('not judged yet', g.check('https://boards.greenhouse.io/acme/jobs/1000001', 'acme', 'b'))

    def test_a_posting_found_by_hand_is_judged_by_the_same_rules(self):
        g = self.guard()
        swap = mock.patch.object(bf, 'load_profile', return_value=P); swap.start(); self.addCleanup(swap.stop)
        good, bad = 'https://www.linkedin.com/jobs/view/4000000001', 'https://www.linkedin.com/jobs/view/4000000002'
        text = FILL + '1+ years of experience in IT support required. Pay: $40 - $45. '
        self.assertEqual(g.judge(good, 'Acme', 'IT Support Specialist', 'Torrance, CA', text, 'b')['verdict'], 'apply')
        self.assertEqual(g.judge(bad, 'Acme', 'IT Support Specialist', 'Chicago, IL', text, 'b')['verdict'], 'skip')
        self.assertEqual((g.check(good, 'Acme', 'b'), g.check(bad, 'Acme', 'b')[:4]), ('GO', 'STOP'))

    def test_one_job_run_refuses_every_other_job(self):
        g = self.guard([self.scored(1000001, 'apply'), self.scored(1000004, 'apply')])
        with mock.patch.dict(os.environ, {'JOBHUNT_ONLY_URLS': 'https://job-boards.greenhouse.io/acme/jobs/1000004?gh_jid=1000004'}):
            self.assertIn('limited to the jobs', g.check('https://boards.greenhouse.io/acme/jobs/1000001', 'acme', 'b'))
            self.assertEqual(g.check('https://boards.greenhouse.io/acme/jobs/1000004', 'acme', 'b'), 'GO')

    def test_the_queue_is_best_first_and_unscored_jobs_stay_out(self):
        jobs = [self.scored(1000001, 'apply', 72), self.scored(1000002, 'ask', 99), self.scored(1000003, 'apply', 91),
                self.scored(1000005, 'apply', fit=None)]
        g = self.guard(jobs)
        with mock.patch.object(eb.sp, 'load_applied_index', return_value={}), mock.patch.object(eb.sp, 'load_triaged_index', return_value={}), \
                mock.patch.object(eb.sp, 'already_applied', return_value=''):
            queue = eb.build_queue(g, {'jobs': jobs}, 'b')
        self.assertEqual([j['fit']['score'] for j in queue], [91, 72])


class ScanTests(unittest.TestCase):
    def test_a_slow_scan_uses_the_last_snapshot_and_an_old_one_is_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            snap = Path(d) / 's.json'; snap.write_text('{}'); out = io.StringIO()
            with mock.patch.object(eb.subprocess, 'run', side_effect=subprocess.TimeoutExpired('scan', 1)):
                self.assertTrue(eb.refresh_scan(out, snap))
                self.assertIn('last snapshot is used', out.getvalue())
                old = time.time() - 2 * 86400; os.utime(snap, (old, old))
                self.assertFalse(eb.refresh_scan(out, snap))

    def test_requests_to_one_site_start_at_least_a_second_apart(self):
        clock, starts = [100.0], []

        class Answer(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(request, timeout):
            starts.append(clock[0]); clock[0] += latency
            return Answer(b'{}')
        for latency, gap in ((0.3, 1.0), (2.0, 4.0)):       # a slow site gets twice its own answer time
            with tempfile.TemporaryDirectory() as d:
                starts.clear()
                c = polite_http.PoliteJson(d, opener=opener, clock=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
                for n in range(3):
                    c.get(f'https://boards-api.greenhouse.io/v1/boards/x{n}/jobs')
                self.assertEqual([round(b - a, 3) for a, b in zip(starts, starts[1:])], [gap, gap])


if __name__ == '__main__':
    unittest.main()
