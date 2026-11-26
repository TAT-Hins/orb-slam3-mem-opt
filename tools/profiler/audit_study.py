#!/usr/bin/env python3
"""Recompute measurements from raw data under the frozen metric-level policy."""
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys

sys.dont_write_bytecode = True
from trajectory_and_memory_reference import strict_rows, weighted, percentiles, trajectory_metrics, MEM_FIELDS

from paths import ROOT, LAB, REPO, require_root
import subprocess
from study_context import context
TIMES = LAB / 'src/ORB_SLAM3/Examples/Stereo-Inertial/EuRoC_TimeStamps/MH01.txt'
GT = LAB / 'datasets/MH_01_easy/mav0/state_groundtruth_estimate0/data.csv'
CAPACITY = ('descriptor_bytes', 'vector_capacity_bytes', 'grid_capacity_bytes', 'feature_index_capacity_bytes')

def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1048576), b''):
            h.update(block)
    return h.hexdigest()

def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n')

def csv_write(path, rows, fields=None):
    fields = fields or list(rows[0])
    with Path(path).open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

def read(path, required):
    try:
        return strict_rows(path, required), []
    except (OSError, ValueError) as e:
        return [], [path.name + ':' + type(e).__name__]

def common_inputs(inputs):
    """Compare shared input hashes, including normalized vocabulary and g2o."""
    return {('libg2o.so' if p.endswith('/libg2o.so') else p):sha
            for p,sha in inputs.items()
            if not p.endswith(('/stereo_inertial_euroc','/libORB_SLAM3.so'))}

def retirement_issues(mode, retired, archived, released):
    """Archive controls must not be required to release their payloads."""
    issues=[]
    if not retired or set(retired)!=set(archived):
        issues.append('retire_archive_uid_mismatch')
    if mode=='reclaim':
        if set(retired)!=set(released): issues.append('retire_release_uid_mismatch')
    elif released:
        issues.append('unexpected_release')
    for uid,a in archived.items():
        r=retired.get(uid)
        if r is None or int(a['status'])!=1 or int(r['seq'])>=int(a['seq']):
            issues.append('retirement_before_archive')
    return issues

