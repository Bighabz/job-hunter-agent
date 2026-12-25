"""Run a bounded application batch with durable logs and a reusable external queue."""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from external_guard import Guard, key, linkedin, linkedin_allowed, clean_url
import scan_portals as sp

RUNNER=Path('/home/clawd/me/job-autopilot')
SCRIPTS=Path(__file__).resolve().parent
APPS=SCRIPTS.parent/'applications'
SCAN_SECONDS=780             # service limit 3600 = this + the runner's 2700 and a margin
MAX_SNAPSHOT_SECONDS=86400


def lane_ok(job,lanes,floor):
    """Policy gate (the candidate, 2026-11-20): a queued job must sit in an approved lane and meet the grade floor.

    The lane must be proven by the job TITLE (scan field title_tracks). Tags also record lanes that
    only matched somewhere in the description, which is keyword soup and not evidence of fit.
    lanes: set of track tags from external_policy.json required_track_tags (empty set = no lane gate).
    floor: numeric grade floor from scan_portals.GRADE_ORDER (0 = no grade gate).
    """
    if lanes and not lanes.intersection(job.get('title_tracks') or []):
        # best_fit.py also accepts support and entry-level AI titles that carry no tag; without a tag the grade runs one step low
        import best_fit
        if (job.get('fit') or {}).get('verdict') not in ('apply','stretch') or not best_fit.extra_lane(job.get('title','')):return False
        floor=min(floor,sp.GRADE_ORDER['C'])
    return sp.GRADE_ORDER.get(job.get('grade','F'),0)>=floor


def cap_per_company(queue,cap):
    """Keep at most `cap` queued jobs per employer, in queue order (cap <= 0 keeps everything).

    The guard already refuses a third application to one employer in a day, so extra postings
    from one company only crowd other employers out of the batch."""
    if cap<=0:return list(queue)
    kept,counts=[],{}
    for job in queue:
        name=str(job.get('company','')).casefold()
        if counts.get(name,0)<cap:
            kept.append(job);counts[name]=counts.get(name,0)+1
    return kept


def best_fit_ok(job,policy):
    """the candidate, 2026-12-23: only the best jobs. Unscored jobs are refused, never assumed good."""
    if not policy.get('best_fit_required'):return True
    return (job.get('fit') or {}).get('verdict') in ('apply','stretch')


def cap_stretch(queue,left):
    """Stretch jobs go last, and only as many as today's allowance."""
    is_stretch=lambda j:(j.get('fit') or {}).get('verdict')=='stretch'
    return [j for j in queue if not is_stretch(j)]+[j for j in queue if is_stretch(j)][:max(0,left)]


def forms_he_must_do(queue,limit=60):
    """Hold back forms with an agreement, a human check, an account or his own words; they wait in _needs_candidate.json."""
    import form_check
    store=form_check.load();kept=[]
    for n,job in enumerate(queue):
        if n<limit and form_check.check(job,store):continue
        kept.append(job)
    form_check.save(store)
    return kept


def refresh_scan(out,snapshot):
    """Scan the job boards. A slow or failed scan leaves the last snapshot in use (it crashed the batch on 2026-12-23)."""
    try:
        subprocess.run(['python3',str(SCRIPTS/'scan_portals.py'),'--all','--min-grade','C'],stdout=out,stderr=subprocess.STDOUT,timeout=SCAN_SECONDS,check=False)
    except subprocess.TimeoutExpired:
        out.write(f'\nScan stopped after {SCAN_SECONDS} seconds; finished boards stay cached and the last snapshot is used.\n')
    if snapshot.exists() and time.time()-snapshot.stat().st_mtime>MAX_SNAPSHOT_SECONDS:
        out.write('The last snapshot is more than a day old; no job is queued from it.\n')
        return False
    return True


def rank_key(job):
    """Best-fit score first when there is one. Then IT support, security operations, administration, security systems, applied AI, then the rest.

    Inside each family: nearby first, then 0-1 required years, unstated, 2 years, then grade score."""
    family=job.get('family') or sp.job_family(job.get('title',''))
    years=job.get('required_years')
    band=1 if years is None else 0 if years<=1 else 2
    return (-(job.get('fit') or {}).get('score',0),sp.FAMILIES.index(family),not job.get('is_local'),band,-job.get('score',0))


def build_queue(guard,data,batch):
    """Every open, approved, not-yet-tried job from the scan, best first."""
    queue=[]
    config=sp.load_config()
    inc=config['filters']['include'];exc=config['filters']['exclude']
    applied=sp.load_applied_index();triaged=sp.load_triaged_index()
    triaged_linkedin = {key(url) for url in triaged if linkedin(url)}
    queued_linkedin = set()
    lanes=set(guard.policy.get('required_track_tags') or [])
    floor=sp.GRADE_ORDER.get(str(guard.policy.get('min_grade','F')).upper(),0)
    for job in data.get('jobs',[]):
        if not lane_ok(job,lanes,floor) or not best_fit_ok(job,guard.policy):continue
        url = clean_url(job.get('url',''))      # no '&': the applier's shell rules refuse it
        job = dict(job, url=url)
        is_linkedin = linkedin(url)
        if (is_linkedin and not linkedin_allowed(guard.policy)) or not job.get('submittable',True):continue
        job_key = key(url) if is_linkedin else None
        if is_linkedin and (job_key is None or job_key in triaged_linkedin or job_key in queued_linkedin):continue
        if not sp.title_ok(job.get('title',''),inc,exc):continue
        if sp.already_applied(job,applied) or (not is_linkedin and sp.canonical_job_url(url) in triaged and guard.retry_row(url) is None):continue
        decision=guard.check(url,job.get('company',''),batch)
        if decision.startswith('STOP:'):continue
        if hasattr(guard,'applied_before') and guard.applied_before(url,job.get('company',''),job.get('title','')):continue
        queue.append(job)
        if is_linkedin:queued_linkedin.add(job_key)
    queue.sort(key=rank_key)                # rank first, then cap per employer
    if guard.policy.get('form_check'):queue=forms_he_must_do(queue)
    queue=cap_per_company(queue,int(guard.policy.get('per_employer_daily_limit') or 0))
    return cap_stretch(queue,guard.stretch_left() if hasattr(guard,'stretch_left') else 0)


