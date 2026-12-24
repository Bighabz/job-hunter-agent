# VPS source synchronization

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