def audit(run, baseline_inputs):
    meta = json.loads((run / 'metadata.json').read_text())
    old = json.loads((run / 'summary.json').read_text())
    core, background, agreement, file_issues = [], [], [], []
    t, errors = read(run / 'profile_tracking.csv', ['frame', 'sensor_time_s', 'start_monotonic_s', 'end_monotonic_s', 'latency_ms'])
    core.extend(errors)
    memory, memory_errors = read(run / 'profile_memory.csv', MEM_FIELDS)
    lm, lm_errors = read(run / 'profile_local_mapping.csv', ['start_monotonic_s', 'end_monotonic_s', 'latency_ms'])
    lc, lc_errors = read(run / 'profile_loop_closing.csv', ['start_monotonic_s', 'end_monotonic_s', 'latency_ms'])
    file_issues.extend(memory_errors + lm_errors + lc_errors)
    frames = [float(x)*1e-9 for x in TIMES.read_text().splitlines() if x.strip()]
    if meta['return_code'] != 0 or meta['failure']:
        core.append('process_failure')
    if len(t) != len(frames) or [int(r['frame']) for r in t] != list(range(len(frames))):
        core.append('incomplete_or_disordered_tracking')
    elif any(abs(float(r['sensor_time_s'])-s) > 1e-6 for r,s in zip(t,frames)):
        core.append('input_timestamp_mismatch')
    for r in t + lm + lc:
        a,b,latency = (float(r[k]) for k in ('start_monotonic_s','end_monotonic_s','latency_ms'))
        if not all(math.isfinite(x) for x in (a,b,latency)) or b < a or abs((b-a)*1000-latency)>0.002:
            core.append('invalid_operation_clock')
            break
    first, last = (float(t[0]['start_monotonic_s']),float(t[-1]['end_monotonic_s'])) if t else (None,None)
    if first is not None and not meta['start_s'] <= first < last <= meta['end_s']:
        core.append('clock_domains')
    for path, expected in meta['input_sha256'].items():
        if not Path(path).is_file() or digest(path) != expected:
            core.append('changed_input:' + Path(path).name)
    if common_inputs(meta['input_sha256']) != common_inputs(baseline_inputs):
        core.append('common_input_mismatch')
    if 'source_commit' in meta:
        repo=Path(meta['source_repository'])
        for name,expected in meta['source_sha256'].items():
            data=subprocess.check_output(['git','show',meta['source_commit']+':'+name],cwd=str(repo))
            if hashlib.sha256(data).hexdigest()!=expected: core.append('source_commit_mismatch:'+name)
        artifact=Path(meta['build_dir'])
        if digest(artifact/'generated/KfExperimentConfig.h')!=meta['generated_config_sha256']: core.append('generated_config_changed')
        loaded=meta.get('loaded_libraries',[])
        linkage=meta.get('ldd','')
    else:
        # Read archived provenance without moving or editing its source snapshots.
        source=ROOT/'sources'/meta['source']/'src/ORB_SLAM3'
        artifact=ROOT/'build_artifacts'/meta['variant']
        for name,expected in meta['source_sha256'].items():
            p=artifact/'KfExperimentConfig.h' if name=='include/KfExperimentConfig.h' else source/name
            if digest(p)!=expected:core.append('source_mismatch:'+name)
        loaded=meta.get('loaded_libraries',[])
        linkage=(artifact/'ldd.txt').read_text()
    for lib in ('libORB_SLAM3.so','libg2o.so','libDBoW2.so'):
        inputs=[p for p in meta['input_sha256'] if p.endswith('/'+lib)]
        observed=[p for p in loaded if p.endswith('/'+lib)]
        if len(inputs)!=1 or (observed and observed!=inputs):core.append('loaded_library_mismatch:'+lib)
        elif not observed:
            if inputs[0] not in linkage:core.append('unverified_library:'+lib)
            file_issues.append('early_loader_snapshot_missing:'+lib)
    if any('libasan' in p for p in loaded):
        core.append('asan_in_release')
    if any(float(r['swap_kib']) > 0 for r in memory if r['swap_kib']):
        core.append('process_swap')
    if len(memory)>1 and any(memory[0][k] != memory[-1][k] for k in ('pswpin','pswpout')):
        core.append('system_swap_activity')
    log=(run/'run.log').read_text(errors='replace')
    if re.search(r'AddressSanitizer|Segmentation fault|Assertion .*failed|terminate called|runtime error:',log):
        core.append('runtime_error_log')
    if re.search(r'SYSTEM-> Reseting|Resetting active map|Reset active map|TRACK: Reset map|LM: Active map reset|Reseting current map',log):
        core.append('reset_log')
    framework=bool(meta['switches'].get('complete_shutdown',False))
    events, event_errors = read(run/'profile_events.csv',['seq','kind','uid','value','status']) if (run/'profile_events.csv').is_file() else ([],[])
    background.extend(event_errors)
    kinds={}
    for e in events: kinds.setdefault(e['kind'],[]).append(e)
    if not framework:
        background.append('upstream_background_completion_unverified')
    else:
        if [int(e['seq']) for e in events] != list(range(1,len(events)+1)):
            background.append('event_sequence')
        for e in events:
            if float(e['start_s']) > float(e['end_s']): background.append('event_clock')
        for k in ('process_begin','process_end','tracking_end','shutdown_begin','shutdown_end',
                  'lm_thread_begin','lm_thread_end','lc_thread_begin','lc_thread_end'):
            if len(kinds.get(k,[]))!=1: background.append('lifecycle_'+k)
        for a,b in (('lm_begin','lm_end'),('lc_begin','lc_end'),('gba_begin','gba_end'),
                    ('lc_enqueue','lc_dequeue'),('archive_begin','archive_end')):
            if len(kinds.get(a,[])) != len(kinds.get(b,[])): background.append('unbalanced_'+a)
        if len(lm)!=len(kinds.get('lm_end',[])) or lm_errors: background.append('lm_csv_event_agreement')
        if len(lc)!=len(kinds.get('lc_end',[])) or lc_errors: background.append('lc_csv_event_agreement')
        for k in ('lm_thread_end','lc_thread_end'):
            if any(int(e['value'])!=0 for e in kinds.get(k,[])): background.append('pending_'+k)
        if any(kinds.get(k) for k in ('reset','new_map','queue_reset')): core.append('reset_event')
        for k in ('created','retired','archive_end','released'):
            uids=[e['uid'] for e in kinds.get(k,[])]
            if len(set(uids))!=len(uids): background.append('duplicate_'+k)
        retired={e['uid']:e for e in kinds.get('retired',[])}
        archived={e['uid']:e for e in kinds.get('archive_end',[])}
        released={e['uid']:e for e in kinds.get('released',[])}
        background.extend(retirement_issues(meta['mode'],retired,archived,released))
        for uid,e in released.items():
            r=retired.get(uid);a=archived.get(uid)
            if r is None or a is None: continue
            if int(e['status'])!=1 or int(a['status'])!=1 or not int(r['seq'])<int(a['seq'])<int(e['seq']):
                background.append('archive_before_release')
            if int(e['vector_capacity_bytes'])!=int(r['vector_capacity_bytes']): background.append('geometry_changed')
            for field,key in [('descriptor_bytes','release_descriptors'),('grid_capacity_bytes','release_grid'),
                              ('feature_index_capacity_bytes','release_bow_index'),('bow_entries','release_bow_index'),
                              ('feature_nodes','release_bow_index')]:
                if int(e[field])!=(0 if meta['switches'][key] else int(r[field])): background.append('release_field_'+field)
            if int(e['value'])!=sum(int(r[f])-int(e[f]) for f in CAPACITY): background.append('release_proxy')
        files=list((run/'swap').glob('*.swap'))
        if len(files)!=len(archived) or sum(p.stat().st_size for p in files)!=sum(int(e['value']) for e in archived.values()):
            background.append('archive_files')
        if list((run/'swap').glob('*.tmp')): background.append('partial_archive')
    # Modified arms must satisfy their full lifecycle contract to enter aggregates.
    if any(kinds.get(k) for k in ('reset','new_map','queue_reset')): core.append('reset_event')
    if framework: core.extend(background)
    trajectory=None; trajectory_errors=[]
    try:
        trajectory=trajectory_metrics(run/'f_KF_PROFILE.txt',GT,len(frames),frames)
        if trajectory['pose_coverage']<0.99 or trajectory['gt_pose_coverage']<0.99 or not trajectory['rpe_pairs']:
            trajectory_errors.append('trajectory_coverage')
        import numpy as np
        stamps=np.loadtxt(str(run/'f_KF_PROFILE.txt'),ndmin=2)[:,0]/1e9
        if any(float(np.min(np.abs(np.asarray(frames)-stamp)))>1e-6 for stamp in stamps):
            trajectory_errors.append('exported_timestamp_not_input')
    except Exception as e:
        trajectory_errors.append('trajectory_'+type(e).__name__)
    metrics={}; metric_reasons={}; units={}
    def add(key,value,unit,extra=(),require_core=True):
        reasons=sorted(set((core if require_core else [])+list(extra)))
        if value is None or not math.isfinite(float(value)):
            reasons.append('unavailable')
            value=None
        metrics[key]=value;metric_reasons[key]=sorted(set(reasons));units[key]=unit
    add('processed_frames',len(t),'frames',require_core=False)
    add('process_exit_ok',int(meta['return_code']==0 and not meta['failure']),'boolean',require_core=False)
    add('background_verified',int(not background and meta['return_code']==0),'boolean',require_core=False)
    add('frame_window_s',last-first if first is not None else None,'s')
    add('process_lifetime_s',meta['end_s']-meta['start_s'],'s')
    add('cpu_user_s',meta.get('user_s'),'s');add('cpu_system_s',meta.get('system_s'),'s')
    add('lifetime_peak_rss_mib',meta.get('peak_rss_kib',0)/1024,'MiB')
    startup=[float(r['rss_kib'])/1024 for r in memory if r['rss_kib'] and first is not None
             and meta['start_s']<=float(r['sample_s'])<=first]
    add('startup_sampled_peak_rss_mib',max(startup) if startup else None,'MiB',memory_errors)
    memory_calcs={}
    for field in ('rss_kib','pss_kib','anon_kib','file_kib','shmem_kib','mem_available_kib','cached_kib','dirty_kib','writeback_kib','cpu_load1'):
        calc=None;err=list(memory_errors)
        if first is not None:
            try: calc=weighted(memory,field,first,last,'pss_sample_s' if field=='pss_kib' else 'sample_s',3 if field=='pss_kib' else .4)
            except (ValueError,KeyError): err.append('invalid_memory')
        coverage=(calc or {}).get('coverage',0)
        if coverage < (.97 if field=='pss_kib' else .99): err.append('sampling_coverage')
        scale=1024 if field.endswith('_kib') else 1
        key=field.replace('_kib','')+'_mean_'+('mib' if scale==1024 else 'load')
        add(key,calc['mean']/scale if calc and calc['mean'] is not None else None,'MiB' if scale==1024 else 'load',err)
        memory_calcs[field]=calc
        if field in ('rss_kib','pss_kib'):
            add(field[:3]+'_coverage',coverage,'fraction',memory_errors)
            add(field[:3]+'_sampled_peak_mib',calc['sampled_peak']/1024 if calc and calc['sampled_peak'] is not None else None,'MiB',err)
    add('memory_samples',len(memory),'samples',memory_errors)
    add('pss_samples',sum(bool(r['pss_kib']) for r in memory),'samples',memory_errors)
    for name,rows,errors in [('tracking',t,[]),('lm',lm,lm_errors+background),('lc',lc,lc_errors+background)]:
        p=percentiles([float(r['latency_ms']) for r in rows])
        add(name+'_operations',len(rows),'operations',errors)
        for k in ('mean_ms','p50_ms','p95_ms','p99_ms'):
            add(name+'_'+k,p[k],'ms',errors)
    if trajectory:
        for k,v in trajectory.items():
            unit='m' if k in ('ate_rmse_m_se3','rpe_translation_rmse_m') else 'degree' if k.endswith('_deg') else 's' if k.endswith('_s') else 'fraction' if 'coverage' in k else 'count'
            add(k,v,unit,trajectory_errors)
    else:
        for k in ('ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','gt_pose_coverage'):
            add(k,None,'m' if 'rmse' in k else 'fraction',trajectory_errors)
    for kind in ('created','retired','archive_end','released','gba_begin','reset','new_map','lc_enqueue'):
        unavailable=[] if framework or kind in ('archive_end','released') else ['not_instrumented']
        add(kind+'_count',len(kinds.get(kind,[])),'count',unavailable)
    proxy=sum(int(e['value']) for e in kinds.get('released',[]))
    archives=list((run/'swap').glob('*.swap'))
    add('release_proxy_mib',proxy/1048576,'MiB')
    add('archive_logical_mib',sum(p.stat().st_size for p in archives)/1048576,'MiB')
    add('archive_allocated_mib',sum(p.stat().st_blocks*512 for p in archives)/1048576,'MiB')
    durations=[(float(e['end_s'])-float(e['start_s']))*1000 for e in kinds.get('archive_end',[])]
    for k,v in percentiles(durations).items():
        if k!='n': add('archive_'+k,v,'ms')
    add('loop_corrected_count',sum(int(e['loop_corrected']) for e in lc),'count',lc_errors+background)
    if t and 'tracking_state' in t[0]:
        add('recently_lost_frames',sum(int(e['tracking_state'])==3 for e in t),'frames')
        add('lost_frames',sum(int(e['tracking_state'])==4 for e in t),'frames')
    else:
        add('recently_lost_frames',None,'frames',['not_instrumented'])
        add('lost_frames',None,'frames',['not_instrumented'])
    for field,key in [('rss_kib','rss'),('pss_kib','pss')]:
        value=(memory_calcs[field] or {}).get('mean');other=(old.get(key) or {}).get('mean')
        if value is not None and (other is None or abs(value-other)>1e-7): agreement.append('summary_'+key)
    if trajectory:
        for k,v in trajectory.items():
            ov=(old.get('trajectory') or {}).get(k)
            if v is not None and (ov is None or abs(v-ov)>1e-10): agreement.append('summary_trajectory_'+k)
    if old['frames']!=len(t) or old['released_capacity_proxy_bytes']!=proxy: agreement.append('summary_counts')
    return dict(run=run.name,group=meta['variant'],repeat=int(run.name.rsplit('_r',1)[1]),
        build=meta['build'],mode=meta['mode'],return_code=meta['return_code'],
        core_reasons=sorted(set(core)),background_reasons=sorted(set(background)),
        file_issues=sorted(set(file_issues)),summary_disagreement=agreement,
        strict_original_valid=old['valid_measurement'],strict_original_reasons=old['invalid_reasons'],
        metrics=metrics,metric_reasons=metric_reasons,units=units,frame_window=[first,last])

