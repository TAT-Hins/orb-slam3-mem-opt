#!/usr/bin/env python3
"""Approved nine-arm repetition; reuse common collectors, metrics and observers.

Every native attempt is immutable. Atomic checkpoints and partial reports are
written after each attempt, before the next process starts. Approved makeup
adds new IDs without replacing or deleting earlier attempts.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import time

sys.dont_write_bytecode = True
from paths import ROOT, LAB, REPO, require_root
from audit_study import audit, digest, common_inputs
from observation_analysis import export as observation_export
from supplement_study import aggregate, PLOT_METRICS, reuse_runtime_build
from trajectory_and_memory_reference import strict_rows, percentiles

GROUPS = ('baseline', 'V', 'I', 'V+I', 'P', 'P+G', 'P+D', 'P+B', 'P+G+D+B')
STARTUP = ('vocabulary_load', 'database_construct', 'system_construct')
OPERATIONS = ('frame_bow', 'keyframe_bow', 'db_add', 'db_erase', 'db_clear', 'db_clearMap',
              'db_DetectLoopCandidates', 'db_DetectCandidates', 'db_DetectBestCandidates',
              'db_DetectNBestCandidates', 'db_DetectRelocalizationCandidates',
              'relocalization', 'place_recognition', 'geometric_verification',
              'loop_correction', 'map_merge', 'map_merge_inertial')
RESOURCES = {'user_ticks': ('user_cpu_s', 's'), 'system_ticks': ('system_cpu_s', 's'),
             'minor_faults': ('minor_faults', 'faults'), 'major_faults': ('major_faults', 'faults'),
             'rchar': ('logical_read_mib', 'MiB'), 'read_bytes': ('storage_read_mib', 'MiB'),
             'syscr': ('read_calls', 'calls'), 'write_bytes': ('storage_write_mib', 'MiB'),
             'memory_psi_some_us': ('host_psi_some_s', 's'),
             'memory_psi_full_us': ('host_psi_full_s', 's')}


def atomic_bytes(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.pending')
    with temp.open('wb') as stream:
        stream.write(data); stream.flush(); os.fsync(stream.fileno())
    os.replace(str(temp), str(path))
    fd = os.open(str(path.parent), os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)


def save(path, value):
    atomic_bytes(path, (json.dumps(value, indent=2, sort_keys=True, allow_nan=False)+'\n').encode())


def table(path, rows, fields=None):
    fields = fields or list(dict.fromkeys(k for row in rows for k in row))
    if not fields: fields = ['unavailable_reason']
    stream = io.StringIO(newline=''); writer = csv.DictWriter(stream, fields)
    writer.writeheader(); writer.writerows(rows)
    atomic_bytes(path, stream.getvalue().encode())


def git(*args):
    return subprocess.check_output(['git']+list(args), cwd=str(REPO)).decode().strip()


def event(kind, **kwargs):
    row = dict(kind=kind, utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), **kwargs)
    with (ROOT/'workflow.jsonl').open('a') as stream:
        stream.write(json.dumps(row, sort_keys=True)+'\n'); stream.flush(); os.fsync(stream.fileno())
    print(json.dumps(row, sort_keys=True), flush=True)


def rows(path):
    with Path(path).open() as stream: return list(csv.DictReader(stream))


def summary_rows(points):
    groups = list(dict.fromkeys(p['group'] for p in points)); result = []
    for group in groups:
        subset = [p for p in points if p['group']==group]
        for metric in sorted(set(p['metric'] for p in subset)):
            items = [p for p in subset if p['metric']==metric]
            eligible = [p['value'] for p in items if p['included']]
            result.append(dict(group=group, metric=metric, unit=items[0]['unit'],
                attempted=len(items), n=len(eligible), mean=statistics.mean(eligible) if eligible else None,
                sd=statistics.stdev(eligible) if len(eligible)>1 else None,
                min=min(eligible) if eligible else None, max=max(eligible) if eligible else None,
                excluded_runs=';'.join(p['run'] for p in items if not p['included'])))
    return result


def observation_points(record, observation, run):
    """Per-run numbers first; operation populations are never pooled as repeats."""
    points=[]; core=list(record['core_reasons']); issues=observation['issues']
    fatal=[x for x in issues if x not in ('unfinished_scopes',)]
    unfinished={x[0] for x in observation.get('unfinished_scopes',[])}
    raw=rows(run/'profile_observations.csv') if (run/'profile_observations.csv').exists() else []
    stream_valid=bool(raw) and not any(x.startswith('observations:') for x in issues)
    if not stream_valid:fatal=fatal+['unavailable_observation_stream']
    def add(metric, value, unit, reason=(), diagnostic=False):
        reasons=sorted(set(([] if diagnostic else core)+list(reason)))
        if value is None or not math.isfinite(float(value)):
            value=None;reasons=sorted(set(reasons+['unavailable']))
        points.append(dict(group=record['group'],run=record['run'],repeat=record['repeat'],
            metric=metric,value=value,unit=unit,included=not reasons,reasons=';'.join(reasons)))
    for kind in STARTUP+OPERATIONS:
        stages=observation.get('stages',{}).get(kind,[])
        reason=fatal+(['unfinished_scope'] if kind in unfinished else [])
        p=percentiles([x['latency_ms'] for x in stages])
        add(kind+'__operations',len(stages) if stream_valid else None,'operations',reason)
        for name in ('mean_ms','p95_ms','p99_ms'):
            add(kind+'__'+name,p[name],'ms',reason+([] if stages else ['not_exercised']))
        if kind in STARTUP:
            for field,unit,scale in [('user_s','s',1),('system_s','s',1),
                    ('minor_faults','faults',1),('major_faults','faults',1),
                    ('rchar','MiB logical',1048576),('read_bytes','MiB storage',1048576),('syscr','calls',1),
                    ('rss_kib_sampled_peak','MiB sampled',1024),('pss_kib_sampled_peak','MiB sampled',1024)]:
                value=stages[0].get(field) if len(stages)==1 else None
                add(kind+'__'+field,value/scale if value is not None else None,unit,reason)
        if kind in ('frame_bow','keyframe_bow'):
            for field,label in [('count','descriptors'),('auxiliary','bow_words')]:
                add(kind+'__'+label+'_mean',statistics.mean(x[field] for x in stages) if stages else None,'count',reason)
    lost=[int(x['lost_rows']) for x in raw if x.get('lost_rows') not in ('',None)]
    add('observer__lost_rows',max(lost) if lost else None,'rows',diagnostic=True)
    add('observer__unfinished_scopes',sum(x[-1] for x in observation.get('unfinished_scopes',[])) if raw else None,'scopes',diagnostic=True)
    tracking=observation.get('tracking',{}); states=tracking.get('state_counts',{})
    for state,name in [('0','no_images'),('1','not_initialized'),('2','ok'),('3','recently_lost'),('4','lost'),('5','ok_klt')]:
        add('tracking__'+name+'_frames',int(states.get(state,0)) if states else None,'frames',fatal)
    add('tracking__deadline_overruns',tracking.get('deadline_overruns'),'calls',fatal)
    add('tracking__state_episodes',len(tracking.get('episodes',[])) if tracking else None,'episodes',fatal)
    for kind in ('input_complete','main_return','lm_run_return','lc_run_return'):
        add(kind+'__count',sum(x['kind']==kind for x in raw) if raw else None,'events',diagnostic=True)
    for kind in ('shutdown_lm_finished','shutdown_lc_finished','shutdown_gba_running','lc_exit_queue'):
        found=[int(x['count']) for x in raw if x['kind']==kind]
        add(kind+'__value',found[-1] if len(found)==1 else None,'reported state/count',fatal,diagnostic=True)
    results=observation.get('diagnostic_results',[])
    for category in ('loop','merge','result'):
        found=[int(x['count']) for x in results if x['kind'].startswith('db_') and x['kind'].endswith('_'+category)]
        add('candidate_'+category+'__mean',statistics.mean(found) if found else None,'candidates',fatal+([] if found else ['not_exercised']))
    scores=[]
    for x in results:
        if x['kind'].startswith('db_') and x['kind'].endswith('_score'):
            value=struct.unpack('<f',struct.pack('<I',int(x['digest'])))[0]
            if not math.isfinite(value):fatal=fatal+['nonfinite_score']
            else:scores.append(value)
    p=percentiles(scores)
    for name in ('mean_ms','p95_ms'):
        add('candidate_score__'+name.replace('_ms',''),p[name],'score',fatal+([] if scores else ['not_exercised']))
    resource=rows(run/'profile_resources.csv') if (run/'profile_resources.csv').exists() else []
    meta=json.loads((run/'metadata.json').read_text()); ticks=meta['host']['clock_ticks']
    for field,(label,unit) in RESOURCES.items():
        selected=[x for x in resource if x.get(field) not in ('',None)]
        scale=ticks if field.endswith('_ticks') else 1048576 if unit=='MiB' else 1000000 if field.startswith('memory_psi') else 1
        value=(float(selected[-1][field])-float(selected[0][field]))/scale if len(selected)>1 else None
        reason=['counter_unavailable'] if value is None else ['counter_reset'] if value<0 else []
        add('resource__'+label,value,unit,fatal+reason)
    return points


def verify_configuration(run, config, plan):
    meta=json.loads((run/'metadata.json').read_text()); problems=[]
    for key,want in [('source_commit',config['commit']),('switches',config['switches']),
                     ('mode',config['mode']),('build','Release'),('interval_s',.1),
                     ('pss_interval_s',1.),('timeout_s',1200),('cache_state','warm')]:
        if meta.get(key)!=want:problems.append('configuration:'+key)
    for k,v in dict(plan['environment'],ORB_PROFILE_DETAIL='1').items():
        if meta['environment'].get(k)!=v:problems.append('environment:'+k)
    if meta['environment'].get('LD_PRELOAD') or meta['environment'].get('GLIBC_TUNABLES'):problems.append('allocator_override')
    manifest=json.loads((Path(meta['build_dir'])/'build-manifest.json').read_text())
    if manifest.get('validated_source_commit',manifest['commit'])!=config['commit']:problems.append('build_source_commit')
    for name,sha in manifest['sha256'].items():
        if digest(Path(meta['build_dir'])/name)!=sha:problems.append('build_artifact:'+name)
    cache=(Path(meta['build_dir'])/'CMakeCache.txt').read_text()
    for k,v in dict(profiler=True,asan=False,**config['switches']).items():
        macro='ORB_DBOW_'+k[5:].upper() if k.startswith('dbow_') else 'ORB_KF_'+k.upper()
        if macro+':BOOL='+('ON' if v else 'OFF') not in cache:problems.append('macro:'+macro)
    return problems


def checkpoint(entry, plan):
    run=ROOT/'runs'/entry['run'];dest=ROOT/'checkpoints/runs'/entry['run']
    marker=dest/'complete.json'
    if marker.exists():
        saved=json.loads(marker.read_text())
        if set(saved['raw_sha256'])!={str(f.relative_to(run)) for f in run.rglob('*') if f.is_file()}:
            raise ValueError('Completed raw file set changed: '+str(run))
        for name,sha in saved['raw_sha256'].items():
            if digest(run/name)!=sha:raise ValueError('Changed completed raw file: '+str(run/name))
        return json.loads((dest/'audit.json').read_text())
    if not (run/'summary.json').exists():
        return interrupted_checkpoint(entry,plan,run,dest)
    config=plan['configuration'][entry['group']]
    baseline=json.loads((ROOT/'runs/baseline_r1/metadata.json').read_text())['input_sha256']
    record=audit(run,baseline);problems=verify_configuration(run,config,plan)+record['summary_disagreement']
    record['core_reasons']=sorted(set(record['core_reasons']+problems))
    for m in record['metric_reasons']:
        record['metric_reasons'][m]=sorted(set(record['metric_reasons'][m]+problems))
    record.update(label=entry['group'],path=str(run),source_commit=config['commit'])
    record['binary_source_commit']=json.loads((ROOT/'builds'/config['build_id']/'build-manifest.json').read_text())['commit']
    dest.mkdir(parents=True,exist_ok=True)
    # Export into a fresh attempt-specific revision after an interrupted analysis.
    revision=1
    while (dest/('observation-'+str(revision))).exists():revision+=1
    observation_dir=dest/('observation-'+str(revision))
    obs=observation_export(run,observation_dir,plots=False)
    points=observation_points(record,obs,run)
    save(dest/'audit.json',record);save(dest/'observation-points.json',points)
    table(dest/'observation-points.csv',points)
    hashes={str(f.relative_to(run)):digest(f) for f in sorted(run.rglob('*')) if f.is_file()}
    save(marker,dict(raw_sha256=hashes,observation_dir=str(observation_dir),
                     native_return_code=record['return_code'],core_reasons=record['core_reasons']))
    event('attempt_checkpoint',run=entry['run'],return_code=record['return_code'],
          core_reasons=record['core_reasons'],observation_issues=obs['issues'])
    return record


def load_records(plan):
    result=[]
    for e in plan['schedule']:
        dest=ROOT/'checkpoints/runs'/e['run']
        if (dest/'complete.json').exists():result.append(json.loads((dest/'audit.json').read_text()))
    order={g:i for i,g in enumerate(GROUPS)}
    return sorted(result,key=lambda r:(order[r['group']],r['repeat']))


def interrupted_checkpoint(entry,plan,run,dest):
    """Do not invent an exit status, lifetime HWM or whole-run mean after a kill."""
    evidence=ROOT/'checkpoints/interruptions'/(entry['run']+'.json')
    if not evidence.exists():raise ValueError('Unknown active/incomplete attempt; inspect before continuing: '+str(run))
    template=json.loads((ROOT/'checkpoints/runs/baseline_r1/audit.json').read_text())
    meta=json.loads((run/'metadata.json').read_text());cfg=plan['configuration'][entry['group']]
    metrics={m:None for m in template['metrics']};reasons={m:['interrupted_unknown_exit','unavailable'] for m in metrics}
    errors=[]
    try:tracking=strict_rows(run/'profile_tracking.csv',('frame','start_monotonic_s','end_monotonic_s'))
    except (OSError,ValueError) as error:tracking=[];errors.append('tracking:'+str(error))
    if tracking:
        metrics['processed_frames']=len(tracking);reasons['processed_frames']=[]
        window=[float(tracking[0]['start_monotonic_s']),float(tracking[-1]['end_monotonic_s'])]
    else:window=[None,None]
    metrics['background_verified']=0;reasons['background_verified']=[]
    record=dict(run=entry['run'],group=entry['group'],label=entry['group'],repeat=entry['repeat'],
        build='Release',mode=cfg['mode'],return_code=None,core_reasons=['interrupted_unknown_exit'],
        background_reasons=['background_completion_unverified_after_interruption'],file_issues=errors,
        summary_disagreement=[],strict_original_valid=False,strict_original_reasons=['interrupted_unknown_exit'],
        metrics=metrics,metric_reasons=reasons,units=template['units'],frame_window=window,
        path=str(run),source_commit=meta['source_commit'],binary_source_commit=json.loads((ROOT/'builds'/cfg['build_id']/'build-manifest.json').read_text())['commit'])
    exemplar=json.loads((ROOT/'checkpoints/runs/baseline_r1/observation-points.json').read_text())
    points=[dict(group=entry['group'],run=entry['run'],repeat=entry['repeat'],metric=x['metric'],unit=x['unit'],
                 value=None,included=False,reasons='interrupted_unknown_exit;unavailable') for x in exemplar]
    dest.mkdir(parents=True,exist_ok=True);obsdir=dest/'interrupted-observations';obsdir.mkdir(exist_ok=True)
    save(obsdir/'audit.json',dict(available=False,issues=['interrupted_unknown_exit'],stages={},tracking={},
         note='Partial raw data retained; no complete-run values or native exit fabricated.'))
    save(dest/'audit.json',record);save(dest/'observation-points.json',points);table(dest/'observation-points.csv',points)
    hashes={str(f.relative_to(run)):digest(f) for f in run.rglob('*') if f.is_file()}
    save(dest/'complete.json',dict(raw_sha256=hashes,observation_dir=str(obsdir),native_return_code=None,
         core_reasons=record['core_reasons'],interrupted=True,evidence=str(evidence)))
    event('interrupted_attempt_checkpoint',run=entry['run'],recorded_tracking_rows=len(tracking),native_exit=None)
    return record


def valid_counts(records,primary):
    return {g:sum(r['group']==g and not r['core_reasons'] and r['return_code']==0 and
                 r['metrics'].get('processed_frames')==3682 and all(not r['metric_reasons'].get(m,['missing']) for m in primary)
                 for r in records) for g in GROUPS}


def makeups(original):
    policy=json.loads((ROOT/'supplement-policy.json').read_text())
    if not policy.get('approved'):raise ValueError('Supplement approval is required')
    path=ROOT/'makeup-plan.json';plan=json.loads(path.read_text()) if path.exists() else original
    workflow(plan);records,summary,points=publish_partial(plan)
    snapshot=ROOT/'original-45'
    if not (snapshot/'complete.json').exists():
        # This snapshot is captured before the first added process, never rerun.
        if len(records)!=45:raise ValueError('Original snapshot missing before makeup')
        import shutil
        snapshot.mkdir(exist_ok=True)
        for name in ('report.md','report-zh.md','state.json'):shutil.copy2(str(ROOT/name),str(snapshot/name))
        (snapshot/'analysis').mkdir(exist_ok=True)
        for f in (ROOT/'analysis').glob('*'):
            if f.is_file():shutil.copy2(str(f),str(snapshot/'analysis'/f.name))
        save(snapshot/'complete.json',dict(attempts=45,source_plan_sha256=digest(ROOT/'plan.json'),
             note='Original fixed schedule only; failures and all quality reasons retained.'))
    while True:
        counts=valid_counts(records,policy['primary_metrics'])
        save(ROOT/'supplement-state.json',dict(target=policy['target_valid_repeats_per_group'],valid_counts=counts,
             total_attempts=len(records),complete=all(n>=policy['target_valid_repeats_per_group'] for n in counts.values())))
        deficit=[g for g in GROUPS if counts[g]<policy['target_valid_repeats_per_group']]
        if not deficit:break
        # One balanced round across deficient arms, preserving every prior attempt.
        for g in deficit:
            repetition=1+max(e['repeat'] for e in plan['schedule'] if e['group']==g)
            entry=dict(group=g,repeat=repetition,run=plan['configuration'][g]['build_id']+'_r'+str(repetition),
                       phase='makeup',reason='Fewer than five joint primary-quality repetitions')
            plan['schedule'].append(entry)
        plan['supplemental_target']=policy['target_valid_repeats_per_group'];plan['primary_metrics']=policy['primary_metrics']
        save(path,plan);event('makeup_round_scheduled',deficits=deficit,valid_counts=counts,total_scheduled=len(plan['schedule']))
        workflow(plan);records,summary,points=publish_partial(plan)
    event('makeup_complete',attempts=len(records),valid_counts=counts)
    return plan,records,summary,points


def publish_partial(plan):
    records=load_records(plan);summary=aggregate(records)
    table(ROOT/'analysis/summary.csv',summary)
    points=[];flat=[]
    for r in records:
        points+=json.loads((ROOT/'checkpoints/runs'/r['run']/'observation-points.json').read_text())
        for m,v in r['metrics'].items():
            flat.append(dict(group=r['group'],run=r['run'],repeat=r['repeat'],metric=m,value=v,
                included=not r['metric_reasons'][m],unit=r['units'][m],reasons=';'.join(r['metric_reasons'][m])))
    table(ROOT/'analysis/metrics_long.csv',flat);table(ROOT/'analysis/observation_metrics_long.csv',points)
    table(ROOT/'analysis/observation_summary.csv',summary_rows(points))
    table(ROOT/'analysis/exclusions.csv',[x for x in flat+points if not x['included']])
    save(ROOT/'analysis/audit.json',records)
    table(ROOT/'analysis/per_run.csv',[dict(group=r['group'],run=r['run'],return_code=r['return_code'],
        core_reasons=';'.join(r['core_reasons']),background_reasons=';'.join(r['background_reasons']),**r['metrics']) for r in records])
    completed={g:sum(r['group']==g for r in records) for g in GROUPS}
    qualified=valid_counts(records,plan.get('primary_metrics',[]))
    done=all(n>=plan['supplemental_target'] for n in qualified.values()) if plan.get('supplemental_target') else len(records)==len(plan['schedule'])
    save(ROOT/'state.json',dict(phase='complete' if done else 'collecting',original_planned_attempts=45,
         approved_attempts=len(plan['schedule']),completed_attempts=[r['run'] for r in records],group_counts=completed,
         valid_group_counts=qualified,complete_groups=[g for g in GROUPS if qualified[g]>=5]))
    reports(records,summary,plan,ROOT)
    for g in GROUPS:
        subset=[r for r in records if r['group']==g]
        if not subset:continue
        dest=ROOT/'checkpoints/groups'/plan['configuration'][g]['build_id']/('n'+str(len(subset)))
        if not (dest/'complete.json').exists():
            reports(subset,[s for s in summary if s['group']==g],plan,dest)
            table(dest/'summary.csv',[s for s in summary if s['group']==g])
            table(dest/'observation_summary.csv',summary_rows([p for p in points if p['group']==g]))
            save(dest/'complete.json',dict(group=g,attempts=len(subset),runs=[r['run'] for r in subset]))
            event('group_checkpoint',group=g,attempts=len(subset),directory=str(dest))
    return records,summary,points


def workflow(plan):
    if git('status','--porcelain'):raise ValueError('Source checkout must be clean')
    for group in GROUPS:
        cfg=plan['configuration'][group];build=ROOT/'builds'/cfg['build_id'];manifest=build/'build-manifest.json'
        # Keep native source identities frozen across controller/report-only fixes.
        # Feature branch refs still rebase onto the latest base before execution.
        subprocess.check_call(['git','checkout','--detach',cfg['commit']],cwd=str(REPO))
        if git('rev-parse','HEAD')!=cfg['commit']:raise ValueError('Branch moved: '+cfg['branch'])
        if manifest.exists():
            m=json.loads(manifest.read_text())
            if m.get('build_returncode')!=0 or m.get('validated_source_commit',m['commit'])!=cfg['commit']:
                raise ValueError('Retained incomplete or incompatible build: '+str(build))
            event('build_retained',group=group);continue
        if cfg.get('reuse'):
            reuse_runtime_build(Path(cfg['reuse']),build,cfg['commit'])
        else:
            command=[sys.executable,str(REPO/'tools/profiler/build.py'),'--build-dir',str(build),'--profile','--jobs','2','--define','ORB_KF_ASAN=OFF']
            for k,v in sorted(cfg['switches'].items()):
                macro='ORB_DBOW_'+k[5:].upper() if k.startswith('dbow_') else 'ORB_KF_'+k.upper()
                command+=['--define',macro+'='+('ON' if v else 'OFF')]
            event('build_begin',group=group,command=command)
            with (ROOT/('build-'+cfg['build_id']+'-driver.log')).open('w') as stream:
                code=subprocess.call(command,cwd=str(REPO),stdout=stream,stderr=subprocess.STDOUT)
            event('build_end',group=group,return_code=code)
            if code:raise RuntimeError('Build failed and retained: '+group)
    env=os.environ.copy();env.update(plan['environment']);env['PYTHONDONTWRITEBYTECODE']='1'
    for index,entry in enumerate(plan['schedule'],1):
        run=ROOT/'runs'/entry['run'];cfg=plan['configuration'][entry['group']]
        if (ROOT/'checkpoints/runs'/entry['run']/'complete.json').exists():
            checkpoint(entry,plan);event('attempt_retained',run=entry['run']);publish_partial(plan);continue
        if run.exists():
            if (ROOT/'checkpoints/interruptions'/(entry['run']+'.json')).exists():
                checkpoint(entry,plan);publish_partial(plan);continue
            if (run/'metadata.json').exists() and not (run/'summary.json').exists():
                meta=json.loads((run/'metadata.json').read_text())
                if meta.get('return_code') is not None and meta.get('end_s') is not None:
                    command=[sys.executable,str(REPO/'tools/profiler/run_study.py'),'--study-root',str(ROOT),'summarize',entry['run']]
                    event('recover_summary_without_replay',run=entry['run'],command=command)
                    subprocess.check_call(command,cwd=str(REPO),env=env)
            if not all((run/x).exists() for x in ('metadata.json','summary.json')):
                raise RuntimeError('Interrupted attempt retained without replay: '+str(run))
            checkpoint(entry,plan);publish_partial(plan);continue
        subprocess.check_call(['git','checkout','--detach',cfg['commit']],cwd=str(REPO))
        if git('rev-parse','HEAD')!=cfg['commit'] or git('status','--porcelain'):raise ValueError('Changed source')
        if __import__('shutil').disk_usage(str(ROOT)).free<2*1024**3:raise RuntimeError('Low free disk; no attempt started')
        command=[sys.executable,str(REPO/'tools/profiler/run_study.py'),'--study-root',str(ROOT),'run',
            '--source',cfg['source'],'--variant',entry['group'],'--mode',cfg['mode'],'--build','Release',
            '--run',entry['run'],'--switches',json.dumps(cfg['switches'],sort_keys=True),
            '--build-dir',str(ROOT/'builds'/cfg['build_id']),'--vocabulary',plan['vocabulary'],
            '--interval','.1','--pss-interval','1.0','--timeout','1200','--detail','--cache-state','warm',
            '--cache-evidence','Identical pre-run vocabulary hashing reads; no cache dropping or external cold claim.']
        save(ROOT/'checkpoints/active.json',dict(index=index,entry=entry,command=command))
        event('run_begin',index=index,run=entry['run'],group=entry['group'],command=command)
        with (ROOT/('collector-'+entry['run']+'.log')).open('w') as stream:
            code=subprocess.call(command,cwd=str(REPO),env=env,stdout=stream,stderr=subprocess.STDOUT)
        event('collector_end',run=entry['run'],return_code=code)
        if code:raise RuntimeError('Collector failure retained; no replacement: '+entry['run'])
        checkpoint(entry,plan);publish_partial(plan)
    save(ROOT/'checkpoints/active.json',dict(complete=True,attempts=len(plan['schedule'])))
    subprocess.check_call(['git','checkout','mem_opt_phase_2_dbow'],cwd=str(REPO))
    event('workflow_complete',attempts=len(plan['schedule']))


def reports(records, summaries, plan, out):
    t={(s['group'],s['metric']):s for s in summaries}
    observation_data=[]
    for r in records:
        f=ROOT/'checkpoints/runs'/r['run']/'observation-points.json'
        if f.exists():observation_data+=json.loads(f.read_text())
    ot={(s['group'],s['metric']):s for s in summary_rows(observation_data)}
    def cell(g,m,source=t):
        s=source.get((g,m),{})
        if not s.get('n'):return 'N/A'
        return '{:.5f} ± {} (n={})'.format(s['mean'],'{:.5f}'.format(s['sd']) if s['sd'] is not None else 'N/A',s['n'])
    present=[g for g in GROUPS if any(r['group']==g for r in records)]
    primary=('rss_mean_mib','pss_mean_mib','lifetime_peak_rss_mib','tracking_p95_ms','tracking_p99_ms',
             'ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','gt_pose_coverage')
    joint=valid_counts(records,primary)
    for zh,name in [(False,'report.md'),(True,'report-zh.md')]:
        title='# 统一基线重复实验报告' if zh else '# Common-baseline repetition report'
        a=[title,'\n## 1. 修改内容与控制条件' if zh else '\n## 1. Changes and controls',
           'SLAM 同时估计相机运动并建立地图。V/I 压紧全局词典和倒排索引；G/D/B 在关键帧退役并归档后释放网格、描述子或 BoW/直接索引。P=AR+QG+SD+JL，保留几何数组；P 本身不释放数据。AR/QG/SD 是当前代码的强制依赖，JL 是公共支持修复。' if zh else
           'SLAM estimates camera motion while building a map. V/I compact the global vocabulary and inverted index; G/D/B release grids, descriptors or BoW/direct indexes after KeyFrame retirement and archival. P=AR+QG+SD+JL with geometry retained; P alone releases nothing. AR/QG/SD are enforced dependencies; JL is a shared support repair.',
           '唯一 baseline 来自 mem_opt_base，仅开启维测，不含功能优化或生命周期修复。9 组各计划 5 次，统一交错执行；仅使用本批数据。MH_01_easy 双目惯性、Release、PF 和 detail ON、ASAN OFF、查看器 OFF；OMP/BLAS=1，MALLOC_ARENA_MAX=2；RSS/PSS=0.1/1.0 s，超时 1200 s。词典预读来自统一哈希检查；不宣称冷缓存。新增维测有开销，本批不隔离其开销。' if zh else
           'The sole baseline is mem_opt_base with observations only, without functional optimization or lifecycle repair. Nine arms have five scheduled processes each in one interleaved schedule; only this batch enters means. MH_01_easy stereo-inertial, Release, PF/detail ON, ASAN/viewer OFF; OMP/BLAS=1, MALLOC_ARENA_MAX=2; RSS/PSS=0.1/1.0 s, timeout 1200 s. Uniform hashing prereads the vocabulary; no cold-cache claim. New observations have overhead, not isolated by this study.',
           ('V/I 的 baseline 运行模式仅关闭退役归档管线；对应编译宏仍开启紧凑布局。构建和外部 Python 采集工具独立于算法功能。' if zh else
            'The baseline runtime mode for V/I disables the retirement pipeline; their compact-layout compile macros remain enabled. Build settings and external Python collection are separate from algorithm functions.'),
           '\n| Module | Method | Purpose |','| --- | --- | --- |',
           ('| V / I | 内联词典描述子、连续节点数组 / 紧凑表头、分块有序倒排项 | 降低全局容器开销 |' if zh else '| V / I | Inline vocabulary descriptors and contiguous nodes / compact heads and ordered posting blocks | Reduce global container overhead |'),
           ('| G / D / B | 归档后释放退役关键帧的网格 / 描述子 / BoW 与直接索引 | 减少保留载荷 |' if zh else '| G / D / B | Release retired grids / descriptors / BoW and direct indexes after archival | Reduce retained payload |'),
           ('| AR / QG / SD | 归档 / 队列存活保护 / 退出时排空并等待线程 | 支持释放及退出生命周期 |' if zh else '| AR / QG / SD | Archive / guard queued lifetimes / drain and join workers | Support release and shutdown lifetime |'),
           ('| JL / GR | 修复 Jacobian 临时对象生命周期 / 保留七组几何数组 | 支持下游数据读取 |' if zh else '| JL / GR | Repair Jacobian temporary lifetime / retain seven geometry arrays | Support downstream data readers |'),
           ('| PF | 独立宏控制的桩点及公共采集、评价和绘图工具 | 观测而非功能优化 |' if zh else '| PF | Independent instrumentation macro and common collection, evaluation and plotting tools | Observe behavior; no functional optimization |'),
           '\n| Group | Source checkout | Binary compile origin | Mode |','| --- | --- | --- | --- |']
        for g in present:
            cfg=plan['configuration'][g];r=next(r for r in records if r['group']==g)
            a.append('| {} | {} | {} | {} |'.format(g,cfg['commit'],r['binary_source_commit'],cfg['mode']))
        a+=['\n## 2. 实测观测' if zh else '\n## 2. Observations',
            ('阶段进度：{}/{} 次已持久化。原计划 45 次，用户随后批准补跑至每组主要指标至少五次有效重复。全部失败、中断及新增尝试保留，每次运行及每组均有检查点。'.format(len(records),len(plan['schedule']))) if zh else
            'Checkpoint progress: {}/{} attempts persisted. The original 45-attempt schedule was followed by user-approved makeup until every arm has at least five primary-quality repetitions. All failures, interruptions and added attempts remain, with per-process and per-arm checkpoints.'.format(len(records),len(plan['schedule'])),
            '\n| Group | Attempts | Exit 0 | Primary valid | RSS MiB | PSS MiB | Peak RSS MiB | Tracking P95 ms | Tracking P99 ms | ATE m | 1 s RPE m |',
            '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
        for g in present:
            subset=[r for r in records if r['group']==g]
            a.append('| '+g+' | '+str(len(subset))+' | '+str(sum(r['return_code']==0 for r in subset))+' | '+str(joint[g])+' | '+' | '.join(cell(g,m) for m in ('rss_mean_mib','pss_mean_mib','lifetime_peak_rss_mib','tracking_p95_ms','tracking_p99_ms','ate_rmse_m_se3','rpe_translation_rmse_m'))+' |')
        a+=['\n新增观测：启动阶段嵌套，不能将资源量相加；逻辑读取不是物理磁盘流量。' if zh else '\nNew observations: startup scopes are nested, so resources must not be summed; logical reads are not physical disk traffic.',
            '\n| Group | Vocabulary load ms | Load user CPU s | Load system CPU s | Logical read MiB | Storage read MiB | Database construction ms | System construction ms |',
            '| --- | --- | --- | --- | --- | --- | --- | --- |']
        for g in present:
            a.append('| '+g+' | '+' | '.join(cell(g,m,ot) for m in ('vocabulary_load__mean_ms','vocabulary_load__user_s','vocabulary_load__system_s','vocabulary_load__rchar','vocabulary_load__read_bytes','database_construct__mean_ms','system_construct__mean_ms'))+' |')
        a+=['\n实际调用先逐次汇总再平均；调用数量和数据库状态不同会影响耗时，未触发的耗时为 N/A。' if zh else '\nActual calls are summarized per run before averaging; operation populations and database states affect timings. Unexercised latency is N/A.',
            '\n| Group | Frame BoW P95 ms | KeyFrame BoW P95 ms | Database add mean ms | N-best query P95 ms | Tracking overruns |',
            '| --- | --- | --- | --- | --- | --- |']
        for g in present:
            a.append('| '+g+' | '+' | '.join(cell(g,m,ot) for m in ('frame_bow__p95_ms','keyframe_bow__p95_ms','db_add__mean_ms','db_DetectNBestCandidates__p95_ms','tracking__deadline_overruns'))+' |')
        a+=['\n均值 ± 样本标准差；先逐次计算再等权平均。RSS/PSS 区间为首帧 Tracking 开始到末帧结束；wait4 峰值覆盖进程生命周期。ATE 使用单次全局 SE(3) 无尺度对齐，最近 GT 容差 10 ms；RPE 为一秒间隔、10 ms 容差。导出覆盖率分母为全部 3,682 输入，GT 覆盖率分母仅为容差内可关联的输入。' if zh else
            '\nMean ± sample SD; metrics are computed per run then equally averaged. RSS/PSS cover first Tracking start to last Tracking end; wait4 peak covers process lifetime. ATE uses one global no-scale SE(3) alignment and nearest GT within 10 ms; RPE uses one-second pairs within 10 ms. Export coverage divides by all 3,682 inputs; GT coverage divides only by inputs associable within the tolerance.',
            '\n## 3. 判断与限制' if zh else '\n## 3. Judgments and limits',
            '对照含义：V/I/V+I 与 baseline 比较；P 与 baseline 比较支持模块的整体影响；P+各项释放与 P 比较释放增量，并与 baseline 比较整体方案。小样本非配对观察不能确立因果或精度等价。' if zh else
            'Contrasts: V/I/V+I versus baseline; P versus baseline describes the support bundle; release arms versus P describe release increments and versus baseline describe the complete configuration. Small unpaired observations cannot establish causality or accuracy equivalence.',
            '\n| Group | Control | RSS difference MiB | ATE difference m | Tracking P95 difference ms | RSS observation |','| --- | --- | --- | --- | --- | --- |']
        for g in present:
            controls=['baseline'] if g!='baseline' else []
            if g.startswith('P+'):controls.append('P')
            for control in controls:
                values=[]
                for m in ('rss_mean_mib','ate_rmse_m_se3','tracking_p95_ms'):
                    x,y=t.get((g,m),{}),t.get((control,m),{})
                    values.append('{:+.5f}'.format(x['mean']-y['mean']) if x.get('n') and y.get('n') else 'N/A')
                x,y=t.get((g,'rss_mean_mib'),{}),t.get((control,'rss_mean_mib'),{})
                judgment=('证据不足' if zh else 'Insufficient evidence') if not(x.get('n') and y.get('n')) else (('支持降低的观测方向' if zh else 'Supports lower observed RSS') if x['mean']<y['mean'] else ('不支持降低的观测方向' if zh else 'Does not support lower observed RSS'))
                a.append('| {} | {} | {} | {} |'.format(g,control,' | '.join(values),judgment))
        increases=[(g,t[g,'ate_rmse_m_se3']['mean']-t['baseline','ate_rmse_m_se3']['mean'])
                   for g in present if g!='baseline' and t.get((g,'ate_rmse_m_se3'),{}).get('n')
                   and t.get(('baseline','ate_rmse_m_se3'),{}).get('n')
                   and t[g,'ate_rmse_m_se3']['mean']>t['baseline','ate_rmse_m_se3']['mean']]
        if increases:
            differences=', '.join('{} {:+.5f} m'.format(g,v) for g,v in increases)
            a.append(('相对 baseline 的平均 ATE 增大：'+differences+'。它们是实际观测到的误差增加，不能作为精度等价的证据；不同地图、线程时序、主机状态及非配对重复均可能影响轨迹，现有数据无法确定原因。' if zh else
                      'Mean ATE increases versus baseline: '+differences+'. These are observed error increases, not evidence of accuracy equivalence. Map differences, thread timing, host state and unpaired repetitions can affect trajectories; present data cannot identify the cause.'))
        a+=['\n进程失败、重置、换页和采样不足按指标处理；补跑以新编号追加，不覆盖失败，也不按误差或延迟大小删值。原计划结果另存 original-45；本表包括全部符合各指标条件的原始及新增尝试，有效样本数可能不同。长时间中断及追加执行是时间与缓存条件的限制。容量代理不是 RAM 降幅，归档占用是磁盘量。阶段峰值是采样下界，嵌套资源不能相加。进程 I/O 含并发和维测工作，主机 PSI 不归因于本进程。候选数量/分数不是检索精确率，签名匹配只是相同输入签名下的诊断。' if zh else
            '\nProcess failure, reset, swap and sampling coverage affect metric eligibility. Makeup uses new IDs without overwriting failures or excluding by error/latency magnitude. Original results are under original-45; these tables include every metric-eligible original and added attempt, so effective sample sets can differ. Long interruptions and later makeup limit temporal/cache comparability. Capacity proxies are not RAM savings; archives consume disk. Phase peaks are sampled lower bounds; nested resources cannot be summed. Process I/O includes concurrent/observer work; PSI is host-wide. Candidate counts/scores are not retrieval precision, and signature matches are diagnostic only.',
            '\n| Run | Exit | Core exclusion reasons | Background limitations |','| --- | --- | --- | --- |']
        for r in records:
            if r['core_reasons'] or r['background_reasons']:
                a.append('| {} | {} | {} | {} |'.format(r['run'],r['return_code'],'; '.join(r['core_reasons']) or '-', '; '.join(r['background_reasons']) or '-'))
        eligible=[r for r in records if not r['metric_reasons'].get('tracking_p95_ms',['missing'])]
        if eligible:
            largest=max(eligible,key=lambda r:r['metrics']['tracking_p95_ms'])
            a.append(('保留的最大有效 Tracking P95：{} = {:.3f} ms。'.format(largest['run'],largest['metrics']['tracking_p95_ms']) if zh else 'Largest retained eligible Tracking P95: {} = {:.3f} ms.'.format(largest['run'],largest['metrics']['tracking_p95_ms']))+
                (' 不能将其忽略或独立归因到某模块。' if zh else ' It cannot be discarded or independently attributed to one module.'))
        a.append('\n当前判断：完整运行按逐次退出与输入记录判断；释放行为按归档/释放事件和保留字段检查判断。内存方向由上述有效样本差值描述；精度等价、延迟稳定性及并发读取安全证据不足。较大的轨迹误差和延迟值均保留，现有观测不能确定其原因。正常退出、检查通过和功能保真分别报告。' if zh else
                 '\nCurrent judgment: completion follows per-attempt exit/input records; release behavior follows archive/release and retained-field checks. Memory direction is described by eligible differences above; accuracy equivalence, latency stability and concurrent-reader safety remain insufficiently established. Larger trajectory errors and delays are retained; these observations do not identify their causes. Normal exit, passing record checks and functional fidelity are separate conclusions.')
        if out==ROOT:a.append('\n[Figures and metric availability](analysis/index.md) · [Summary CSV](analysis/summary.csv) · [New observations](analysis/observation_summary.csv)')
        # Markdown table rows must be adjacent, with blank lines around tables.
        atomic_bytes(out/name,('\n\n'.join(a).replace('|\n\n|','|\n|')+'\n').encode())


def render(records, summaries, points, plan):
    """Independent scientific figures from the common audited per-run metrics."""
    os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'analysis/matplotlib-cache'))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    output=ROOT/'analysis';scalar=output/'per-metric';extra=output/'observations'
    scalar.mkdir(exist_ok=True);extra.mkdir(exist_ok=True)
    colors=dict(zip(GROUPS,['#444444','#0072b2','#009e73','#d55e00','#b79a20','#7b2cbf','#cc79a7','#56b4e9','#703d18']))
    plt.rcParams.update({'font.size':11,'legend.fontsize':8})
    provenance='Source: '+', '.join(g+' '+plan['configuration'][g]['commit'][:8] for g in ('baseline','V','P'))
    binary={r['group']:r['binary_source_commit'][:8] for r in records}
    provenance+='\nBinary origins: '+', '.join(g+' '+binary[g] for g in GROUPS if g in binary)+'.'
    gallery=['# Independent metric figures\n\nOne profiler-only baseline; original 45 attempts plus approved new-ID makeup. '
      'All arms use PF/detail ON. P=AR+QG+SD+JL with geometry retained. P uses archive mode; release arms use reclaim. '
      'All failures and makeup attempts remain explicit; original-45 has the fixed-schedule snapshot.\n\n'+provenance+'\n\n']
    figures=[];availability=[]
    def savefig(fig,path,title,note):
        fig.suptitle(title+' | Release | MH_01_easy | PF/detail ON',fontsize=14,y=.985)
        fig.text(.03,.93,provenance,fontsize=7,va='top')
        fig.text(.03,.025,note+'\nDescriptive unpaired repeats; no magnitude exclusions. Sampled phase peaks are lower bounds.',fontsize=8,va='bottom')
        fig.savefig(str(path)+'.png',dpi=145);fig.savefig(str(path)+'.pdf');plt.close(fig)
        rel=str(path.relative_to(output));figures.append(rel)
        gallery.append('## '+title+'\n\n'+note+'\n\n!['+title+']('+rel+'.png)\n\n[PDF]('+rel+'.pdf)\n\n')
    def chart(metric,title,unit,data,stats,path,note):
        t={(s['group'],s['metric']):s for s in stats};ok=any(s['metric']==metric and s['n'] for s in stats)
        availability.append(dict(metric=metric,available=ok,figure=str(path.relative_to(output))+'.png' if ok else '',
          reason='' if ok else ';'.join(sorted(set(p['reasons'] for p in data if p['metric']==metric)))))
        if not ok:return
        fig=plt.figure(figsize=(16,9));ax=fig.add_axes([.075,.24,.90,.57]);labels=[]
        for i,g in enumerate(GROUPS):
            s=t.get((g,metric),dict(n=0,attempted=0))
            if s['n']:
                ax.bar(i,s['mean'],color=colors[g],alpha=.62)
                if s['sd'] is not None:ax.errorbar(i,s['mean'],yerr=s['sd'],fmt='none',capsize=4,color='#333333')
            else:ax.text(i,.025,'N/A',ha='center',transform=ax.get_xaxis_transform())
            for p in data:
                if p['group']==g and p['metric']==metric and p['value'] is not None:
                    max_repeat=max(q['repeat'] for q in data if q['group']==g)
                    ax.scatter(i+(p['repeat']-(max_repeat+1)/2)*min(.06,.5/max_repeat),p['value'],marker=('^' if p['repeat']>5 else 'o') if p['included'] else 'x',
                         color=colors[g] if p['included'] else '#999999',zorder=5,s=30)
            labels.append(g+'\n(n={}/{})'.format(s['n'],s['attempted']))
        ax.set_xticks(range(len(GROUPS)));ax.set_xticklabels(labels,fontsize=9)
        ax.set_ylabel(unit);ax.set_xlim(-.6,len(GROUPS)-.4);ax.grid(axis='y',alpha=.2)
        ax.legend(handles=[Line2D([],[],marker='o',ls='',color='#333333',label='Included original'),
          Line2D([],[],marker='^',ls='',color='#333333',label='Included makeup'),
          Line2D([],[],marker='x',ls='',color='#999999',label='Excluded'),Line2D([],[],color='#333333',label='Sample SD')],loc='best')
        savefig(fig,path,title,note+' Per-run values then equal-weight mean; n=eligible/attempted; repeats left to right; makeup triangles.')
    old=[]
    for r in records:
        for m,_,_,_ in PLOT_METRICS:
            old.append(dict(group=r['group'],run=r['run'],repeat=r['repeat'],metric=m,value=r['metrics'].get(m),
              unit=r['units'].get(m,''),included=not r['metric_reasons'].get(m,['missing']),reasons=';'.join(r['metric_reasons'].get(m,['missing']))))
    for m,title,unit,note in PLOT_METRICS:chart(m,title,unit,old,summaries,scalar/m,note.replace('archive control','P'))
    table(scalar/'plot-data.csv',old);stats=summary_rows(points)
    table(extra/'plot-data.csv',points);table(extra/'summary.csv',stats)
    for m in sorted(set(p['metric'] for p in points)):
        unit=next(p['unit'] for p in points if p['metric']==m)
        note='Completed observed scopes; unexercised latency is N/A. Worker completion limitations remain explicit.'
        if m.startswith(STARTUP):note='Calling-thread CPU/faults; process I/O includes concurrent and observer work. Nested stages must not be summed.'
        if m.startswith('resource__'):note='Last minus first available resource sample; PSI is host-wide, unavailable counters are not zero.'
        if 'candidate' in m:note='Candidate/score distributions depend on map state; they are not retrieval precision or recall.'
        if 'deadline' in m:note='Tracking duration exceeds next sensor interval; replay is not a live dropped-frame experiment.'
        chart(m,m.replace('__',' / ').replace('_',' '),unit,points,stats,extra/m,note)
    styles=['-','--','-.',':',(0,(7,2))]
    def curves(name,title,unit,series,note,destination,sensor=False):
        fig=plt.figure(figsize=(16,10));ax=fig.add_axes([.07,.22,.90,.60]);data=[];counts={}
        for r in records:
            values,ok=series(r)
            if not values:continue
            counts.setdefault(r['group'],[]).append(len(values))
            ax.plot([v[0] for v in values],[v[1] for v in values],color=colors[r['group']] if ok else '#999999',
              alpha=.7 if ok else .35,lw=1.2 if r['repeat']>5 else .8,linestyle=styles[(r['repeat']-1)%len(styles)],
              marker='^' if r['repeat']>5 else None,markevery=max(1,len(values)//15),markersize=3)
            data.extend(dict(group=r['group'],run=r['run'],repeat=r['repeat'],included=ok,time_s=x,value=y) for x,y in values)
        if not data:plt.close(fig);availability.append(dict(metric=name,available=False,figure='',reason='unavailable'));return
        ax.set_xlabel('Seconds from first input sensor timestamp' if sensor else "Seconds from each run's first Tracking start")
        ax.set_ylabel(unit);ax.grid(alpha=.2)
        ax.legend(handles=[Line2D([],[],color=colors[g],label=g+' (runs {}; samples {}-{})'.format(len(counts[g]),min(counts[g]),max(counts[g]))) for g in GROUPS if g in counts],loc='best')
        table(destination/(name+'.csv'),data)
        savefig(fig,destination/name,title,note+' Own endpoints; no padding/trimming/averaging. Styles cycle every 5 repeats; makeup has triangles; excluded curves are gray.')
        availability.append(dict(metric=name,available=True,figure=str((destination/(name+'.png')).relative_to(output)),reason=''))
    for field,clock in [('rss_kib','sample_s'),('pss_kib','pss_sample_s')]:
        def series(r,field=field,clock=clock):
            first,last=r['frame_window'];raw=rows(Path(r['path'])/'profile_memory.csv')
            return ([(float(x[clock])-first,float(x[field])/1024) for x in raw if first is not None and x.get(clock) and x.get(field) and first<=float(x[clock])<=last],not r['metric_reasons'][field[:3]+'_mean_mib'])
        curves(field[:3]+'_curves',field[:3].upper()+' curves','MiB',series,'First Tracking start through last Tracking end.',scalar)
    for field,(label,unit) in RESOURCES.items():
        def series(r,field=field,unit=unit,label=label):
            raw=rows(Path(r['path'])/'profile_resources.csv');selected=[x for x in raw if x.get(field) not in ('',None)]
            if not selected:return [],False
            meta=json.loads((Path(r['path'])/'metadata.json').read_text())
            scale=meta['host']['clock_ticks'] if field.endswith('_ticks') else 1048576 if unit=='MiB' else 1000000 if field.startswith('memory_psi') else 1
            origin=float(selected[0][field]);first=r['frame_window'][0] if r['frame_window'][0] is not None else meta['start_s']
            ok=next(p['included'] for p in points if p['run']==r['run'] and p['metric']=='resource__'+label)
            return [(float(x['sample_s'])-first,(float(x[field])-origin)/scale) for x in selected],ok
        curves('resource_'+label+'_curve','Resource '+label,unit,series,'Cumulative change from first sample; negative time includes startup. PSI is host-wide.',extra)
    sensor0=float(Path(plan['timestamps']).read_text().splitlines()[0])*1e-9
    for file,clock,field,title,unit,key in [('pose_errors.csv','sensor_s','ate_m','Globally aligned per-pose ATE','m','ate_rmse_m_se3'),
        ('rpe_pairs.csv','start_sensor_s','translation_error_m','One-second translation error','m','rpe_translation_rmse_m'),
        ('rpe_pairs.csv','start_sensor_s','rotation_error_deg','One-second rotation error','degree','rpe_rotation_rmse_deg')]:
        def series(r,file=file,clock=clock,field=field,key=key):
            marker=json.loads((ROOT/'checkpoints/runs'/r['run']/'complete.json').read_text());path=Path(marker['observation_dir'])/file
            return ([(float(x[clock])-sensor0,float(x[field])) for x in rows(path)] if path.exists() else [],not r['metric_reasons'].get(key,['missing']))
        curves(field+'_sensor_curve',title,unit,series,'Single global SE(3), no scale; GT / pair tolerance 10 ms.',extra,sensor=True)
    baseline={};signatures=[]
    for r in records:
        marker=json.loads((ROOT/'checkpoints/runs'/r['run']/'complete.json').read_text());path=Path(marker['observation_dir'])/'diagnostic_results.csv'
        if not path.exists():continue
        d=rows(path);inputs={(x['kind'].replace('_input',''),x['object_id'],x['sensor_s'],x['thread']):x for x in d if x['kind'].endswith('_input')}
        for x in d:
            if x['kind'] not in ('frame_bow_result','keyframe_bow_result'):continue
            kind=x['kind'].replace('_result','');match=inputs.get((kind,x['object_id'],x['sensor_s'],x['thread']))
            if not match:continue
            key=(kind,match['digest'],match['count']);value=(x['digest'],x['count'],x['auxiliary'])
            if r['group']=='baseline':baseline.setdefault(key,set()).add(value)
            expected=baseline.get(key,set())
            signatures.append(dict(group=r['group'],run=r['run'],kind=kind,input_digest=match['digest'],input_count=match['count'],output_digest=x['digest'],
              baseline_matched=bool(expected),matches_baseline=value in expected if expected else None))
    table(output/'signature_comparisons.csv',signatures);table(output/'availability.csv',availability)
    save(output/'figure-manifest.json',dict(figures=figures,png_pdf_pairs=len(figures),attempts=len(records),groups=list(GROUPS)))
    atomic_bytes(output/'index.md',''.join(gallery).encode())


def main():
    require_root();parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('execute','analyze','checkpoint','makeup'))
    args=parser.parse_args();plan=json.loads((ROOT/'makeup-plan.json' if (ROOT/'makeup-plan.json').exists() else ROOT/'plan.json').read_text())
    if args.action in ('execute','makeup'):
        import fcntl
        lock=(ROOT/'.execution.lock').open('w')
        try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise SystemExit('Another controller owns this study; do not launch a duplicate.')
        save(ROOT/'controller-state.json',dict(pid=os.getpid(),started_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),action=args.action))
    if args.action=='makeup':plan,records,summary,points=makeups(plan)
    if args.action=='execute':workflow(plan)
    if args.action=='checkpoint':
        for entry in plan['schedule']:
            if (ROOT/'runs'/entry['run']/'summary.json').exists():checkpoint(entry,plan)
    records,summary,points=publish_partial(plan)
    if args.action in ('analyze','makeup'):
        render(records,summary,points,plan)
        event('analysis_complete',attempts=len(records),core_eligible=sum(not r['core_reasons'] for r in records))


if __name__=='__main__':main()
