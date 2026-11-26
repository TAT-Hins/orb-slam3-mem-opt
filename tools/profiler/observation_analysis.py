"""Read-only, stage-resolved observation audit; outputs are always explicit and new."""
import argparse,csv,json,math,os,time
from pathlib import Path
from trajectory_and_memory_reference import strict_rows,weighted,percentiles,trajectory_metrics
RESOURCE_FIELDS=('sample_s','read_ms','user_ticks','system_ticks','minor_faults','major_faults',
                 'rchar','read_bytes','syscr','write_bytes','memory_psi_some_us','memory_psi_full_us','status')
def sample_resources(pid):
    start=time.monotonic();row={k:'' for k in RESOURCE_FIELDS};issues=[]
    try:
        # comm may contain spaces and parentheses; fields start after the final ')'.
        s=Path('/proc/{}/stat'.format(pid)).read_text().rsplit(')',1)[1].split()
        for key,index in [('minor_faults',7),('major_faults',9),('user_ticks',11),('system_ticks',12)]:row[key]=int(s[index])
    except (OSError,ValueError,IndexError) as e:issues.append('stat:'+type(e).__name__)
    try:
        d=dict(line.split(':',1) for line in Path('/proc/{}/io'.format(pid)).read_text().splitlines())
        for k in ('rchar','read_bytes','syscr','write_bytes'):row[k]=int(d[k])
    except (OSError,ValueError,KeyError) as e:issues.append('io:'+type(e).__name__)
    try:
        for line in Path('/proc/pressure/memory').read_text().splitlines():
            p=line.split();d=dict(x.split('=') for x in p[1:]);row['memory_psi_'+p[0]+'_us']=int(d['total'])
    except (OSError,ValueError,KeyError) as e:issues.append('psi:'+type(e).__name__)
    end=time.monotonic();row.update(sample_s=(start+end)/2,read_ms=1000*(end-start),status=';'.join(issues) or 'ok');return row

def analyze(run):
    run=Path(run);path=run/'profile_observations.csv'
    result=dict(schema=1,available=path.is_file(),issues=[],stages={},tracking={},background_verified=False,
                limitations=['Memory phase peaks are sampled lower bounds; lifetime HWM cannot isolate a phase.',
                 'Thread resource counters are per scope; process I/O includes concurrent work and observer reads.',
                 'PSI is host-wide, not attributed to this SLAM process.',
                 'Candidate events have no ground-truth place labels; they cannot alone establish precision/recall.',
                 'Worker return observations and shutdown state snapshots do not certify joined lifetime safety.'])
    if (run/'metadata.json').is_file():
        meta=json.loads((run/'metadata.json').read_text())
        result['execution']={k:meta.get(k) for k in ('return_code','failure','source_commit','cache_state')}
        if meta.get('return_code')!=0:result['issues'].append('process_exit:'+str(meta.get('return_code')))
        if meta.get('failure'):result['issues'].append('collector_failure')
    if (run/'run.log').exists() and 'ORB profiler observation write failed' in (run/'run.log').read_text(errors='replace'):
        result['issues'].append('observation_write_failed')
    if not path.is_file():
        if (run/'metadata.json').is_file() and meta.get('observation_schema')==1:
            result['issues'].append('missing_observation_file')
        return result
    try:rows=strict_rows(path,('seq','kind','start_s','end_s','object_id','thread','status','lost_rows','resource_valid'))
    except (OSError,ValueError) as e:result['issues'].append('observations:'+str(e));return result
    if [int(x['seq']) for x in rows]!=list(range(1,len(rows)+1)):result['issues'].append('sequence')
    pending={};scopes=[]
    for r in rows:
        a,b=float(r['start_s']),float(r['end_s'])
        if not math.isfinite(a+b) or b<a:result['issues'].append('clock')
        if int(r['lost_rows']):result['issues'].append('lost_observation_rows')
        key=(r['kind'],r['thread'],r['object_id'])
        if r['status']=='-2':pending[key]=pending.get(key,0)+1
        elif pending.get(key,0):
            pending[key]-=1;scopes.append(r)
    if (run/'metadata.json').is_file() and meta.get('observation_schema')==1 and meta.get('return_code')==0:
        if sum(r['kind']=='main_return' for r in rows)!=1:result['issues'].append('missing_main_return')
    result['unfinished_scopes']=[list(k)+[v] for k,v in pending.items() if v]
    if result['unfinished_scopes']:result['issues'].append('unfinished_scopes')
    memory=strict_rows(run/'profile_memory.csv',('sample_s','rss_kib','pss_kib')) if (run/'profile_memory.csv').exists() else []
    for r in scopes:
        a,b=float(r['start_s']),float(r['end_s']);stage=dict(object_id=int(r['object_id']),sensor_s=float(r['sensor_s']),
            thread=r['thread'],start_s=a,end_s=b,latency_ms=1000*(b-a),count=int(r['count']),auxiliary=int(r['auxiliary']),status=int(r['status']))
        for k in ('user_s','system_s','minor_faults','major_faults','rchar','read_bytes','syscr'):
            stage[k]=float(r[k]) if r.get(k)!='' and r.get('resource_valid')=='1' else None
        for k,tk in [('rss_kib','sample_s'),('pss_kib','pss_sample_s')]:
            selected=[x for x in memory if x.get(k)!='' and x.get(tk)!='' and a<=float(x[tk])<=b]
            stage[k+'_sampled_peak']=max([float(x[k]) for x in selected]) if selected else None
            calc=weighted(memory,k,a,b,tk,gap_limit=.2) if b-a>=.2 and len(selected)>=5 else None
            stage[k+'_weighted']=calc if calc and calc['coverage']>=.9 else None
        result['stages'].setdefault(r['kind'],[]).append(stage)
    result['event_counts']={k:sum(x['kind']==k for x in rows) for k in sorted(set(x['kind'] for x in rows))}
    result['timings']={k:percentiles([x['latency_ms'] for x in v]) for k,v in result['stages'].items()}
    result['diagnostic_results']=[{k:r[k] for k in ('kind','object_id','sensor_s','count','auxiliary','status','digest','thread')} for r in rows if r['kind'].endswith(('_result','_loop','_merge','_score','_candidate','_input'))]
    tracking=run/'profile_tracking.csv'
    if tracking.exists():
        frames=strict_rows(tracking,('sensor_time_s','latency_ms','tracking_state','start_monotonic_s','end_monotonic_s'))
        states={};episodes=[];current=None;overruns=0
        for i,r in enumerate(frames):
            state=r['tracking_state'];states[state]=states.get(state,0)+1
            if current is None or current['state']!=state:
                current=dict(state=state,start_sensor_s=float(r['sensor_time_s']),end_sensor_s=float(r['sensor_time_s']),frames=0);episodes.append(current)
            current['end_sensor_s']=float(r['sensor_time_s']);current['frames']+=1
            if i+1<len(frames) and float(r['latency_ms'])/1000>float(frames[i+1]['sensor_time_s'])-float(r['sensor_time_s']):overruns+=1
        result['tracking']=dict(state_counts=states,episodes=episodes,deadline_overruns=overruns,
            deadline_definition='Tracking call duration exceeds next sensor interval; replay is not a live drop-frame test',
            latency=percentiles([float(r['latency_ms']) for r in frames]))
    return result

