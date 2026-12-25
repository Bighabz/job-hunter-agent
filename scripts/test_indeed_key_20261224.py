"""Every Indeed job needs its own ID. They all share the path /viewjob and differ only in the jk number."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import external_guard as guard

ONE = '0123456789abcdef'
TWO = 'fedcba9876543210'


class IndeedKey(unittest.TestCase):
    def test_two_jobs_have_two_ids(self):
        self.assertNotEqual(guard.key('https://www.indeed.com/viewjob?jk=' + ONE),
                            guard.key('https://www.indeed.com/viewjob?jk=' + TWO))

    def test_every_link_to_one_job_has_one_id(self):
        want = 'www.indeed.com:jobid:' + ONE
        for url in ('https://www.indeed.com/viewjob?jk=' + ONE,
                    'https://www.indeed.com/viewjob?jk=' + ONE + '&jobId=' + ONE,      # how it was saved by hand before
                    'https://www.indeed.com/viewjob?from=serp&jk=' + ONE + '&tk=abc',
                    'https://indeed.com/viewjob?jk=' + ONE.upper(),
                    'https://www.indeed.com/jobs?q=it+support&l=Los+Angeles&vjk=' + ONE):
            self.assertEqual(guard.key(url), want, url)

    def test_clean_link_keeps_the_job(self):
        url = 'https://www.indeed.com/viewjob?from=serp&jk=' + ONE + '&tk=abc'
        self.assertEqual(guard.clean_url(url), 'https://www.indeed.com/viewjob?jk=' + ONE)

    def test_other_sites_are_unchanged(self):
        self.assertEqual(guard.key('https://notindeed.com/viewjob?jk=' + ONE), 'notindeed.com/viewjob')
        self.assertEqual(guard.key('https://careers.example.com/viewjob?jk=' + ONE + '&jobId=7'), 'careers.example.com:jobid:7')


if __name__ == '__main__':
    unittest.main()
