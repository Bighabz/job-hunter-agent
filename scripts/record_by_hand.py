"""Save an application that was sent by hand, so the robot never sends it again.

  python3 record_by_hand.py <url> <company> "<title>" "<what the confirmation page said>"

The ID always comes from external_guard.key(). IDs typed by hand may not match it, and
the robot would then apply twice.
"""
import sys

import external_guard as eg


def record(guard, url, company, title, evidence):
    k = eg.key(url)
    if not k:
        raise SystemExit('STOP: no job ID in this link')
    if not evidence.strip():
        raise SystemExit('STOP: say what the confirmation page showed')
    old = guard.db.execute('SELECT state, day FROM attempts WHERE job_key=?', (k,)).fetchone()
    if old and old['state'] == 'confirmed':
        return f"already saved as confirmed on {old['day']}: {k}"
    guard.db.execute('INSERT INTO attempts(job_key,url,company,title,batch,day,state,started,confirmed,evidence,proof) VALUES (?,?,?,?,?,?,?,?,?,?,?) '
                     'ON CONFLICT(job_key) DO UPDATE SET state=excluded.state,batch=excluded.batch,day=excluded.day,confirmed=excluded.confirmed,evidence=excluded.evidence',
                     (k, url, company.casefold(), title, 'manual-byhand-' + guard.day.replace('-', ''), guard.day, 'confirmed', guard.now, guard.now, evidence, None))
    return f'saved: {k}'


if __name__ == '__main__':
    if len(sys.argv) != 5:
        raise SystemExit(__doc__)
    print(record(eg.Guard(), *sys.argv[1:]))