def main():
    require_root()
    runs=sorted(p for p in (ROOT/'runs').iterdir() if (p/'summary.json').exists())
    if not runs: raise SystemExit('No completed attempts')
    baseline_inputs=json.loads((runs[0]/'metadata.json').read_text())['input_sha256']
    audits=[audit(p,baseline_inputs) for p in runs]
    (ROOT/'analysis').mkdir(parents=True,exist_ok=True)
    context(ROOT,audits)  # Check source/build identities before aggregating.
    dump(ROOT/'analysis/run_audits.json',audits)
    long=[];flat=[]
    keys=sorted(set(k for a in audits for k in a['metrics']))
    for a in audits:
        row={k:a[k] for k in ('run','group','repeat','build','mode','return_code','strict_original_valid')}
        row.update(core_reasons=';'.join(a['core_reasons']),background_reasons=';'.join(a['background_reasons']),
                   file_issues=';'.join(a['file_issues']))
        for k in keys:
            row[k]=a['metrics'].get(k)
            row[k+'_included']=not a['metric_reasons'].get(k,['missing'])
            long.append(dict(run=a['run'],group=a['group'],repeat=a['repeat'],metric=k,
                unit=a['units'].get(k,''),value=a['metrics'].get(k),included=row[k+'_included'],
                excluded_reasons=';'.join(a['metric_reasons'].get(k,['missing']))))
        flat.append(row)
    csv_write(ROOT/'analysis/per_run.csv',flat)
    csv_write(ROOT/'analysis/metrics_long.csv',long)
    groups=[g['id'] for g in json.loads((ROOT/'plan.json').read_text())['groups']]
    aggregates=[]
    for group in groups:
        subset=[a for a in audits if a['group']==group]
        for k in keys:
            values=[a['metrics'][k] for a in subset if k in a['metrics'] and not a['metric_reasons'][k]]
            aggregates.append(dict(group=group,metric=k,unit=next((a['units'][k] for a in subset if k in a['units']),''),
                attempted=len(subset),n=len(values),mean=statistics.mean(values) if values else None,
                sd=statistics.stdev(values) if len(values)>1 else None,
                min=min(values) if values else None,max=max(values) if values else None,
                excluded_runs=';'.join(a['run'] for a in subset if a['metric_reasons'].get(k,['missing']))))
    csv_write(ROOT/'analysis/group_summary.csv',aggregates)
    dump(ROOT/'analysis/aggregate.json',aggregates)
    exclusions=[r for r in long if not r['included']]
    csv_write(ROOT/'analysis/exclusions.csv',exclusions,list(long[0]))
    print(json.dumps(dict(attempts=len(audits),core_valid=sum(not a['core_reasons'] for a in audits),
        background_verified=sum(not a['background_reasons'] and a['return_code']==0 for a in audits),
        summary_disagreements=sum(len(a['summary_disagreement']) for a in audits)),sort_keys=True))

if __name__=='__main__': main()
