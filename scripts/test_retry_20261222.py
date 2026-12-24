"""One safe retry, and links without '&' (2026-12-22)."""
import json, tempfile, unittest
from pathlib import Path
import external_guard as eg
POLICY = dict(json.loads((eg.HERE / 'external_policy.example.json').read_text()), best_fit_required=False)   # that gate has its own tests
URL = 'https://job-boards.greenhouse.io/acme/jobs/123'
class RetryTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup); self.d = Path(self.t.name)
    def guard(self, later=0):
        return eg.Guard(db=self.d/'a.sqlite3', ledger=self.d/'log.md', policy=POLICY, now=1798000000 + later)
    def attempt(self, evidence, url=URL, title='IT Support', confirmed=False, later=0):
        g = self.guard(later); self.assertEqual(g.reserve(url, 'Acme', title, 'b1', contact_only=True), 'GO')
        proof = self.d/'p'; proof.write_text('x'); g.finish(url, confirmed, evidence, str(proof))
    def test_unanswered_question_gets_exactly_one_retry(self):
        self.attempt('skipped: ungrounded_required_answer')
        g = self.guard(90000); self.assertEqual(g.reserve(URL, 'Acme', 'IT Support', 'b2', contact_only=True), 'GO')
        self.assertIn('STOP', self.guard(90600).check(URL, 'Acme', 'b2'))
        g.finish(URL, False, 'skipped: ungrounded_required_answer again')
        self.assertIn('STOP', self.guard(190000).check(URL, 'Acme', 'b3'))
    def test_unclear_or_permanent_reasons_stay_blocked(self):
        for i, e in enumerate(['', 'clicked submit, no confirmation', 'skipped: Cloudflare Turnstile, ungrounded', 'skipped ungrounded certification not held']):
            u = URL + str(i); self.attempt(e, u, 'Role %d' % i, later=i*90000)
            self.assertIn('STOP', self.guard(900000).check(u, 'Acme', 'b9'), e)
    def test_confirmed_never_retried_even_through_another_link(self):
        self.attempt('skipped ungrounded_required_answer', title='Support Engineer, Triage & Discovery')
        self.attempt('Thank you', 'https://acme.com/jobs?gh_jid=123', 'Support Engineer Triage Discovery', True, 90000)
        self.assertIn('STOP', self.guard(190000).check(URL, 'Acme', 'b3'))
        self.assertIn('STOP', self.guard(190000).check('https://acme.com/jobs?gh_jid=123', 'Acme', 'b3'))
    def test_clean_url(self):
        c = eg.clean_url
        self.assertEqual(c('https://www.alloy.com/d?gh_jid=85&gh_jid=85'), 'https://www.alloy.com/d?gh_jid=85')
        self.assertEqual(c('https://boards.greenhouse.io/embed/job_app?for=acme&token=9'), 'https://boards.greenhouse.io/acme/jobs/9')
        self.assertEqual(c('https://x.com/j?a=1&b=2'), 'https://x.com/j?a=1&b=2')
        self.assertEqual(c('https://x.com/j?id=1&utm_source=z'), 'https://x.com/j?id=1')
        self.assertEqual(c(URL), URL)
if __name__ == '__main__': unittest.main()