def dry_run():
    """Rank the saved scan and write only the preview file. No lock, no scan, no runner, no spending."""
    data=json.loads((APPS/'_scan_results_latest.json').read_text())
    queue=build_queue(Guard(),data,'preview')
    target=APPS/'_external_queue_preview.json';tmp=target.with_suffix('.tmp')
    tmp.write_text(json.dumps({'preview':True,'scanned_at':data.get('scanned_at'),'jobs':queue},indent=2));tmp.replace(target)
    print(json.dumps({'preview':str(target),'queued':len(queue)}))
    return 0


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dry-run',action='store_true',help='write _external_queue_preview.json and exit')
    if ap.parse_args(argv or []).dry_run:return dry_run()
    with (RUNNER/'batch.lock').open('w') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:print('Another application batch is active.');return 0
        guard=Guard()
        if guard.status()['remaining']==0:
            print(json.dumps(guard.status()));return 0
        batch=dt.datetime.now().strftime('%Y%m%d-%H%M%S')
        logs=RUNNER/'logs';logs.mkdir(exist_ok=True)
        snapshot=APPS/'_scan_results_latest.json'
        changed=max((SCRIPTS/name).stat().st_mtime for name in ('portals.yml','fit_profile.json','best_fit.py') if (SCRIPTS/name).exists())
        config_changed = snapshot.exists() and changed > snapshot.stat().st_mtime
        usable=True
        if not snapshot.exists() or config_changed or time.time()-snapshot.stat().st_mtime>14400:
            with (logs/(batch+'-discovery.log')).open('w') as out:
                usable=refresh_scan(out,snapshot)
        try:data=json.loads(snapshot.read_text())
        except (OSError,ValueError):data={'jobs':[]}
        if not usable:data={'jobs':[]}
        queue=build_queue(guard,data,batch)
        (APPS/'_external_queue_current.json').write_text(json.dumps({'batch':batch,'progress':guard.status(batch),'jobs':queue},indent=2))
        env=os.environ.copy();env['JOBHUNT_BATCH_ID']=batch;env['JOBHUNT_APPLICATIONS']=str(APPS)
        env['DISPLAY']=':99'
        stdout=logs/(batch+'-applications.txt');stderr=logs/(batch+'-stderr.txt')
        prompt=(RUNNER/'prompt-vps.md').read_text()
        # Always load the candidate's permanent recording instruction for this run.
        prompt+='\n'+(SCRIPTS/'INTERVIEW-QA.md').read_text()+'\n'
        opus=os.environ.get('JOBHUNT_RUNNER','deepseek')=='opus'
        if opus:  # the DeepSeek runtime has no Gmail connector; its addendum covers email codes
            prompt+='\n'+(SCRIPTS/'GMAIL-WORKFLOW.md').read_text()+'\n'
            prompt+='\nRun Gmail workflow commands from '+str(SCRIPTS.parent)+' for candidate directory '+str(APPS)+'.\n'
        try:  # the candidate's own answers: refreshed before every batch; a failure here must never stop a batch
            import answers_cli
            prompt+="\nthe candidate's approved answers in his own words: "+str(answers_cli.export(APPS))+'. Read that file before filling any form.\n'
        except Exception as exc:
            prompt+='\nThe approved-answers file could not be refreshed ('+type(exc).__name__+'); use the profile, resume and policy only.\n'
        prompt+='\nRuntime batch: '+batch+'\nProgress before batch: '+json.dumps(guard.status(batch))+'\n'
        code=0
        with stdout.open('w') as out,stderr.open('w') as err:
            try:
                if os.environ.get('JOBHUNT_RUNNER','deepseek')=='opus':
                    cmd=['claude','--chrome','--model','opus','-p',prompt]
                else:
                    pf=logs/(batch+'-prompt.md');pf.write_text(prompt)
                    cmd=['python3',str(RUNNER/'deepseek'/'run_deepseek.py'),'--prompt-file',str(pf),'--batch',batch]+(['--shadow'] if os.environ.get('JOBHUNT_SHADOW')=='1' else [])
                r=subprocess.run(cmd,cwd=RUNNER,env=env,stdout=out,stderr=err,stdin=subprocess.DEVNULL,timeout=2700)
                code=r.returncode
            except subprocess.TimeoutExpired:
                code=124;err.write('Bounded batch timeout; unresolved reservations remain protected from duplicate submission.\n')
        shutil.copy2(stdout,logs/'last-output.txt');shutil.copy2(stderr,logs/'last-stderr.txt')
        status=Guard().status(batch)
        (APPS/'_external_daily_progress.json').write_text(json.dumps(status,indent=2))
        with (logs/'history.log').open('a') as history:history.write(f'{dt.datetime.now().isoformat()} batch={batch} exit={code} confirmed={status["confirmed"]}/{status["target"]}\n')
        print(json.dumps(status))
        return code

if __name__=='__main__':raise SystemExit(main(sys.argv[1:]))
