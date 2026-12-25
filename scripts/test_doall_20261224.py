"""What applying by hand taught the robot (2026-12-24). Invented postings, no networking."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import best_fit as bf
import external_batch as eb
import external_guard as eg
import form_check as fc
import scan_portals as sp

P = bf.load_profile(bf.HERE / 'fit_profile.example.json')
POLICY = json.loads((eg.HERE / 'external_policy.example.json').read_text())
NOW = 1766600000
PAD = '\nWe are a friendly team that builds useful things for customers and cares about good work. ' * 6
GSOC = ('Watch alarms, access control and video surveillance for corporate security clients.\nRequirements:\n'
        '2 years of experience in physical security or a security operations center\nIncident response and customer service\n')
STRETCH = ('Build internal tools with our operations team.\nBasic qualifications:\n'
           "Bachelor's degree in a technical field and one personal project that uses large language models\nPython\n"
           'Preferred qualifications:\nAWS, Kubernetes, Terraform, Snowflake\nPay range: $115,000 - $185,000\n')


def job(title, desc, location='El Segundo, California', workplace='onsite', tier='core', **kw):
    return dict({'title': title, 'company': 'Acme', 'location': location, 'workplace': workplace, 'local_tier': tier,
                 'url': 'https://boards.greenhouse.io/acme/jobs/1000001', 'desc': desc + PAD}, **kw)


class ScoreTests(unittest.TestCase):
    def test_officer_work_counts_for_security_centers(self):
        fit = bf.assess(job('GSOC Analyst', GSOC), P)
        self.assertEqual(fit['verdict'], 'apply', fit)
        self.assertTrue(any('physical security experience' in a for a in fit['against']))

    def test_officer_work_does_not_count_for_software_security(self):
        fit = bf.assess(job('Security Analyst', 'Requirements:\n2 years of experience with Splunk and AWS\n'), P)
        self.assertFalse(any('physical security experience' in a for a in fit['against']))

    def test_high_pay_alone_is_not_senior(self):
        fit = bf.assess(job('AI Software Engineer I', STRETCH), P)
        self.assertFalse(any('suggests a senior job' in a for a in fit['against']), fit)
        senior = bf.assess(job('AI Engineer', STRETCH.replace('Python\n', 'Python and deep expertise in distributed systems\n')), P)
        self.assertTrue(any('suggests a senior job' in a for a in senior['against']), senior)

    def test_high_pay_without_a_met_required_list_is_senior(self):
        for text in ('We want someone who enjoys security and Python.\nPay range: $120,000 - $210,000\n',
                     'Requirements:\nAWS control environments and SOC 2 audits\nPay range: $120,000 - $210,000\n'):
            fit = bf.assess(job('Security Analyst', text), P)
            self.assertTrue(any('suggests a senior job' in a for a in fit['against']), fit)

    def test_military_only_programs_are_skipped(self):
        fit = bf.assess(job('Technical Support Engineer (SkillBridge)', 'Requirements:\nWindows and customer service\n'), P)
        self.assertEqual(fit['verdict'], 'skip')

    def test_good_titles_without_a_lane_tag(self):
        for title in ('AI Software Engineer I', 'Support Specialist', 'Product Support Representative', 'Customer Onboarding Specialist'):
            self.assertTrue(bf.extra_lane(title), title)
        for title in ('Billing Support Specialist', 'Avionics Test Automation Engineer I', 'Senior AI Engineer', 'AI Engineer III', 'Implementation Specialist, CMMC'):
            self.assertFalse(bf.extra_lane(title), title)

    def test_stretch_needs_every_required_item(self):
        good = dict(P, apply_score=99)
        self.assertEqual(bf.assess(job('AI Software Engineer I', STRETCH), good)['verdict'], 'stretch')
        lacking = STRETCH.replace('Python\n', 'Python\nKubernetes in production\n')
        self.assertEqual(bf.assess(job('AI Software Engineer I', lacking), good)['verdict'], 'skip')

    def test_no_required_list_is_never_a_stretch(self):
        self.assertEqual(bf.assess(job('AI Software Engineer I', 'We use Python and large language models.'), dict(P, apply_score=99))['verdict'], 'skip')

    def test_far_office_behind_a_los_angeles_label(self):
        far = job('IT Support Specialist', 'Our office is in Encino. Help desk, Windows.\n', 'Los Angeles, California', tier='borderline')
        self.assertTrue(any('Encino' in a for a in bf.assess(far, P)['against']))
        for text, place, kind in (('Our office is in El Segundo, and we also serve Encino.', 'Los Angeles, California', 'onsite'),
                                  ('Our office is in Encino.', 'Remote - US', 'remote'), ('We serve clients in Irvine.', 'Torrance, CA', 'onsite')):
            self.assertEqual(bf.far_office(job('IT Support', text, place, kind), text.lower(), P), '', text)

    def test_clearance_waits_for_his_yes(self):
        text = STRETCH + 'Ability to obtain and maintain a Q clearance\n'
        self.assertTrue(any('clearance' in a for a in bf.assess(job('AI Software Engineer I', text), P)['ask']))


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.d = Path(tmp.name)
        patch = mock.patch.object(fc, 'STORE', self.d / '_needs_candidate.json'); patch.start(); self.addCleanup(patch.stop)
        swap = mock.patch.object(bf, 'load_profile', return_value=P); swap.start(); self.addCleanup(swap.stop)

    def test_stretch_goes_last_and_is_capped(self):
        rows = [{'n': 1, 'fit': {'verdict': 'stretch'}}, {'n': 2, 'fit': {'verdict': 'apply'}}, {'n': 3, 'fit': {'verdict': 'stretch'}}]
        self.assertEqual([r['n'] for r in eb.cap_stretch(rows, 1)], [2, 1])
        self.assertEqual([r['n'] for r in eb.cap_stretch(rows, 0)], [2])

    def guard(self, jobs, **policy):
        (self.d / '_scan_results_latest.json').write_text(json.dumps({'jobs': jobs}))
        g = eg.Guard(db=self.d / 'a.sqlite3', ledger=self.d / 'log.md', policy=dict(POLICY, **policy), now=NOW)
        self.addCleanup(g.db.close)
        return g

    def test_guard_stops_the_third_stretch_job_of_the_day(self):
        urls = [f'https://boards.greenhouse.io/acme{n}/jobs/100000{n}' for n in range(3)]
        g = self.guard([{'url': u, 'fit': {'verdict': 'stretch', 'against': ['score 60']}} for u in urls])
        for u in urls[:2]:
            self.assertEqual(g.fit_stop(u), '')
            g.db.execute('INSERT INTO attempts(job_key,url,day,state) VALUES (?,?,?,?)', (eg.key(u), u, g.day, 'pending'))
        self.assertIn('used up', g.fit_stop(urls[2]))
        self.assertEqual(g.fit_stop(urls[0]), '')          # one that already started may finish

    def test_same_title_at_the_same_employer_is_a_duplicate(self):
        g = self.guard([])
        old = 'https://job-boards.greenhouse.io/acmespace/jobs/1000009'
        g.db.execute('INSERT INTO attempts(job_key,url,company,title,day,state,started) VALUES (?,?,?,?,?,?,?)',
                     (eg.key(old), old, 'Acme Space', 'AI Software Engineer I', g.day, 'confirmed', NOW - 86400))
        other = 'https://www.linkedin.com/jobs/view/4000000003/'
        self.assertTrue(g.applied_before(other, 'acmespace', 'AI Software Engineer I'))
        self.assertFalse(g.applied_before(other, 'acmespace', 'IT Support Technician'))
        self.assertFalse(g.applied_before(other, 'Umbrella', 'AI Software Engineer I'))

    def test_a_job_saved_by_hand_is_never_sent_again(self):
        import record_by_hand as rb
        for url in ('https://jobs.lever.co/acme/00000000-1111-2222-3333-444444444444', 'https://jobs.workable.com/view/aaaaBBBBccccDDDDeeee11',
                    'https://boards.greenhouse.io/embed/job_app?for=acme&token=1000010'):
            g = self.guard([{'url': url, 'fit': {'verdict': 'apply'}}], form_check=False)
            self.assertIn('saved', rb.record(g, url, 'Acme', 'Support Engineer', 'Thank you page'))
            self.assertIn('existing application', g.check(url, 'acme', 'b'))
            self.assertIn('already saved', rb.record(g, url, 'Acme', 'Support Engineer', 'Thank you page'))

    def test_untagged_support_title_reaches_the_queue_only_when_it_fits(self):
        row = {'title': 'Support Specialist', 'title_tracks': [], 'grade': 'C', 'fit': {'verdict': 'apply'}}
        self.assertTrue(eb.lane_ok(row, {'it-support'}, 3))
        self.assertFalse(eb.lane_ok(dict(row, fit={'verdict': 'skip'}), {'it-support'}, 3))
        self.assertFalse(eb.lane_ok(dict(row, title='Thermal Engineer I'), {'it-support'}, 3))

    def test_guard_stops_a_form_only_he_can_finish(self):
        url = 'https://boards.greenhouse.io/acme/jobs/1000001'
        fc.save({url: {'at': NOW, 'company': 'Acme', 'title': 'X', 'reasons': ['must agree to: arbitration']}})
        g = self.guard([{'url': url, 'fit': {'verdict': 'apply'}}])
        self.assertIn('only the candidate', g.fit_stop(url))


class FormTests(unittest.TestCase):
    def test_what_needs_him(self):
        url = 'https://job-boards.greenhouse.io/acme/jobs/1000001'
        cases = ((('I agree to the arbitration agreement', True, 'multi_value_single_select'), True),
                 (('Tell us about something you built and what broke', True, 'textarea'), True),
                 (('Privacy policy', False, 'input_text'), False), (('First name', True, 'input_text'), False),
                 (('Are you legally authorized to work in the United States?', True, 'multi_value_single_select'), False),
                 (('Will you need sponsorship?', True, 'Boolean'), False), (('Cover letter', True, 'textarea'), False))
        for row, needed in cases:
            self.assertEqual(bool(fc.needs(url, [row])), needed, row)

    def test_sites_only_he_can_finish(self):
        for url in ('https://acme.wd5.myworkdayjobs.com/x', 'https://acme.bamboohr.com/careers/1', 'https://ats.rippling.com/acme/jobs/1'):
            self.assertTrue(fc.needs(url), url)

    def test_an_answer_he_approved_is_not_asked_again(self):
        self.assertEqual(fc.needs('https://jobs.ashbyhq.com/a/b', [('Why this company?', True, 'LongText')], 'q why this company a because'), [])

    def test_an_unreadable_form_is_unknown_not_clear(self):
        with mock.patch.object(fc, 'questions', side_effect=OSError):
            self.assertIsNone(fc.check({'url': 'https://job-boards.greenhouse.io/acme/jobs/1000001'}, store={}))


class ScanTests(unittest.TestCase):
    def test_city_hidden_in_the_address(self):
        data = {'jobs': [{'title': 'GSOC Analyst', 'location': 'Acme HQ', 'isRemote': False, 'workplaceType': 'OnSite', 'descriptionPlain': 'x',
                          'address': {'postalAddress': {'addressLocality': 'El Segundo', 'addressRegion': 'California'}}}]}
        with mock.patch.object(sp, 'fetch_json', return_value=data):
            found = sp.scan_ashby('acme')[0]
        self.assertIn('El Segundo', found['location'])
        self.assertEqual(found['wp_hint'], 'onsite')


if __name__ == '__main__':
    unittest.main()
