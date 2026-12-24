"""One posting, one identity (2026-12-22)."""
import json, tempfile, unittest
from pathlib import Path
import external_guard as eg
POLICY = dict(json.loads((eg.HERE / 'external_policy.example.json').read_text()), best_fit_required=False)   # that gate has its own tests
NOW = 1798000000
FAMILIES = {
    'Bitwarden': ['https://job-boards.greenhouse.io/embed/job_app?for=bitwarden&token=7985622003',
                  'https://bitwarden.com/careers/7985622003/?gh_jid=7985622003', 'https://bitwarden.com/careers/7985622003/'],
    'Alloy': ['https://job-boards.greenhouse.io/alloy/jobs/8509359002', 'https://www.alloy.com/about/jobs/detail?gh_jid=8509359002'],
    'Samsara': ['https://www.samsara.com/company/careers/roles/8353283?gh_jid=8353283',
                'https://boards.greenhouse.io/samsara/jobs/8353283', 'https://www.samsara.com/company/careers/roles/8353283'],
    'Pinterest': ['https://www.pinterestcareers.com/jobs/?gh_jid=8356222',
                  'https://www.pinterestcareers.com/jobs/8356222/solutions-engineer-ads-product-innovation/'],
}
class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup); self.d = Path(self.t.name)
    def guard(self, later=0):
        g = eg.Guard(db=self.d/'a.sqlite3', ledger=self.d/'log.md', policy=POLICY, now=NOW + later)
        self.addCleanup(g.db.close); return g
    def old_row(self, g, job_key, url, company, state='confirmed', day=None, batch='old', evidence='x', started=1):
        g.db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                     (job_key, url, company.casefold(), 'Role', batch, day or '2026-11-01', state, started, None, evidence, None))
    def test_number_is_the_identity(self):
        for u in ('https://boards.greenhouse.io/embed/job_app?token=8319444', 'https://boards.greenhouse.io/acme/jobs/8319444',
                  'https://job-boards.eu.greenhouse.io/acme/jobs/8319444/', 'https://x.com/a?gh_jid=8319444&gh_src=z',
                  'https://job-boards.greenhouse.io/embed/job_app?for=acme&token=8319444'):
            self.assertEqual(eg.key(u), 'gh:8319444', u)
    def test_other_boards_unchanged(self):
        self.assertEqual(eg.key('https://jobs.ashbyhq.com/Acme/AB-1/'), 'ashby:acme/ab-1')
        self.assertEqual(eg.key('https://apply.workable.com/acme/j/D15/'), 'apply.workable.com/acme/j/D15')
        self.assertEqual(eg.key('https://jobs.lever.co/acme/12345678-a/apply'), 'jobs.lever.co/acme/12345678-a/apply')
        self.assertEqual(eg.key('https://www.linkedin.com/jobs/view/4494673466/'), 'linkedin:job:4494673466')
    def test_every_pair_collides_in_both_orders(self):
        for company, urls in FAMILIES.items():
            for a in urls:
                for b in urls:
                    with self.subTest(a=a, b=b):
                        g = eg.Guard(db=':memory:', ledger=self.d/'none.md', policy=POLICY, now=NOW)
                        self.old_row(g, 'old:key' if eg.key(a).startswith('gh:') else eg.key(a), a, company)
                        self.assertIn('existing application', g.check(b, company, 'b'))
                        g.db.close()
    def test_same_number_at_another_company_is_free(self):
        g = self.guard(); self.old_row(g, 'gh:acme:7985622', 'https://boards.greenhouse.io/acme/jobs/7985622', 'Acme')
        self.assertEqual(g.check('https://other.com/careers/7985622/', 'Other', 'b'), 'GO')
    def test_ledger_line_collides_with_plain_link(self):
        (self.d/'log.md').write_text('| 2026-11-01 | Acme | Role | site | applied confirmed | x | https://boards.greenhouse.io/acme/jobs/7985622 |\n')
        self.assertIn('existing', self.guard().check('https://acme.com/careers/7985622/', 'Acme', 'b'))
    def test_status_counts_one_posting_once(self):
        g = self.guard()
        for n, u in enumerate(FAMILIES['Bitwarden']):
            self.old_row(g, 'k%d' % n, u, 'Bitwarden', day=g.day, batch='b')
        s = g.status('b'); self.assertEqual((s['confirmed'], s['batch_confirmed']), (1, 1))
        self.assertEqual(g.check('https://boards.greenhouse.io/bitwarden/jobs/5555555', 'Bitwarden', 'c'), 'GO')
    def test_finish_and_retry_find_old_rows(self):
        g = self.guard(); gh, plain = FAMILIES['Samsara'][1:]
        self.old_row(g, 'gh:samsara:8353283', gh, 'Samsara', 'pending')
        g.finish(gh, False, 'skipped: ungrounded_required_answer')
        self.assertEqual(g.retry_row(plain, 'Samsara')['job_key'], 'gh:samsara:8353283')
        self.assertEqual(g.retry_row(plain)['job_key'], 'gh:samsara:8353283')
        self.old_row(g, 'www.samsara.com/x', plain, 'Samsara', 'pending')
        g.finish(plain, False, 'skipped: ungrounded')
        self.assertIsNone(g.retry_row(gh))
if __name__ == '__main__': unittest.main()