def export(run,out,plots=False):
    out=Path(out)
    if out.exists():raise ValueError('Refusing to overwrite '+str(out))
    out.mkdir(parents=True);result=analyze(run)
    run=Path(run)
    if (run/'metadata.json').exists():
        meta=json.loads((run/'metadata.json').read_text());inputs=meta.get('inputs',{})
        if inputs.get('timestamps') and inputs.get('ground_truth') and (run/'f_KF_PROFILE.txt').exists():
            times=[float(x)*1e-9 for x in Path(inputs['timestamps']).read_text().splitlines() if x.strip()]
            try:
                result['trajectory']=trajectory_metrics(run/'f_KF_PROFILE.txt',Path(inputs['ground_truth']),len(times),times,with_details=True)
                # Per-pose values use one global alignment. Never realign each favorable segment.
                for name,rows in [('pose_errors',result['trajectory']['details']['poses']),('rpe_pairs',result['trajectory']['details']['rpe_pairs'])]:
                    write_csv(out/(name+'.csv'),rows)
            except (OSError,ValueError,IndexError) as error:
                # A damaged failed-run trajectory must not discard other collected observations.
                result['issues'].append('trajectory_export:'+type(error).__name__)
    (out/'audit.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    table=[]
    for kind,items in result['stages'].items():
        for item in items:
            row=dict(kind=kind,**{k:v for k,v in item.items() if not k.endswith('_weighted')})
            for name in ('rss_kib','pss_kib'):
                calc=item[name+'_weighted']
                for field in ('mean','coverage','max_gap_s'):
                    row[name+'_weighted_'+field]=calc.get(field) if calc else None
            table.append(row)
    write_csv(out/'stage_metrics.csv',table)
    write_csv(out/'diagnostic_results.csv',result.get('diagnostic_results',[]))
    if plots:
        import matplotlib;matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        for kind,items in result['stages'].items():
            fig,ax=plt.subplots(figsize=(8,4));ax.plot(range(1,len(items)+1),[x['latency_ms'] for x in items],'.-')
            ax.set(xlabel='Operation ordinal within this run',ylabel='Latency (ms)',title=kind+' | diagnostic observation, n='+str(len(items)))
            fig.tight_layout();fig.savefig(str(out/(kind+'.png')),dpi=150);fig.savefig(str(out/(kind+'.pdf')));plt.close(fig)
    return result

def write_csv(path,rows):
    if not rows:return
    keys=sorted(set(k for row in rows for k in row));
    with Path(path).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(rows)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--plots',action='store_true');a=p.parse_args()
    r=export(a.run,a.out,a.plots);print(json.dumps(dict(available=r['available'],issues=r['issues'])))
if __name__=='__main__':main()
