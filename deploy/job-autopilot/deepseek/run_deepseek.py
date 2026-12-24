#!/usr/bin/env python3
"""DeepSeek runner for jobhunter batches; replaces `claude --chrome --model opus -p <prompt>`.

Mode comes from deepseek/MODE ("off" | "shadow" | "live"; missing = off). JOBHUNT_SHADOW=1 forces
shadow for a manual run. Live requires MODE=live. Shadow uses an isolated headless browser with
typing/uploads denied; live uses the real Chrome over loopback CDP.

One run at a time: an exclusive lock is held across budget check, run and ledger accounting.
Budget stops and "off" are reported on stderr and exit 0 (a skipped batch is not a unit failure).
Exit codes: 0 ok/skipped; 4 setup error; 124 wall clock; otherwise OpenCode's own code.
"""
import argparse
import ctypes
import datetime as dt
import fcntl
import json
import math
import re
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parent
JH = Path('/home/clawd/jobhunter/job-hunter')  # agent cwd: the guard/QA scripts are invoked relative to it
LEDGER = HERE / 'ledger.jsonl'
LOCK = HERE / 'run.lock'
MODE_FILE = HERE / 'MODE'
KEYFILE = Path('/root/.config/jobhunter/openrouter.key')
CONFIGS = {'live': HERE / 'opencode-live.json', 'shadow': HERE / 'opencode-shadow.json'}
ADDENDUM = HERE / 'deepseek-addendum.md'
SHADOW_ADDENDUM = HERE / 'shadow-addendum.md'
PT = ZoneInfo('America/Los_Angeles')
PR_SET_PDEATHSIG = 1
KILL_GRACE_SECONDS = 10
SECRET_RE = re.compile(r'sk-or-v1-[A-Za-z0-9]+')
KEY_CHECK_URL = 'https://openrouter.ai/api/v1/key'
CREDIT_URL = 'https://openrouter.ai/api/v1/credits'
GUARD = JH / 'scripts' / 'external_guard.py'
OPENCODE_HOME = HERE / 'xdg-config'
NOTIFY = Path('/home/clawd/me/asks/notify_sms.py')  # shared text sender; absent = no alerts


