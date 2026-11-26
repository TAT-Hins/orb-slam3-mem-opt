#!/usr/bin/env python3
"""Build/run an approved GDB supplement or compare its raw data with a V/I batch.

Uses the maintained collector and auditor; no alternative sampling or numeric
metric implementation. Every output belongs to the explicit new study root.
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import statistics
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode=True
from paths import ROOT, LAB, REPO, require_root
from audit_study import audit, common_inputs, csv_write, digest, dump
from trajectory_and_memory_reference import strict_rows

CORE_METRICS=('rss_mean_mib','pss_mean_mib','lifetime_peak_rss_mib',
              'startup_sampled_peak_rss_mib','tracking_p95_ms','tracking_p99_ms',
              'ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','gt_pose_coverage',
              'processed_frames','process_lifetime_s')

PLOT_METRICS=(
    ('rss_mean_mib','Time-weighted RSS','MiB','First Tracking start through last Tracking end.'),
    ('pss_mean_mib','Time-weighted PSS','MiB','First Tracking start through last Tracking end.'),
    ('startup_sampled_peak_rss_mib','Startup sampled RSS peak','MiB','Process start through first Tracking start; sampled lower bound.'),
    ('lifetime_peak_rss_mib','Process lifetime peak RSS','MiB','wait4 high-water RSS over the child process lifetime.'),
    ('tracking_p95_ms','Tracking P95','ms','Percentile within each run, then equal-weight mean across eligible runs.'),
    ('tracking_p99_ms','Tracking P99','ms','Percentile within each run, then equal-weight mean across eligible runs.'),
    ('ate_rmse_m_se3','ATE RMSE','m','Rigid SE(3) alignment without scale; nearest GT within 10 ms.'),
    ('rpe_translation_rmse_m','Fixed one-second translation RPE','m','One-second pose pairs with 10 ms tolerance.'),
    ('pose_coverage','Exported / input pose coverage','fraction','Denominator: all 3,682 input frames.'),
    ('processed_frames','Processed frames','frames','Diagnostic count for every attempt; full input does not imply normal exit.'),
    ('archive_end_count','Successful archives','KeyFrames','Archive is disabled in baseline and V/I configurations.'),
    ('released_count','Release events','KeyFrames','Release is disabled in baseline, V/I and archive control.'),
    ('release_proxy_mib','Released capacity proxy','MiB proxy','Container-capacity proxy, not measured RSS/PSS reduction.'),
    ('archive_allocated_mib','Allocated archive storage','MiB disk','Allocated file blocks; disk storage is not process RAM.'))

def git(*args):
    return subprocess.check_output(['git']+list(args),cwd=str(REPO)).decode().strip()

def event(root,kind,**kwargs):
    row=dict(kind=kind,utc=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),**kwargs)
    with (root/'workflow.jsonl').open('a') as f:f.write(json.dumps(row,sort_keys=True)+'\n')
    print(json.dumps(row,sort_keys=True),flush=True)

def reuse_runtime_build(origin,destination,commit):
    """Copy only runtime artifacts after proving all non-tool Git bytes agree."""
    manifest=json.loads((origin/'build-manifest.json').read_text())
    if manifest.get('build_returncode')!=0 or manifest.get('tracked_dirty'):
        raise ValueError('Cannot reuse failed/dirty build: '+str(origin))
    changed=git('diff','--name-only',manifest['commit'],commit).splitlines()
    if any(not p.startswith('tools/profiler/') for p in changed):
        raise ValueError('Runtime source differs from compiled origin')
    for name,sha in manifest['sha256'].items():
        if digest(origin/name)!=sha:raise ValueError('Changed original artifact: '+name)
    destination.mkdir(parents=True)
    for name in list(manifest['sha256'])+['CMakeCache.txt']:
        target=destination/name;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(str(origin/name),str(target))
    shutil.copy2(str(origin/'build-manifest.json'),str(destination/'compile-origin-manifest.json'))
    manifest.update(artifact_kind='reused_runtime_bundle',reused_from=str(origin),
                    validated_source_commit=commit,tool_only_changes=changed)
    dump(destination/'build-manifest.json',manifest)
    event(ROOT,'runtime_build_reused',origin=str(origin),destination=str(destination),
          compiled_commit=manifest['commit'],validated_commit=commit)

def workflow(plan):
    assert not git('status','--porcelain')
    for name in plan['groups']:
        config=plan['configuration'][name]
        build=ROOT/'builds'/config['build_id']
        manifest=build/'build-manifest.json'
        if not manifest.exists() and plan.get('reuse_build_root'):
            subprocess.check_call(['git','checkout',config['branch']],cwd=str(REPO))
            assert git('rev-parse','HEAD')==config['commit'] and not git('status','--porcelain')
            reuse_runtime_build(Path(plan['reuse_build_root'])/config['build_id'],build,config['commit'])
        if manifest.exists():
            m=json.loads(manifest.read_text())
            if m.get('build_returncode')==0 and m.get('validated_source_commit',m['commit'])==config['commit']:
                event(ROOT,'build_retained',group=name)
                continue
            raise RuntimeError('Retained failed/incomplete build: '+str(build))
        subprocess.check_call(['git','checkout',config['branch']],cwd=str(REPO))
        assert git('rev-parse','HEAD')==config['commit'] and not git('status','--porcelain')
        command=['python3',str(REPO/'tools/profiler/build.py'),'--build-dir',str(build),
                 '--profile','--jobs','2','--define','ORB_KF_ASAN=OFF']
        for key,value in sorted(config['switches'].items()):
            command+=['--define','ORB_KF_'+key.upper()+'='+('ON' if value else 'OFF')]
        event(ROOT,'build_begin',group=name,command=command)
        with (ROOT/('build-'+config['build_id']+'-driver.log')).open('w') as f:
            result=subprocess.call(command,cwd=str(REPO),stdout=f,stderr=subprocess.STDOUT)
        event(ROOT,'build_end',group=name,return_code=result)
        if result:raise RuntimeError('Build failed: '+name)
    env=os.environ.copy()
    env.update(plan['environment'])
    (ROOT/'runs').mkdir(exist_ok=True)
    for index,entry in enumerate(plan['schedule'],1):
        config=plan['configuration'][entry['group']]
        run=ROOT/'runs'/entry['run']
        if run.exists():
            if (run/'metadata.json').is_file() and (run/'summary.json').is_file():
                event(ROOT,'run_retained',index=index,run=entry['run'])
                continue
            raise RuntimeError('Retained incomplete attempt: '+str(run))
        subprocess.check_call(['git','checkout',config['branch']],cwd=str(REPO))
        assert git('rev-parse','HEAD')==config['commit'] and not git('status','--porcelain')
        command=['python3',str(REPO/'tools/profiler/run_study.py'),'--study-root',str(ROOT),
                 'run','--source',config['source'],'--variant',entry['group'],
                 '--mode',config['mode'],'--build','Release','--run',entry['run'],
                 '--switches',json.dumps(config['switches'],sort_keys=True),
                 '--build-dir',str(ROOT/'builds'/config['build_id']),
                 '--vocabulary',plan['vocabulary'],'--interval','0.1','--pss-interval','1.0',
                 '--timeout','1200']
        event(ROOT,'run_begin',index=index,run=entry['run'],command=command)
        with (ROOT/('collector-'+entry['run']+'.log')).open('w') as f:
            result=subprocess.call(command,cwd=str(REPO),env=env,stdout=f,stderr=subprocess.STDOUT)
        if result:
            event(ROOT,'collector_error',index=index,run=entry['run'],return_code=result)
            raise RuntimeError('Collector error; retained attempt: '+str(run))
        summary=json.loads((run/'summary.json').read_text())
        event(ROOT,'run_end',index=index,run=entry['run'],return_code=summary['return_code'],
              frames=summary['frames'],strict_reasons=summary['invalid_reasons'])
    subprocess.check_call(['git','checkout','mem_opt_phase_1_GDB'],cwd=str(REPO))
    event(ROOT,'workflow_complete',scheduled=len(plan['schedule']))

def configuration_issues(run,meta,expected,plan):
    issues=[]
    if meta['source_commit']!=expected['commit'] or meta['mode']!=expected['mode'] or meta['switches']!=expected['switches']:
        issues.append('declared_configuration_mismatch')
    if meta['build']!='Release' or meta['interval_s']!=.1 or meta['pss_interval_s']!=1.0 or meta['timeout_s']!=1200:
        issues.append('measurement_controls_mismatch')
    for key,value in plan['environment'].items():
        if meta['environment'].get(key)!=value:issues.append('environment:'+key)
    if meta['environment'].get('GLIBC_TUNABLES') or meta['environment'].get('LD_PRELOAD'):
        issues.append('unexpected_allocator_or_preload')
    if meta['command'][1]!=plan['vocabulary'] or digest(Path(meta['command'][1]))!=plan['vocabulary_sha256']:
        issues.append('vocabulary_mismatch')
    build=Path(meta['build_dir'])
    manifest=json.loads((build/'build-manifest.json').read_text())
    if manifest.get('validated_source_commit',manifest['commit'])!=meta['source_commit'] or manifest.get('build_returncode')!=0 or manifest.get('tracked_dirty'):
        issues.append('build_source_mismatch')
    if manifest.get('reused_from'):
        changed=git('diff','--name-only',manifest['commit'],meta['source_commit']).splitlines()
        if any(not p.startswith('tools/profiler/') for p in changed):issues.append('reused_runtime_source_changed')
        original=json.loads((build/'compile-origin-manifest.json').read_text())
        if original['sha256']!=manifest['sha256'] or original['commit']!=manifest['commit']:
            issues.append('reused_build_origin_mismatch')
    cache=(build/'CMakeCache.txt').read_text()
    for key,value in dict(profiler=True,asan=False,**expected['switches']).items():
        prefix='ORB_DBOW_'+key[5:].upper() if key.startswith('dbow_') else 'ORB_KF_'+key.upper()
        if prefix+':BOOL='+('ON' if value else 'OFF') not in cache:issues.append('cache:'+key)
    for name,sha in manifest['sha256'].items():
        if digest(build/name)!=sha:issues.append('build_bytes:'+name)
    return issues

def aggregate(records):
    result=[]
    for group in dict.fromkeys(r['label'] for r in records):
        subset=[r for r in records if r['label']==group]
        for metric in sorted(set(k for r in subset for k in r['metrics'])):
            vals=[r['metrics'][metric] for r in subset if not r['metric_reasons'].get(metric,['missing'])]
            result.append(dict(group=group,metric=metric,n=len(vals),attempted=len(subset),
                mean=statistics.mean(vals) if vals else None,sd=statistics.stdev(vals) if len(vals)>1 else None,
                min=min(vals) if vals else None,max=max(vals) if vals else None,
                excluded_runs=';'.join(r['run'] for r in subset if r['metric_reasons'].get(metric,['missing']))))
    return result

def analyze(plan):
    prior=Path(plan['reference_study'])
    pplan=json.loads((prior/'plan.json').read_text())
    baseline=json.loads((prior/'runs/baseline_r1/metadata.json').read_text())['input_sha256']
    analysis=ROOT/'analysis';analysis.mkdir(exist_ok=True)
    records=[]
    for batch,root,p,entries in [('VI',prior,pplan,pplan['schedule']),('GDB',ROOT,plan,plan['schedule'])]:
        for entry in entries:
            run=root/'runs'/entry['run']
            meta=json.loads((run/'metadata.json').read_text())
            expected=dict(p['configuration'][entry['group']])
            expected.setdefault('mode','baseline')
            record=audit(run,baseline)
            issues=configuration_issues(run,meta,expected,plan)
            issues+=record['summary_disagreement']
            if meta['variant']!=entry['group']:issues.append('variant_label')
            for key in record['metric_reasons']:
                record['metric_reasons'][key]=sorted(set(record['metric_reasons'][key]+issues))
            record['core_reasons']=sorted(set(record['core_reasons']+issues))
            record.update(batch=batch,path=str(run),label=('VI baseline' if entry['group']=='baseline' else entry['group'])
                          if batch=='VI' else ('New baseline' if entry['group']=='baseline' else entry['group']),
                          source_commit=meta['source_commit'],switches=meta['switches'],
                          input_sha256=meta['input_sha256'],build_dir=meta['build_dir'])
            record['binary_source_commit']=json.loads((Path(meta['build_dir'])/'build-manifest.json').read_text())['commit']
            records.append(record)
    assert len(records)==45
    summaries=aggregate(records)
    dump(analysis/'audit.json',records)
    csv_write(analysis/'summary.csv',summaries)
    long=[]
    flat=[]
    for r in records:
        row={k:r[k] for k in ['batch','label','run','repeat','return_code','source_commit','strict_original_valid']}
        row.update(core_reasons=';'.join(r['core_reasons']),background_reasons=';'.join(r['background_reasons']))
        for metric,value in r['metrics'].items():
            reasons=r['metric_reasons'][metric]
            row[metric]=value;row[metric+'_included']=not reasons
            long.append(dict(batch=r['batch'],group=r['label'],run=r['run'],metric=metric,
                             unit=r['units'][metric],value=value,included=not reasons,reasons=';'.join(reasons)))
        flat.append(row)
    fields=list(dict.fromkeys(k for r in flat for k in r))
    csv_write(analysis/'per_run.csv',flat,fields)
    csv_write(analysis/'metrics_long.csv',long)
    csv_write(analysis/'exclusions.csv',[r for r in long if not r['included']],list(long[0]))
    table={(r['group'],r['metric']):r for r in summaries}
    comparisons=[]
    for group,control in [('New baseline','VI baseline'),('V','VI baseline'),('I','VI baseline'),('V+I','VI baseline')]+[
        (group,control) for group in ('G+D+B','G+D','G+B') for control in ('New baseline','Archive control')]:
        for metric in CORE_METRICS:
            a,b=table.get((group,metric)),table.get((control,metric))
            comparisons.append(dict(group=group,control=control,metric=metric,n=(a or {}).get('n',0),
                control_n=(b or {}).get('n',0),difference=a['mean']-b['mean'] if a and b and a['n'] and b['n'] else None,
                scope='cross-batch descriptive' if (group,control)==('New baseline','VI baseline') else 'within-batch descriptive'))
    csv_write(analysis/'comparisons.csv',comparisons)
    if plan.get('per_metric_figures'):plot_metrics(records,summaries)
    else:plot(records,summaries)
    reports(records,summaries,comparisons,plan)
    event(ROOT,'analysis_complete',attempts=len(records),core_eligible=sum(not r['core_reasons'] for r in records))

def plot_metrics(records,summaries):
    """Render one common axis per metric, using the audited per-run values."""
    output=ROOT/'analysis/per-metric'
    output.mkdir(parents=True,exist_ok=True)
    os.environ.setdefault('MPLCONFIGDIR',str(output/'matplotlib-cache'))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    groups=list(dict.fromkeys(r['label'] for r in records))
    colors=dict(zip(groups,['#4c566a','#0072b2','#009e73','#d55e00','#666666','#b79a20','#7b2cbf','#cc79a7','#56b4e9']))
    table={(s['group'],s['metric']):s for s in summaries}
    source={r['label']:r['source_commit'][:8] for r in records}
    binary={r['label']:r.get('binary_source_commit',r['source_commit'])[:8] for r in records}
    provenance=('Source checkouts: VI base '+source['VI baseline']+'; V/I '+source['V']+
                '; new base '+source['New baseline']+'; G/D/B '+source['G+D+B']+'.\n'+
                'Binary origins: VI base '+binary['VI baseline']+'; V/I '+binary['V']+
                '; new base '+binary['New baseline']+'; G/D/B '+binary['G+D+B']+'.')
    plt.rcParams.update({'font.size':11,'axes.titlesize':12,'legend.fontsize':9})
    index=['# One metric per figure\n\n',
           'All existing V, I, V+I, G+D+B, G+D and G+B observations share one axis per metric, with both profiler-only baselines and archive control. '
           'The baselines are not pooled. V/I and G/D/B are different batches; comparisons are descriptive. '
           'No single-field G/D/B or joint V/I/G/D/B run is invented.\n\n',
           'Release; EuRoC MH_01_easy; PF ON. Archive control includes AR/QG/SD/JL; release arms retain geometry. '
           'Baseline and V/I use runtime baseline mode; archive control uses archive; G/D/B use reclaim.\n\n',
           provenance.replace('\n','  \n')+'\n\n',
           'Dots are attempts in left-to-right repeat order r1–r5 within each group. Bars show eligible mean ± sample SD; gray x values are excluded from that metric. '
           'Tracking percentiles are calculated per run before averaging. The CSVs retain every value and exclusion reason.\n\n']
    def save(fig,name,title,note):
        fig.suptitle(title+' | Release | MH_01_easy | PF ON',fontsize=15,y=.985)
        fig.text(.035,.91,provenance,fontsize=8,va='top')
        fig.text(.035,.025,note+'\nCross-batch description; baselines remain separate. AR/QG/SD/JL apply only to archive/reclaim.',fontsize=9,va='bottom')
        fig.savefig(str(output/name)+'.png',dpi=165)
        fig.savefig(str(output/name)+'.pdf')
        plt.close(fig)
        index.append('## '+title+'\n\n'+note+'\n\n!['+title+']('+name+'.png)\n\n[PDF]('+name+'.pdf)\n\n')
    selected_metrics={m for m,_,_,_ in PLOT_METRICS}
    csv_write(output/'summary.csv',[s for s in summaries if s['metric'] in selected_metrics])
    values=[]
    for metric,title,unit,definition in PLOT_METRICS:
        fig=plt.figure(figsize=(15,8));ax=fig.add_axes([.075,.22,.9,.57])
        ax.axvspan(3.5,len(groups)-.5,color='#e7dfcf',alpha=.18)
        ax.axvline(3.5,color='#888888',ls='--',lw=.8)
        for i,g in enumerate(groups):
            s=table[(g,metric)]
            if s['n']:
                ax.bar(i,s['mean'],color=colors[g],alpha=.65)
                if s['sd'] is not None:ax.errorbar(i,s['mean'],yerr=s['sd'],fmt='none',capsize=4,color='#333333')
            else:ax.text(i,.03,'N/A',transform=ax.get_xaxis_transform(),ha='center')
            for r in records:
                if r['label']!=g:continue
                value=r['metrics'].get(metric);reasons=r['metric_reasons'].get(metric,['unavailable'])
                values.append(dict(batch=r['batch'],group=g,run=r['run'],repeat=r['repeat'],metric=metric,
                                   value=value,unit=unit,included=not reasons,reasons=';'.join(reasons)))
                if value is not None:
                    ax.scatter(i+(r['repeat']-3)*.055,value,color=colors[g] if not reasons else '#999999',
                               marker='o' if not reasons else 'x',s=30,zorder=5)
        ax.set_xticks(range(len(groups)))
        ax.set_xticklabels([g.replace(' baseline','\nbaseline').replace(' control','\ncontrol')+
                            '\n(n={}/{})'.format(table[(g,metric)]['n'],table[(g,metric)]['attempted']) for g in groups],fontsize=9)
        ax.set_ylabel(unit);ax.set_xlim(-.6,len(groups)-.4);ax.grid(axis='y',alpha=.2)
        ax.text(1.5,1.025,'Existing V/I batch',transform=ax.get_xaxis_transform(),ha='center',fontsize=10)
        ax.text(6,1.025,'New G/D/B batch',transform=ax.get_xaxis_transform(),ha='center',fontsize=10)
        ax.legend(handles=[Line2D([],[],marker='o',ls='',color='#444444',label='Included attempt'),
                           Line2D([],[],marker='x',ls='',color='#999999',label='Excluded attempt'),
                           Line2D([],[],color='#333333',label='Error bars: sample SD')],loc='best')
        save(fig,metric,title,definition+' Bars: eligible means; n=eligible/attempted; no magnitude exclusions.')
    csv_write(output/'plot-data.csv',values)
    styles=['-','--','-.',':',(0,(7,2))]
    for field,title in [('rss_kib','RSS curves'),('pss_kib','PSS curves')]:
        clock='sample_s' if field=='rss_kib' else 'pss_sample_s'
        metric=field[:3]+'_mean_mib'
        fig=plt.figure(figsize=(16,10));ax=fig.add_axes([.07,.24,.9,.55])
        data=[];counts={}
        for r in records:
            first,last=r['frame_window']
            if first is None:continue
            rows=strict_rows(Path(r['path'])/'profile_memory.csv',(clock,field))
            points=[(float(x[clock])-first,float(x[field])/1024) for x in rows
                    if x[clock] and x[field] and first<=float(x[clock])<=last]
            counts.setdefault(r['label'],[]).append(len(points))
            ok=not r['metric_reasons'][metric]
            ax.plot([x for x,y in points],[y for x,y in points],color=colors[r['label']] if ok else '#999999',
                    alpha=.75 if ok else .4,lw=.9,linestyle=styles[r['repeat']-1])
            data.extend(dict(batch=r['batch'],group=r['label'],run=r['run'],repeat=r['repeat'],
                             included=ok,time_s=x,value_mib=y) for x,y in points)
        ax.set_xlabel('Seconds from each run\'s first Tracking start');ax.set_ylabel('MiB');ax.grid(alpha=.2)
        ax.legend(handles=[Line2D([],[],color=colors[g],label=g+' (n={}/{}; samples {}–{})'.format(
            table[(g,metric)]['n'],table[(g,metric)]['attempted'],min(counts[g]),max(counts[g]))) for g in groups],fontsize=8,loc='best')
        stem=field[:3]+'_curves'
        csv_write(output/(stem+'.csv'),data)
        save(fig,stem,title,'All 45 attempts retain their own endpoints; no padding, trimming or averaging of curves.\n'
             'r1 solid; r2 dashed; r3 dash-dot; r4 dotted; r5 long dashed. Gray curves denote excluded attempts.')
    (output/'index.md').write_text(''.join(index))
    dump(output/'manifest.json',dict(figures=[m for m,_,_,_ in PLOT_METRICS]+['rss_curves','pss_curves'],
                                    attempts=len(records),groups=groups,source_commits=source,binary_origins=binary))

def plot(records,summaries):
    os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'analysis/matplotlib-cache'))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    groups=list(dict.fromkeys(r['label'] for r in records))
    colors=dict(zip(groups,['#4c566a','#0072b2','#009e73','#d55e00','#8c8c8c','#b79a20','#7b2cbf','#cc79a7','#56b4e9']))
    labels={g:g.replace(' baseline','\nbaseline').replace(' control','\ncontrol') for g in groups}
    table={(s['group'],s['metric']):s for s in summaries}
    plt.rcParams.update({'font.size':10,'axes.titlesize':11,'figure.titlesize':15,'legend.fontsize':8})
    def bars(ax,metric,title,unit,subset=None):
        selected=subset or groups
        for i,g in enumerate(selected):
            s=table.get((g,metric))
            if s and s['n']:
                ax.bar(i,s['mean'],color=colors[g],alpha=.65)
                if s['sd'] is not None:ax.errorbar(i,s['mean'],yerr=s['sd'],fmt='none',capsize=3,color='#333333')
            else:ax.text(i,.03,'N/A',transform=ax.get_xaxis_transform(),ha='center')
            for r in records:
                if r['label']!=g:continue
                v=r['metrics'].get(metric)
                if v is None:continue
                ok=not r['metric_reasons'].get(metric,['missing'])
                ax.scatter(i+(r['repeat']-3)*.045,v,color=colors[g] if ok else '#999999',
                           marker='o' if ok else 'x',s=19,zorder=5)
        ticklabels=[labels[g]+'\n(n={})'.format(table.get((g,metric),{}).get('n',0)) for g in selected]
        ax.set_xticks(range(len(selected)));ax.set_xticklabels(ticklabels,fontsize=8)
        ax.set_title(title);ax.set_ylabel(unit);ax.grid(axis='y',alpha=.2)
    def save(fig,name,foot):
        versions={r['label']:r['source_commit'][:8] for r in records}
        fig.text(.015,.945,'Measured commits: VI baseline '+versions['VI baseline']+'; V/I/V+I '+versions['V']+
                 '; new baseline '+versions['New baseline']+'; archive/reclaim '+versions['G+D+B']+
                 '. PF ON; V/I runtime mode: baseline.',fontsize=8,va='bottom')
        fig.text(.015,.012,foot,fontsize=9,va='bottom')
        fig.tight_layout(rect=(0,.075,1,.925),h_pad=2)
        fig.savefig(str(ROOT/'analysis'/name)+'.png',dpi=165)
        fig.savefig(str(ROOT/'analysis'/name)+'.pdf')
        plt.close(fig)
    def curves(ax,batch,field):
        subset=[r for r in records if r['batch']==batch]
        tk='sample_s' if field=='rss_kib' else 'pss_sample_s'
        counts={}
        for r in subset:
            first,last=r['frame_window']
            if first is None:continue
            rows=strict_rows(Path(r['path'])/'profile_memory.csv',(tk,field))
            xy=[(float(x[tk])-first,float(x[field])/1024) for x in rows
                if x[tk] and x[field] and first<=float(x[tk])<=last]
            counts.setdefault(r['label'],[]).append(len(xy))
            ok=not r['metric_reasons'].get(field[:3]+'_mean_mib',['missing'])
            ax.plot([x for x,y in xy],[y for x,y in xy],color=colors[r['label']] if ok else '#999999',
                    alpha=.6,lw=.8,linestyle=['-','--','-.',':',(0,(5,1,1,1))][r['repeat']-1])
        handles=[Line2D([0],[0],color=colors[g],label=g+' (n=5; samples {}-{})'.format(min(v),max(v))) for g,v in counts.items()]
        ax.legend(handles=handles,fontsize=7,loc='best')
        ax.set_xlabel('Seconds from first Tracking start');ax.set_ylabel('MiB');ax.grid(alpha=.2)
    fig,axes=plt.subplots(2,2,figsize=(17,11),sharey='row')
    curves(axes[0,0],'VI','rss_kib');curves(axes[0,1],'GDB','rss_kib')
    axes[0,0].set_title('Existing V/I batch: RSS, 20 retained attempts')
    axes[0,1].set_title('New G/D/B supplement: RSS, 25 attempts')
    bars(axes[1,0],'rss_mean_mib','Time-weighted RSS','MiB')
    bars(axes[1,1],'pss_mean_mib','Time-weighted PSS','MiB')
    fig.suptitle('Full SLAM: memory | Release | MH_01_easy | five attempts/configuration')
    save(fig,'figure_1_memory','Dots = runs; bars = metric-eligible means +/- sample SD; gray x = excluded. Curves retain their endpoints.\n'
         'VI and new GDB are different batches; archive control includes QG/SD/JL/AR. Full PSS curves are saved separately.')
    fig,axes=plt.subplots(1,2,figsize=(17,9),sharey=True)
    curves(axes[0],'VI','pss_kib');curves(axes[1],'GDB','pss_kib')
    axes[0].set_title('Existing V/I batch: PSS');axes[1].set_title('New G/D/B supplement: PSS')
    fig.suptitle('Full SLAM: PSS curves | Release | MH_01_easy')
    save(fig,'figure_1b_pss_curves','Five attempts/configuration; no padding/trimming. Dashed styles distinguish repeats. Cross-batch differences are descriptive.')
    fig,axes=plt.subplots(2,2,figsize=(17,10))
    for ax,metric,title,unit in zip(axes.flat,
        ['startup_sampled_peak_rss_mib','lifetime_peak_rss_mib','tracking_p95_ms','tracking_p99_ms'],
        ['Startup sampled RSS peak','Process lifetime peak RSS','Mean of per-run Tracking P95','Mean of per-run Tracking P99'],
        ['MiB','MiB','ms','ms']):bars(ax,metric,title,unit)
    fig.suptitle('Full SLAM: peak memory and overhead | Release | MH_01_easy')
    save(fig,'figure_2_peak_cost','Startup samples end at first Tracking start; lifetime peak is wait4. Dots = attempts; error bars = sample SD.\n'
         'GDB includes background-lifecycle repairs and archive I/O; VI does not. Their performance differences are not isolated module effects.')
    fig,axes=plt.subplots(2,2,figsize=(17,10))
    for ax,metric,title,unit in zip(axes.flat,
        ['ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','processed_frames'],
        ['ATE RMSE: rigid SE(3), no scale','Fixed 1 s translation RPE','Exported/input pose coverage','Processed frames (all attempts)'],
        ['m','m','fraction','frames']):bars(ax,metric,title,unit)
    fig.suptitle('Full SLAM: trajectory and completion | Release | MH_01_easy')
    save(fig,'figure_3_trajectory','Nearest GT <=10 ms; one-second RPE pair tolerance <=10 ms. Coverage denominators and counts are in CSV.\n'
         'High errors are retained. Process exit, data quality, verified background completion and trajectory fidelity are separate judgments.')
    gdb=['Archive control','G+D+B','G+D','G+B']
    fig,axes=plt.subplots(2,2,figsize=(14,9))
    for ax,metric,title,unit in zip(axes.flat,
        ['archive_end_count','released_count','release_proxy_mib','archive_allocated_mib'],
        ['Successful archives','Release events','Released capacity proxy (not RAM)','Allocated archive files'],
        ['KeyFrames','KeyFrames','MiB proxy','MiB disk']):bars(ax,metric,title,unit,gdb)
    fig.suptitle('G/D/B supplement: release behavior and storage')
    save(fig,'figure_4_release_storage','Archive control performs the same archival without release. Capacity proxies exclude some container/allocator costs.\n'
         'Disk allocation and released capacity are not measured RSS/PSS reductions. VI does not perform archival or payload release.')

def reports(records,summaries,comparisons,plan):
    table={(s['group'],s['metric']):s for s in summaries}
    groups=list(dict.fromkeys(r['label'] for r in records))
    def fmt(g,k,d=3):
        s=table.get((g,k))
        if not s or not s['n']:return 'N/A (n=0)'
        f='{:.'+str(d)+'f}'
        return f.format(s['mean'])+' ± '+(f.format(s['sd']) if s['sd'] is not None else 'N/A')+' (n='+str(s['n'])+')'
    def tab(headers,rows):
        return '| '+' | '.join(headers)+' |\n| '+' | '.join('---' for h in headers)+' |\n'+''.join('| '+' | '.join(map(str,r))+' |\n' for r in rows)
    def diff(g,c,k):return next(x['difference'] for x in comparisons if (x['group'],x['control'],x['metric'])==(g,c,k))
    def delta(g,c,k,d=3):
        x=diff(g,c,k)
        return format(x,'+.'+str(d)+'f') if x is not None else 'N/A'
    mem=[[g]+[fmt(g,k) for k in ['rss_mean_mib','pss_mean_mib','lifetime_peak_rss_mib','tracking_p95_ms','tracking_p99_ms']] for g in groups]
    traj=[[g]+[fmt(g,k,5) for k in ['ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','gt_pose_coverage']] for g in groups]
    disk=[[g]+[fmt(g,k) for k in ['archive_end_count','released_count','release_proxy_mib','archive_allocated_mib','archive_p95_ms']] for g in groups if g in ['Archive control','G+D+B','G+D','G+B']]
    completion=[[g,sum(r['return_code']==0 for r in records if r['label']==g),
        sum(not r['core_reasons'] for r in records if r['label']==g),
        sum(not r['background_reasons'] and r['return_code']==0 for r in records if r['label']==g)] for g in groups]
    provenance=[]
    for g in groups:
        r=next(r for r in records if r['label']==g)
        provenance.append([g,r['source_commit'],r.get('binary_source_commit',r['source_commit']),
                           'archive' if g=='Archive control' else 'reclaim' if g in ('G+D+B','G+D','G+B') else 'baseline'])
    excluded=[r for r in records if r['batch']=='GDB' and
              (r['core_reasons'] or r['metric_reasons']['rss_mean_mib'] or r['metric_reasons']['pss_mean_mib'])]
    framework=[r for r in records if r['batch']=='GDB' and r['label']!='New baseline']
    verified=sum(not r['core_reasons'] and not r['background_reasons'] and r['return_code']==0 for r in framework)
    lifecycle_ok=sum(not r['background_reasons'] and r['return_code']==0 for r in framework)
    base_count=next(x[1] for x in completion if x[0]=='New baseline')
    base_rpe=[r for r in records if r['label']=='New baseline' and not r['metric_reasons']['rpe_translation_rmse_m']]
    for en in [True,False]:
        text=('# G/D/B supplement to the full-SLAM V/I study\n\n' if en else '# 完整 SLAM V/I 实验的 G/D/B 补充数据\n\n')
        text+=('## 1. Changes and controls\n\n' if en else '## 1. 修改内容与控制条件\n\n')
        text+=('G/D/B release retired-KeyFrame feature-lookup grids, descriptors and BoW/direct-index data after archival. V compacts global vocabulary storage; I compacts database postings. '
               'The three release configurations are G+D+B, G+D and G+B, with AR/QG/SD/JL and retained geometry. Archive control enables the same support modules with every release switch OFF. '
               'The baseline is from mem_opt_base with profiling ON and no functional optimization or lifecycle repair. No single-field G/D/B or joint V/I/G/D/B run is included.\n\n'
               if en else 'G/D/B 在归档后释放退役关键帧的特征查找网格、描述子和 BoW/直接索引数据；V 压紧全局词典，I 压紧数据库倒排索引。'
               '三种释放配置为 G+D+B、G+D、G+B，均启用 AR/QG/SD/JL 并保留几何数组。archive 对照启用相同辅助模块，关闭全部释放开关。'
               '基线来自 mem_opt_base，开启维测，不启用功能优化或生命周期修复。本批没有 G/D/B 单独运行或 V/I 与 G/D/B 联合组合。\n\n')
        text+=('All five new configurations have five fresh-process attempts in the same fixed interleaved schedule. The existing 20 V/I attempts are read-only references. '
               'Controls: MH_01_easy stereo-inertial, normalized vocabulary, GCC7/OpenCV4.4/Pangolin0.6 Release, viewer OFF, OMP/BLAS threads=1, MALLOC_ARENA_MAX=2, '
               'RSS/PSS intervals 0.1/1.0 s, timeout 1200 s. Commands, switches and hashes are in plan.json and metadata; baselines are not pooled.\n\n'
               if en else '新增五种配置各运行五次独立进程，使用同一固定交错顺序；已有 V/I 的 20 次仅只读引用。控制条件：MH_01_easy 双目惯性输入、统一词典、'
               'GCC7/OpenCV4.4/Pangolin0.6 Release、关闭查看器、OMP/BLAS 单线程、MALLOC_ARENA_MAX=2、RSS/PSS 间隔 0.1/1.0 秒、超时 1200 秒。'
               '命令、开关和哈希见 plan.json 与元数据；两个 baseline 不合并。\n\n')
        text+=tab(['Configuration','Checked-out source','Binary compile origin','Runtime mode'] if en else ['配置','核验源码提交','二进制原编译提交','运行模式'],provenance)+'\n'
        text+=('Upstream base: 4452a3c4ab75b1cde34e5505a36ec3f9edcdc4c4. All measured baselines contain common instrumentation. '
               if en else '上游基点：4452a3c4ab75b1cde34e5505a36ec3f9edcdc4c4。所有实测 baseline 都包含公共维测代码。')
        text+=(('The new attempts reuse checksum-verified runtime artifacts from the previous supplement. All tracked files outside tools/profiler agree between original compile and current commits. '
                'Original build manifests and compile identities are retained; this is new execution data, not a new compilation.\n\n'
                if en else '新尝试复用前批经过哈希核验的运行二进制；原编译提交与当前提交在 tools/profiler 之外的受版本管理文件完全一致。'
                '原构建清单与编译身份保留；这是新执行数据，不是重新编译。\n\n') if plan.get('reuse_build_root') else
               ('Build identities are retained separately from later report-only updates.\n\n' if en else '构建身份与后续报告工具更新分别保留。\n\n'))
        text+=('## 2. Measurements\n\n' if en else '## 2. 实测结果\n\n')
        text+=('Each cell is mean ± sample SD (effective n); percentiles are computed per run before averaging.\n\n' if en else '单元格为均值 ± 样本标准差（有效 n）；先逐次计算分位数再取均值。\n\n')
        text+=tab(['Group','RSS MiB','PSS MiB','Peak RSS MiB','Tracking P95 ms','Tracking P99 ms'] if en else ['组别','RSS MiB','PSS MiB','峰值 RSS MiB','Tracking P95 ms','Tracking P99 ms'],mem)+'\n'
        text+=tab(['Group','ATE m','1 s RPE m','Export/input','Associated/eligible GT'] if en else ['组别','ATE m','1 秒 RPE m','导出/输入','关联/可评估 GT'],traj)+'\n'
        text+=tab(['Group','Archives','Releases','Capacity proxy MiB','Disk MiB','Archive P95 ms'] if en else ['组别','归档数','释放数','容量代理 MiB','磁盘 MiB','归档 P95 ms'],disk)+'\n'
        text+=tab(['Group','Exit 0 /5','Input eligible /5','Background verified /5'] if en else ['组别','退出 0 /5','输入合格 /5','后台验证 /5'],completion)+'\n'
        text+=('RSS/PSS means span first Tracking start to last Tracking end; wait4 peak covers the process lifetime. ATE uses rigid SE(3), no scale, nearest GT within 10 ms. '
               'RPE pairs are one second apart within 10 ms. Coverage denominators are 3,682 inputs and inputs with GT within 10 ms. Curves keep their individual endpoints.\n\n'
               if en else 'RSS/PSS 均值覆盖首帧 Tracking 开始至末帧结束；wait4 峰值覆盖进程全生命周期。ATE 使用无尺度校正的 SE(3) 刚体对齐，最近 GT 关联容差 10 ms。'
               'RPE 为一秒间隔且容差 10 ms 的配对。覆盖率分母为 3,682 个输入及 10 ms 内有 GT 的输入。曲线保留各自终点。\n\n')
        if plan.get('per_metric_figures'):
            text+=('[All 16 independent figures and plotting data](analysis/per-metric/index.md).\n\n' if en else '[全部 16 组独立图表与绘图数据](analysis/per-metric/index.md)。\n\n')
        else:
            for stem in ['figure_1_memory','figure_1b_pss_curves','figure_2_peak_cost','figure_3_trajectory','figure_4_release_storage']:
                text+='!['+stem+'](analysis/'+stem+'.png)\n\n'
        text+=('## 3. Interpretation and limits\n\n' if en else '## 3. 判断与限制\n\n')
        if excluded:
            text+=tab(['New quality issue','Exit','Core reasons','RSS reasons','PSS reasons'] if en else ['新增质量问题','退出码','核心原因','RSS 原因','PSS 原因'],
                      [[r['run'],r['return_code'],'; '.join(r['core_reasons']) or '-',
                        '; '.join(r['metric_reasons']['rss_mean_mib']) or '-',
                        '; '.join(r['metric_reasons']['pss_mean_mib']) or '-'] for r in excluded])+'\n'
        text+=('Every attempt is retained. Process failures and quality failures are excluded per metric, never replaced; large error values are not magnitude exclusions. '
               'Normal exit with full input: '+str(base_count)+'/5 new baseline attempts; baseline/V/I background completion remains unverified. '
               'Declared archive/release and background checks passed for '+str(lifecycle_ok)+'/'+str(len(framework))+' new framework attempts; '+str(verified)+'/'+str(len(framework))+' also passed core comparison checks. These are recorded checks, not a proof of concurrent-reader safety.\n\n'
               if en else '全部尝试均保留；进程或数据质量失败按指标排除，不补跑，不按误差大小删除数据。新 baseline 正常退出且完整输入为 '+str(base_count)+'/5；'
               'baseline/V/I 的后台结束仍未验证。新增框架运行 '+str(lifecycle_ok)+'/'+str(len(framework))+' 通过已声明的归档／释放与后台检查，其中 '+str(verified)+'/'+str(len(framework))+' 也通过核心比较检查；这些记录检查不是并发读取安全的证明。\n\n')
        different=[g for g in groups if table[(g,'rss_mean_mib')]['n']!=table[(g,'pss_mean_mib')]['n']]
        if different:
            counts='; '.join(g+' RSS n='+str(table[(g,'rss_mean_mib')]['n'])+', PSS n='+str(table[(g,'pss_mean_mib')]['n']) for g in different)
            text+=('Different eligible memory samples: '+counts+'. RSS and PSS group means therefore need not preserve their per-process ordering.\n\n'
                   if en else '内存指标的有效样本不同：'+counts+'。因此 RSS/PSS 组均值不一定保留单个进程中两者的大小关系。\n\n')
        latency=[r for r in records if r['batch']=='GDB' and not r['metric_reasons']['tracking_p95_ms']]
        if latency:
            high=max(latency,key=lambda r:r['metrics']['tracking_p95_ms'])
            others=[r['metrics']['tracking_p95_ms'] for r in latency if r['label']==high['label'] and r['run']!=high['run']]
            detail=high['run']+' ('+high['label']+'): P95 '+format(high['metrics']['tracking_p95_ms'],'.3f')+' ms, P99 '+format(high['metrics']['tracking_p99_ms'],'.3f')+' ms'
            if others:detail+='; other eligible repeats P95 '+format(min(others),'.3f')+'–'+format(max(others),'.3f')+' ms'
            text+=('Largest retained new Tracking P95: '+detail+'. It remains included, and the cause is undetermined; its influence on the mean/SD is not an isolated module-cost estimate.\n\n'
                   if en else '保留的新增 Tracking P95 最大值：'+detail+'。该值继续纳入统计，原因未确定；它对均值／标准差的影响不能当作某模块的独立开销估计。\n\n')
        contrast=[]
        for g,c in [('V','VI baseline'),('I','VI baseline'),('V+I','VI baseline')]+[(g,c) for g in ['G+D+B','G+D','G+B'] for c in ['New baseline','Archive control']]:
            d=diff(g,c,'rss_mean_mib')
            judgment=('Supported in observations' if en else '支持观测方向') if d is not None and d<0 else ('Insufficient / not supported' if en else '不足／不支持')
            contrast.append([g,c,delta(g,c,'rss_mean_mib'),delta(g,c,'tracking_p95_ms'),delta(g,c,'ate_rmse_m_se3',5),judgment])
        text+=tab(['Configuration','Control','RSS delta MiB','Tracking P95 delta ms','ATE delta m','Lower RSS evidence'] if en else ['配置','对照','RSS 差 MiB','Tracking P95 差 ms','ATE 差 m','RSS 降低证据'],contrast)+'\n'
        text+=('New versus earlier baseline RSS difference: '+delta('New baseline','VI baseline','rss_mean_mib')+' MiB. '
               'Each contrast uses its stated control; comparisons to new baseline include all support changes, while archive controls these shared modules more narrowly. '
               'Cross-batch V/I versus G/D/B comparisons are descriptive and not isolated module effects.\n\n'
               if en else '新旧 baseline RSS 均值相差 '+delta('New baseline','VI baseline','rss_mean_mib')+' MiB。各项比较使用其明确对照；相对新 baseline 包含辅助模块整体变化，'
               '相对 archive 更聚焦释放变化。跨批次 V/I 与 G/D/B 比较仅描述观测，不能独立归因于某模块。\n\n')
        text+=('Storage and latency costs remain explicit above: archive bytes are disk allocation, capacity proxies are not RSS/PSS savings, and archive-operation latency is not a per-frame additive delay. '
               'Fewer release switches do not proportionally reduce the present archive payload. Accuracy equivalence is insufficiently evidenced. Positive ATE deltas are retained and cannot be dismissed as noise or assigned to a module from these diagnostics. '
               'Normal exit and low memory do not certify fidelity. Five unpaired repeats do not establish causality, significance, concurrent correctness or target-device real-time behavior.\n\n'
               if en else '存储与延迟代价见上表：归档字节是磁盘分配量，容量代理不是 RSS/PSS 节省，归档操作延迟不能直接加到每帧。减少释放开关不会按比例减少当前归档载荷。'
               '精度等价证据不足。ATE 正增量保留，现有诊断不能将其当作噪声忽略或归因到某模块。正常退出和低内存不能证明精度保真。'
               '五次非配对重复不能确立因果、显著性、并发正确性或目标设备实时性。\n\n')
        if base_rpe:
            high=max(base_rpe,key=lambda r:r['metrics']['rpe_translation_rmse_m'])
            text+=('Largest retained successful new-baseline RPE: '+high['run']+' = '+format(high['metrics']['rpe_translation_rmse_m'],'.5f')+' m.\n\n'
                   if en else '保留的成功新 baseline 中最大 RPE：'+high['run']+' = '+format(high['metrics']['rpe_translation_rmse_m'],'.5f')+' m。\n\n')
        text+=('For students: SLAM estimates how a camera moves while building a map. V/I pack stored information more tightly; G/D/B free selected data after a keyframe retires. '
               'The figures show changes in memory, time and motion error together, but cannot alone determine why a trajectory changes.\n'
               if en else '给初学者的说明：SLAM 一边估计相机怎样移动，一边建立地图。V/I 把已有信息存得更紧凑；G/D/B 在关键帧退役后释放选定数据。'
               '图表同时展示内存、时间和运动误差变化，但单凭这些图不能确定轨迹变化的原因。\n')
        (ROOT/('report.md' if en else 'report-zh.md')).write_text(text)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['execute','analyze','plot-metrics'])
    args=parser.parse_args();require_root()
    plan=json.loads((ROOT/'plan.json').read_text())
    if args.action=='execute':workflow(plan)
    elif args.action=='analyze':analyze(plan)
    else:
        records=json.loads((ROOT/'analysis/audit.json').read_text())
        summaries=aggregate(records)
        frozen={(r['group'],r['metric']):r for r in csv.DictReader((ROOT/'analysis/summary.csv').open())}
        for row in summaries:
            old=frozen[(row['group'],row['metric'])]
            if int(old['n'])!=row['n']:raise ValueError('Changed effective sample count')
            for key in ('mean','sd'):
                if (row[key] is None and old[key]!='') or (row[key] is not None and abs(float(old[key])-row[key])>1e-10):
                    raise ValueError('Changed frozen summary: '+key)
        plot_metrics(records,summaries)
        print(json.dumps(dict(figures=16,attempts=len(records),output=str(ROOT/'analysis/per-metric'))))

if __name__=='__main__':main()
