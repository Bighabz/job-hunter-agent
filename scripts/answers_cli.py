#!/usr/bin/env python3
"""the candidate's own answers to employer questions: save them, list them, and export them for the applier.

    python3 scripts/answers_cli.py add --question "Why this role?" --answer "..."   # save or replace
    python3 scripts/answers_cli.py list
    python3 scripts/answers_cli.py export     # writes applications/_answer_bank_approved.md

The answers live in the existing answer bank (applications/_dashboard.sqlite3, see answer_bank.py).
Until 2026-11-20 nothing could read that bank during a DeepSeek batch, so it was never used. The
export is a plain file the batch prompt points at; external_batch.py refreshes it before each run.
"""
import argparse
import ast
import os
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import answer_bank  # noqa: E402

APPS = Path(os.environ.get('JOBHUNT_APPLICATIONS', str(HERE.parent / 'applications')))
EXPORT_NAME = '_answer_bank_approved.md'
HEADER = ('# Approved answers in the candidate\'s own words\n\n'
          'When a form question means the same thing as a question below, enter that answer exactly as written.\n'
          'Do not shorten, extend or reword it. If the form field cannot hold it (a dropdown, a number box, a\n'
          'character limit), choose the option that says the same thing, or skip the application and record the\n'
          'question. A question that is not listed here still needs a source in the profile, resume or policy.\n')


def parse_options(text):
    """The form's choices as a list: JobHunter writes them as "A | B | C" or as a Python-style list."""
    text = (text or '').strip()
    if not text:
        return []
    if text.startswith('['):
        try:
            value = ast.literal_eval(text)
            if isinstance(value, (list, tuple)):
                return [str(v).strip() for v in value if str(v).strip()]
        except (ValueError, SyntaxError):
            pass
    return [part.strip() for part in text.split(' | ') if part.strip()]


def option_text(question, options, answer):
    """Turn a bare letter such as "B" into the words of that choice; anything else comes back unchanged.

    Only explicit labels count ("B) LinkedIn", "B = yes", or "answer B to skip" in the question): never a guess."""
    match = re.fullmatch(r'\(?([A-Za-z])[).:]?', (answer or '').strip())
    if not match:
        return answer
    letter = match.group(1).upper()
    for option in parse_options(options):
        label = re.match(r'\(?([A-Z])\s*(?:[).:=]|-\s)\s*(\S.*)$', option, re.S)
        if label and label.group(1) == letter:
            return label.group(2).strip()
    told = re.findall(rf'\b(?:answer|choose|reply|pick|select|or)\s+{letter}\s+(?:to|for|if)\s+(.+?)(?=,?\s+or\s+(?:\w+\s+)?[A-Z]\b|[.;?!](?:\s|$)|$)',
                      question or '', re.S | re.I)
    return told[-1].strip(' ,') if told else answer


def saved_options(root):
    """question id -> the choices JobHunter saw on the form. Read-only; an absent or unreadable file means none."""
    path = Path(root) / '_questions.sqlite3'
    if not path.exists():
        return {}
    try:
        db = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True, timeout=10)
        try:
            return dict(db.execute('SELECT qid, options FROM questions'))
        finally:
            db.close()
    except sqlite3.Error:
        return {}


def add(root, question, answer, options=None):
    """Save a new answer or replace the existing one for the same question. Returns the saved version number."""
    if options is None:
        options = saved_options(root).get(answer_bank.question_id(question), '')
    answer = option_text(question, options, answer)
    current = answer_bank.all_answers(root).get(answer_bank.question_id(question))
    return answer_bank.save(root, question, answer, True, current['version'] if current else 0)['version']


def render(root):
    """The export text: every enabled answer, in the order saved."""
    rows = sorted((r for r in answer_bank.all_answers(root).values() if r['enabled']), key=lambda r: r['updated_at'])
    if not rows:
        return HEADER + '\n(No approved answers have been saved yet.)\n'
    options = saved_options(root)
    return HEADER + ''.join(f"\n## {r['question'].strip()}\n\n"
                            f"{option_text(r['question'], options.get(r['question_id'], ''), r['answer']).strip()}\n" for r in rows)


def export(root):
    path = Path(root) / EXPORT_NAME
    path.write_text(render(root), encoding='utf-8')
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="the candidate's own answers to employer questions.")
    sub = parser.add_subparsers(dest='action', required=True)
    adder = sub.add_parser('add')
    adder.add_argument('--question', required=True)
    adder.add_argument('--answer', required=True)
    sub.add_parser('list')
    sub.add_parser('export')
    args = parser.parse_args(argv)
    if args.action == 'add':
        print('saved, version', add(APPS, args.question, args.answer))
        print('exported to', export(APPS))
    elif args.action == 'list':
        print(render(APPS))
    else:
        print('exported to', export(APPS))
    return 0


if __name__ == '__main__':
    sys.exit(main())
