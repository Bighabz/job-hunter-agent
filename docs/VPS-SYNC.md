# VPS source synchronization

## Update, December 24, 2026: what applying by hand taught the robot

- `scripts/best_fit.py` has a fourth verdict, `stretch`: every item in the posting's own "required" list is met, but the score is under the pass mark. At most two a day (`stretch` in the fit profile). High pay counts as senior unless that list is there and fully met. It also skips offices in `far_places` behind a big-city label, holds jobs that need a clearance, skips programs only for people leaving the military, and no longer reads "give on-call engineers context" as an on-call duty.
- `scripts/form_check.py` (new) reads public Greenhouse and Ashby forms before the applier starts. Forms with an agreement, a human check, a new account or an own-words question go to `applications/_needs_candidate.json` for the candidate. It never fills in or accepts anything. Turn it on with `form_check` in the policy.
- `scripts/record_by_hand.py` (new) saves an application sent by hand under the guard's own job ID, so it is never sent twice.
- `scripts/external_guard.py` treats the same title at the same employer within 120 days as a duplicate, through any link.
- `scripts/scan_portals.py` reads the city from an Ashby job's address, and `scripts/portals.yml` has 26 more boards.

## Update, December 23, 2026: only the best jobs

This update brings over the server's December work. The manifest and the checksums below still describe the September 20 snapshot only.

- `scripts/best_fit.py` reads each whole posting and answers `apply`, `ask` or `skip`, with a 0-100 score and the reasons. Hard stops: on-call, night or rotating shifts, real travel, office days in another city, too many years, states that are not accepted. Copy `scripts/fit_profile.example.json` to the private `scripts/fit_profile.json`.
- `scripts/external_batch.py` queues only `apply` jobs, best first. `scripts/external_guard.py` refuses to reserve anything else, needs a source for every answer, and recognises one posting behind different links. A posting found by hand is judged with `external_guard.py fit`.
- The guard now caps a day at 5 and a run at 3 applications.
- `deploy/job-autopilot/deepseek/` holds the low-cost model runner with spending caps, an overdrawn-account check, and a browser guard that blocks a wrong email or phone. `deploy/job-autopilot/one_job.sh` runs chosen jobs only and always switches the runner off again.
- A slow scan no longer stops a run: the last good scan is used for up to a day.

The candidate's own policy, fit profile, prompt, resume and answers are not published. Tests that depend on them stay on the server.

The public source was refreshed from the running Job Hunter server on September 20, 2026, including source files that had not yet been committed on that server.

It includes the job scanners, application helper, duplicate checks, batch runner, email verification collector, question-and-answer journal, parser fixtures, and deployment schedules. The current workflow uses local tracking; LinkedIn is disabled and the older Supabase integration is optional.

## Changes made for this public copy

- Personal profiles, resumes, screening answers, application records, browser sessions, email data, credentials, and logs are excluded.
- Machine-specific paths are replaced with configurable paths or deployment examples.
- Services use an example dedicated user. Host-specific ownership commands and unrelated host service dependencies are omitted.
- The example policy starts with five applications per day and one per batch. The live server's private policy is not published.
- Runner prompts contain reusable instructions instead of the owner's application history and personal requirements.
- Documentation explains the current workflow. Scanner tests use the current location tag and explicit limits.
- The Workable discovery helper parses company data without executing Python expressions. Regression tests check malicious input and misleading employer URLs.
- Email-verification handoff files are replaced atomically and use owner-only permissions on Linux and macOS. Windows uses the containing folder's access controls; keep application data in your private user directory.

The [manifest](vps-source-manifest.json) records source and public file hashes. Files marked `adapted` include privacy, portability, documentation, or example-configuration changes. These public-copy changes do not alter the running server.

## Check the copy

Run `python -m unittest discover -s scripts -p "test_*.py"` from the repository root. Install `requirements.txt` first; the browser fixtures additionally need Playwright and Chrome.

The tests use synthetic records, local HTML, and stubbed responses. They do not submit applications or read a mailbox. Deployment instructions are in [deploy/README.md](../deploy/README.md).
