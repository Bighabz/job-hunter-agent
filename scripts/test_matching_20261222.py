"""Job matching fixes approved by the candidate on 2026-12-22."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import external_batch as eb
import scan_portals as sp

CFG = sp.load_config()
SC = CFG['scoring']
INC, EXC = CFG['filters']['include'], CFG['filters']['exclude']


def job(title, desc='', company='acme', **kw):
    return dict({'title': title, 'desc': desc, 'company': company, 'location': 'Hawthorne, CA', 'url': 'https://x.co/1',
                 'workplace': 'onsite', 'local_tier': 'core', 'board': 'greenhouse', 'id': '1'}, **kw)


def lanes(title, desc=''):
    j = job(title, desc)
    sp.grade_job(j, SC)
    return j['title_tracks']


class YearsTests(unittest.TestCase):
    def check(self, cases):
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(sp.required_years(text), want)

    def test_required(self):
        self.check([
            ('5+ years in desktop support', 5), ('4 years of full-stack development', 4),
            ('Minimum of 3 years supporting users', 3), ('three (3) years of experience', 3),
            ('At least five years in IT', 5), ('2-4 years of experience', 2), ('3 to 5 years of experience', 3),
            ('0-2 years of experience', 0), ('1+ years of professional experience', 1),
            ('3+ years in IT, CISSP preferred', 3), ('No number here', None),
            ("Bachelor's or Master's degree with 5+ years of experience", 5)])

    def test_not_required(self):
        self.check([
            ('5+ years of Linux experience preferred', None), ('Ideally 4+ years of experience', None),
            ('Must be 18 years of age', None), ('Over the past 10 years in business', None),
            ("Bachelor's degree or 4 years of professional experience", None),
            ('1+ years of experience required\nPreferred qualifications\n5+ years of experience', 1),
            ('2+ years of IT experience, or 4 years of related work', 2)])

    def test_wording_found_in_live_postings(self):
        self.check([
            ("Bachelor's degree in IT; OR 4+ years of NOC experience in lieu of a degree.\n2+ years of experience in a NOC", 2),
            ('3+ years (5+ preferred) running a multi-site network', 3),
            ('We share a preferred experience with customers.\n4 or more years of experience in security', 4),
            ('Desired Skills\n4+ years of Salesforce experience required.', 4),
            ('PREFERRED SKILLS AND EXPERIENCE:\n5+ years of experience in IT', None)])

    def test_clearance_region_and_level_two(self):
        base = 'BASIC QUALIFICATIONS:\n2+ years of experience\n'
        self.assertNotEqual(sp.grade_job(job('GSOC Operator', base + 'PREFERRED SKILLS:\nActive secret clearance'), SC)[0], 'F')
        self.assertEqual(sp.grade_job(job('GSOC Operator', base + 'Active secret clearance'), SC)[2], ['clearance'])
        far = job('IT Helpdesk Technician', 'Candidates must be based in EST or CST time zone', workplace='remote')
        self.assertEqual(sp.grade_job(far, SC)[2], ['region'])
        apac = job('Technical Support Engineer (APAC)', workplace='remote')
        self.assertEqual(sp.grade_job(apac, SC)[2], ['region'])
        self.assertTrue(sp.title_ok('IT Support Specialist II', INC, EXC))
        self.assertFalse(sp.title_ok('IT Support Specialist III', INC, EXC))
        self.assertFalse(sp.title_ok('Security Analyst II', INC, EXC))

    def test_gate_drops_three_and_keeps_two(self):
        self.assertEqual(sp.grade_job(job('IT Support Technician', '3+ years in IT'), SC)[2], ['years-gate'])
        self.assertNotEqual(sp.grade_job(job('IT Support Technician', '2+ years in IT'), SC)[0], 'F')

    def test_escaped_greenhouse_markup_keeps_lines(self):
        self.assertEqual(sp.strip_html('&lt;li&gt;&lt;b&gt;3+ years&lt;/b&gt; in IT&lt;/li&gt;&lt;li&gt;A+ preferred&lt;/li&gt;'),
                         '3+ years in IT\nA+ preferred')


class LaneTests(unittest.TestCase):
    def test_sales_and_trade_titles_have_no_lane(self):
        for t in ('Solutions Engineer', 'Pre-Sales Solutions Engineer', 'Sales Engineer', 'Forward Deployed AI Engineer',
                  'Trade Compliance Analyst', 'Compliance Analyst', 'Salesforce Business Systems Administrator'):
            self.assertEqual(lanes(t), [], t)

    def test_genuine_titles_keep_their_lane(self):
        self.assertIn('it-support', lanes('IT Support Technician / Solutions Engineer'))
        self.assertIn('entry-cyber', lanes('Security Analyst, Compliance Analyst'))
        for t in ('NOC Technician', 'System Administrator', 'Desktop Support Technician'):
            self.assertIn('it-support', lanes(t), t)
            self.assertTrue(sp.title_ok(t, INC, EXC), t)


class PayAndPlaceTests(unittest.TestCase):
    def test_bare_hourly_range(self):
        self.assertEqual(sp.parse_pay('Level 1: $34.00 - $40.00'), 83200)
        self.assertEqual(sp.parse_pay('$28.00 - $33.00'), 33 * 2080)
        for t in ('$25 - $50 million raised', 'a $50 - $75 monthly stipend', '$100 - $150k'):
            self.assertNotEqual(sp.parse_pay(t), 50 * 2080, t)
            self.assertNotEqual(sp.parse_pay(t), 75 * 2080, t)

    def test_uk_remote_rejected(self):
        us, non = CFG['location']['us_signals'], CFG['location']['non_us_signals']
        keep = lambda loc: sp.keep_by_workplace('remote', '', loc, us, non, True)[0]
        self.assertFalse(keep('uk - remote'))
        for loc in ('us - remote', 'remote', 'remote - indiana', 'remote - us, uk'):
            self.assertTrue(keep(loc), loc)


class ScheduleTests(unittest.TestCase):
    def test_weekends_only_for_it_and_security(self):
        self.assertTrue(sp.title_ok('IT Support Technician - Weekend', INC, EXC))
        self.assertFalse(sp.title_ok('Data Analyst - Weekend', INC, EXC))
        self.assertFalse(sp.title_ok('IT Support Technician - Overnight', INC, EXC))
        need = 'Must be willing to work weekends as needed.'
        self.assertEqual(sp.grade_job(job('AI Automation Engineer', need), SC)[2], ['schedule'])
        self.assertNotEqual(sp.grade_job(job('IT Support Technician', need), SC)[0], 'F')


class QueueTests(unittest.TestCase):
    def test_rank_then_cap(self):
        def j(title, years, local, score):
            return {'title': title, 'required_years': years, 'is_local': local, 'score': score, 'company': 'spacex'}
        jobs = [j('Trade Compliance Analyst', 0, True, 5), j('Systems Administrator', 1, True, 5),
                j('SOC Analyst', 0, True, 5), j('IT Support Technician', 1, False, 5),
                j('IT Support Technician', 2, True, 5), j('IT Support Technician (Help Desk)', 1, True, 3)]
        jobs.sort(key=eb.rank_key)
        self.assertEqual([(x['title'][:12], x['is_local'], x['required_years']) for x in jobs[:3]],
                         [('IT Support T', True, 1), ('IT Support T', True, 2), ('IT Support T', False, 1)])
        self.assertEqual([x['title'][:3] for x in jobs[3:]], ['SOC', 'Sys', 'Tra'])
        self.assertTrue(all(x['title'].startswith('IT Support') for x in eb.cap_per_company(jobs, 2)))

    def test_dry_run_writes_only_the_preview_and_never_runs_anything(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / '_scan_results_latest.json').write_text(json.dumps({'scanned_at': 'x', 'jobs': []}))
            with mock.patch.object(eb, 'APPS', Path(d)), mock.patch.object(eb, 'Guard'), \
                    mock.patch.object(eb.subprocess, 'run') as run, mock.patch.object(eb, 'build_queue', return_value=[]):
                self.assertEqual(eb.main(['--dry-run']), 0)
            run.assert_not_called()
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()),
                             ['_external_queue_preview.json', '_scan_results_latest.json'])

    def test_no_dead_or_repeated_boards(self):
        dead = set(CFG['dead_boards'])
        for board, tokens in CFG['boards'].items():
            self.assertEqual(len(tokens), len(set(tokens)), board)
            self.assertFalse(dead & {f'{board}:{t}' for t in tokens}, board)


if __name__ == '__main__':
    unittest.main()