def preflight_key(key, timeout=15):
    """Ask OpenRouter whether it accepts the key. Returns (ok, detail).

    Added 2026-11-20: a deleted key answered 401 "User not found" on every batch from
    2026-10-22 to 2026-11-20 and nobody was told. Only an explicit 401/402/403 or a key
    with no credit left fails the check. Timeouts, DNS errors and 5xx are inconclusive and let the run go ahead, so a
    provider blip cannot stop a batch."""
    request = urllib.request.Request(KEY_CHECK_URL, headers={'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            try:
                left = json.loads(body)['data']['limit_remaining']
            except (ValueError, KeyError, TypeError):
                left = None
            if type(left) in (int, float) and left <= 0:
                return False, 'no credit left on the key'
            return True, f'HTTP {response.status}'
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 402, 403):  # 402 = no credit (2026-12-22)
            return False, f'HTTP {exc.code}'
        return True, f'inconclusive: HTTP {exc.code}'
    except Exception as exc:  # network trouble is not a verdict on the key
        return True, 'inconclusive: ' + type(exc).__name__


def account_credit(key, timeout=15):
    """Dollars left on the OpenRouter account, or None when it cannot be read.

    Added 2026-12-23: a key with no limit of its own passes the key check even when the account is overdrawn."""
    request = urllib.request.Request(CREDIT_URL, headers={'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read())['data']
        return float(data['total_credits']) - float(data['total_usage'])
    except Exception:                       # not readable is not a verdict; a 402 still stops the batch
        return None


def notify(alert_key, message, min_hours=24):
    """Best-effort text to the candidate through the shared sender. Never raises, never blocks a batch."""
    if not NOTIFY.exists():
        return
    try:
        subprocess.run([sys.executable, str(NOTIFY), '--key', alert_key, '--min-hours', str(min_hours), message],
                       timeout=45, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except Exception:
        pass


def close_batch(batch):
    """Release what this batch left open in the guard. Best effort: never raises, tolerates an older guard."""
    try:
        done = subprocess.run([sys.executable, str(GUARD), 'close-batch', '--batch', batch], cwd=str(JH), timeout=60,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if done.returncode:
            print(f'[deepseek-runner] close-batch did not run cleanly (exit {done.returncode}).', file=sys.stderr)
    except Exception as exc:
        print('[deepseek-runner] close-batch failed: ' + type(exc).__name__, file=sys.stderr)


def opencode_home():
    """A private OpenCode config folder: the contact guard is the only plugin that can load.

    --pure had to go because it disables every plugin, the guard included. Without it OpenCode npm-installs its
    (types only) plugin kit into the config folder first, which hung here; listing the kit as present skips that."""
    folder = OPENCODE_HOME / 'opencode'
    (folder / 'node_modules').mkdir(parents=True, exist_ok=True)
    kit = {'dependencies': {'@opencode-ai/plugin': '1.18.25'}}
    (folder / 'package.json').write_text(json.dumps(kit))
    (folder / 'package-lock.json').write_text(json.dumps({'lockfileVersion': 3, 'packages': {'': kit}}))
    return str(OPENCODE_HOME)


def charge(state, batch_cap):
    """What the ledger books for a finished run. No finished step = nothing measured, nothing invented."""
    if state['steps'] == 0:
        return state['cost']
    clean = state['reason'] == 'completed' and state['code'] == 0 and not state['unmeasured']
    # Until provider-side reconciliation exists, an unclean or unmeasured run is charged at least its reservation.
    return state['cost'] if clean else max(state['cost'], batch_cap)


def alert_for(state, batch):
    """(alert key, text) when the candidate should know about a live batch that failed, else None."""
    if state['no_credit']:
        return ('jobhunter-no-credit', 'JobHunter is paused: the OpenRouter account is out of credit (HTTP 402). '
                                       'No applications go out until credit is added.')
    if state['reason'] in ('batch_budget', 'daily_budget'):
        return None
    if state['steps'] == 0:
        return ('jobhunter-zero-step', f"JobHunter batch {batch} stopped before doing anything (exit {state['code']}). "
                                       'Applications may be down; check the batch events log on the server.')
    if state['reason'] != 'completed' or state['code'] != 0:
        return ('jobhunter-batch-failed', f"JobHunter batch {batch} ended early ({state['reason']}, exit {state['code']}) "
                                          f"after {state['steps']} steps. Check the batch log on the server.")
    return None


def now_utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def today():
    return dt.datetime.now(PT).date().isoformat()


def ledger_rows():
    """Return (rows, corrupt). Any unreadable line or non-object row marks the ledger corrupt."""
    if not LEDGER.exists():
        return [], False
    rows, corrupt = [], False
    for line in LEDGER.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            corrupt = True
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            corrupt = True
    return rows, corrupt


def valid_amount(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def spent_today():
    """Today's measured spend plus open reservations. Fails closed (returns +inf) on any corrupt row
    or missing/boolean/non-numeric/negative/non-finite amount, so the daily cap can never fail open."""
    rows, corrupt = ledger_rows()
    if corrupt:
        return float('inf')
    finished = {r.get('runId') for r in rows if r.get('kind') == 'finish'}
    total = 0.0
    for r in rows:
        if r.get('day') != today():
            continue
        if r.get('kind') == 'finish':
            value = r.get('costUsd')
        elif r.get('kind') == 'start':
            if r.get('runId') in finished:
                continue
            value = r.get('reservedUsd')
        else:
            return float('inf')
        if not valid_amount(value):
            return float('inf')
        total += value
    return total


def append_ledger(row):
    with LEDGER.open('a') as f:
        f.write(json.dumps(row, allow_nan=False) + '\n')
        f.flush()
        os.fsync(f.fileno())


def child_setup(parent_pid):
    def setup():
        os.setpgrp()
        if ctypes.CDLL('libc.so.6', use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM) != 0:
            os._exit(4)
        if os.getppid() != parent_pid:  # parent died before prctl took effect
            os._exit(4)
    return setup


def mode_for(args):
    if args.shadow or os.environ.get('JOBHUNT_SHADOW') == '1':
        return 'shadow'
    try:
        mode = MODE_FILE.read_text().strip().lower()
    except OSError:
        mode = 'off'
    return mode if mode in ('off', 'shadow', 'live') else 'off'


def as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--prompt-file', required=True, type=Path)
    ap.add_argument('--batch', required=True)
    ap.add_argument('--shadow', action='store_true')
    args = ap.parse_args()

    mode = mode_for(args)
    if mode == 'off':
        print('DeepSeek runner is off (deepseek/MODE); batch skipped without spend.', file=sys.stderr)
        return 0
    batch_cap = as_float(os.environ.get('JOBHUNT_BATCH_USD', '1.00'))
    daily_cap = as_float(os.environ.get('JOBHUNT_DAILY_USD', '5.00'))
    wall_f = as_float(os.environ.get('JOBHUNT_WALL_SECONDS', '2580'))
    if not all(math.isfinite(v) and v > 0 for v in (batch_cap, daily_cap, wall_f)) or batch_cap > daily_cap:
        print('Setup error: budget/wall settings must be finite, positive and batch <= daily.', file=sys.stderr)
        return 4
    wall = int(wall_f)
    key = os.environ.get('OPENROUTER_API_KEY') or (KEYFILE.read_text() if KEYFILE.exists() else '')
    key = key.lstrip('﻿').strip()  # a Windows pipe can prepend a BOM
    opencode = shutil.which('opencode')
    if not key or not opencode:
        print('Setup error: missing OpenRouter key or opencode binary.', file=sys.stderr)
        return 4

    lock = LOCK.open('w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('Another DeepSeek run holds the lock; batch skipped.', file=sys.stderr)
        return 0
    began = False
    try:
        already = spent_today()
        if already + batch_cap > daily_cap:
            print(f'DeepSeek daily budget: {already:.2f} spent/reserved of {daily_cap:.2f} USD; batch skipped.',
                  file=sys.stderr)
            return 0
        key_ok, key_detail = preflight_key(key)
        left = account_credit(key) if key_ok else None
        if left is not None and left <= 0:
            key_ok, key_detail = False, f'the account is overdrawn by {-left:.2f} USD'
        if not key_ok:
            print(f'Setup error: OpenRouter refused the key or has no credit ({key_detail}); no budget reserved, batch skipped.',
                  file=sys.stderr)
            notify('jobhunter-key-rejected',
                   f'JobHunter is paused: OpenRouter refused its API key or is out of credit ({key_detail}). '
                   'No applications go out until the key works and has credit.')
            return 4
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so a stopped service still books and closes the batch
        began = True
        run_id = f'{args.batch}-{int(time.time())}'
        append_ledger({'kind': 'start', 'runId': run_id, 'at': now_utc(), 'day': today(), 'batch': args.batch,
                       'mode': mode, 'reservedUsd': batch_cap, 'model': 'deepseek/deepseek-v4.1-flash-1214'})

        prompt = args.prompt_file.read_text() + '\n' + ADDENDUM.read_text()
        if mode == 'shadow':
            prompt += '\n' + SHADOW_ADDENDUM.read_text()
        env = {k: v for k, v in os.environ.items()
               if k in ('PATH', 'HOME', 'DISPLAY', 'LANG', 'TERM', 'TZ') or k.startswith('JOBHUNT_')}
        env.update(OPENROUTER_API_KEY=key, OPENCODE_CONFIG_CONTENT=CONFIGS[mode].read_text(),
                   OPENCODE_DISABLE_AUTOUPDATE='true', OPENCODE_DISABLE_CLAUDE_CODE='true',
                   OPENCODE_DISABLE_PROJECT_CONFIG='true', XDG_CONFIG_HOME=opencode_home())
        events = RUNNER / 'logs' / f'{args.batch}-deepseek-events.jsonl'
        cmd = [opencode, 'run', '--agent', 'jobhunter', '--format', 'json',
               '--title', f'jobhunter {args.batch} {mode}', prompt]

        state = {'cost': 0.0, 'steps': 0, 'reason': 'completed', 'code': None, 'unmeasured': False, 'no_credit': False}
        texts = []
        proc = subprocess.Popen(cmd, cwd=str(JH), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, preexec_fn=child_setup(os.getpid()))

        def redact(text):
            return SECRET_RE.sub('sk-or-v1-<redacted>', text.replace(key, '<redacted>'))

        def pump_stderr():
            for err_line in proc.stderr:
                sys.stderr.write(redact(err_line))
                sys.stderr.flush()
        err_thread = threading.Thread(target=pump_stderr, daemon=True)
        err_thread.start()
        stopped = threading.Event()

        def kill_group(sig):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass

        def stop(why):
            if stopped.is_set():
                return
            stopped.set()
            state['reason'] = why
            kill_group(signal.SIGTERM)

            def hard_kill():
                time.sleep(KILL_GRACE_SECONDS)
                kill_group(signal.SIGKILL)  # unconditional: descendants may hold stdout after the leader exits
            threading.Thread(target=hard_kill, daemon=True).start()

        timer = threading.Timer(wall, stop, ['wall_clock'])
        timer.daemon = True
        timer.start()
        try:
            with events.open('a') as ev:
                for line in proc.stdout:
                    ev.write(redact(line))
                    ev.flush()
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    part = event.get('part') if isinstance(event.get('part'), dict) else {}
                    if event.get('type') == 'step_finish':
                        state['steps'] += 1
                        raw_cost = part.get('cost')
                        step_cost = float(raw_cost) if valid_amount(raw_cost) else 0.0
                        if not valid_amount(raw_cost):
                            state['unmeasured'] = True  # never trust a malformed cost; keep the reservation
                        else:
                            state['cost'] += step_cost
                        if state['cost'] >= batch_cap:
                            stop('batch_budget')
                        elif already + state['cost'] >= daily_cap:
                            stop('daily_budget')
                    elif event.get('type') == 'error':
                        error = event.get('error') if isinstance(event.get('error'), dict) else {}
                        data = error.get('data') if isinstance(error.get('data'), dict) else {}
                        state['no_credit'] = state['no_credit'] or data.get('statusCode') == 402
                    elif event.get('type') == 'text' and isinstance(part.get('text'), str):
                        texts.append(redact(part['text']))
        finally:
            timer.cancel()
            if sys.exc_info()[0] is not None:  # interrupted: do not leave the agent running unsupervised
                stop('interrupted')
            try:
                state['code'] = proc.wait(timeout=KILL_GRACE_SECONDS + 5)
            except subprocess.TimeoutExpired:
                kill_group(signal.SIGKILL)
                state['code'] = proc.wait()
            measured = state['cost']
            charged = charge(state, batch_cap)
            err_thread.join(timeout=5)
            append_ledger({'kind': 'finish', 'runId': run_id, 'at': now_utc(), 'day': today(), 'batch': args.batch,
                           'mode': mode, 'costUsd': round(charged, 6), 'measuredUsd': round(measured, 6), 'unmeasured': state['unmeasured'],
                           'steps': state['steps'], 'exit': state['code'], 'reason': state['reason']})
        alert = alert_for(state, args.batch) if mode == 'live' else None
        if alert:
            notify(*alert)
        print('\n'.join(texts[-5:]))
        print(f"[deepseek-runner] batch={args.batch} mode={mode} steps={state['steps']} "
              f"costUsd={state['cost']:.4f} reason={state['reason']} exit={state['code']}", file=sys.stderr)
        if state['reason'] in ('batch_budget', 'daily_budget'):
            return 0
        if state['reason'] == 'wall_clock':
            return 124
        return state['code'] or 0
    finally:
        if began and mode == 'live':
            close_batch(args.batch)
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


if __name__ == '__main__':
    sys.exit(main())
