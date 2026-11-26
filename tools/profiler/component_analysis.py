"""Raw-derived component metrics and independent scientific figures."""
import csv
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import textwrap
from collections import defaultdict
from trajectory_and_memory_reference import weighted
from components import write_csv, write_json

SIGNATURE_KEYS={'vocabulary':['scalar_hash','bow_hash','direct_hash','word_hash','nodes','words'],
                'index':['scan_hash','refill_hash','erased','postings','words']}

def result_signature(record):
    result=[e for e in record['events'] if e['type']=='result']
    if len(result)!=1:raise ValueError('Exactly one workload result required')
    keys=SIGNATURE_KEYS['vocabulary' if record['case']=='vocabulary' else 'index']
    keys = keys + (['score_hash'] if record['case']=='vocabulary' and 'score_hash' in result[0] else [])
    return tuple(result[0][k] for k in keys)

def metrics_for(record,samples):
    """One observation per run/phase/metric; no inter-run curve pooling."""
    rows=[]
    def add(phase,metric,value,unit,n=1,status='available'):
        if value is not None and not math.isfinite(float(value)):raise ValueError('Non-finite metric')
        rows.append(dict(case=record['case'],mode=record['mode'],repeat=record['repeat'],phase=phase,
                         metric=metric,value=value,unit=unit,n_samples=n,status=status))
    add('lifecycle','peak_rss_mib',record['wait4']['ru_maxrss']/1024,'MiB')
    add('lifecycle','user_s',record['wait4']['ru_utime'],'s');add('lifecycle','system_s',record['wait4']['ru_stime'],'s')
    for event in record['events']:
        phase=event.get('phase')
        if event['type']=='metric':
            for k in ['seconds','user_s','system_s','minor_faults','major_faults','rchar','syscr','read_bytes']:
                if k in event:add(phase,k,event[k],'s' if k.endswith('_s') or k=='seconds' else 'bytes' if k in ['rchar','read_bytes'] else 'count')
            if event['operations']:add(phase,'ns_per_operation',1e9*event['seconds']/event['operations'],'ns/op')
            for key,time_key in [('rss_kib','sample_s'),('pss_kib','pss_sample_s')]:
                name=key.split('_')[0]
                eligible=[r for r in samples if r.get(time_key,'')!='' and event['start']<=float(r[time_key])<=event['end'] and r.get(key,'')!='']
                estimate=weighted(eligible,key,event['start'],event['end'],time_key,gap_limit=.20) if len(eligible)>=5 else None
                valid=estimate and estimate['coverage']>=.90 and event['seconds']>=.20
                add(phase,'weighted_'+name+'_mib',estimate['mean']/1024 if valid else None,'MiB',len(eligible),'available' if valid else 'insufficient temporal coverage')
                add(phase,name+'_coverage',estimate['coverage'] if estimate else None,'ratio',len(eligible),'available' if estimate else 'insufficient samples')
                add(phase,'sampled_peak_'+name+'_mib',max(float(r[key]) for r in eligible)/1024 if eligible else None,'MiB',len(eligible),'lower bound' if eligible else 'no in-phase sample')
        if event['type']=='checkpoint':
            group=[r for r in samples if r.get('checkpoint')==phase]
            if len(group)!=3:raise ValueError('Checkpoint requires three held snapshots')
            for key in ['smaps_rss_kib','smaps_pss_kib','rss_kib','pss_kib','anon_kib','swap_kib']:
                values=[float(r[key])/1024 for r in group if r.get(key,'')!='']
                add(phase,key.replace('_kib','_mib'),statistics.mean(values) if values else None,'MiB',len(values),'available' if len(values)==3 else 'incomplete snapshot')
            for key in ['capacity_bytes','live','retained_slots','nodes','words']:
                if key in event:add(phase,key,event[key],'bytes' if key.endswith('_bytes') else 'count')
            if 'live' in event:
                slots=event['retained_slots'];add(phase,'occupancy',event['live']/slots if slots else None,'ratio',1,'available' if slots else 'no retained slots')
                if record['mode']=='compact':add(phase,'retained_blocks',slots//4096,'count')
                if event['live']:add(phase,'capacity_bytes_per_posting',event['capacity_bytes']/event['live'],'bytes/posting')
    # Absolute process snapshots include variable first-touch/library baselines.
    # Subtract the same run's initial held state; retain negative values honestly.
    for metric in ['smaps_rss_mib','smaps_pss_mib']:
        initial=next((r['value'] for r in rows if r['phase']=='initial' and r['metric']==metric),None)
        if initial is not None:
            for r in list(rows):
                if r['metric']==metric and r['value'] is not None:
                    add(r['phase'],'delta_'+metric,r['value']-initial,'MiB',r['n_samples'])
    return rows

def summarize(rows):
    groups=defaultdict(list)
    for r in rows:
        if r['value'] is not None:groups[(r['case'],r['mode'],r['phase'],r['metric'],r['unit'])].append(float(r['value']))
    return [dict(case=k[0],mode=k[1],phase=k[2],metric=k[3],unit=k[4],n=len(v),mean=statistics.mean(v),sd=statistics.stdev(v) if len(v)>1 else 0)
            for k,v in sorted(groups.items())]

def analyze(study,out):
    study=Path(study);out=Path(out);out.mkdir(parents=True,exist_ok=False)
    plan=json.loads((study/'plan.json').read_text());records=[];rows=[];signatures={};attempts=[]
    for item in plan['schedule']:
        name='{case}-{mode}-{repeat:02d}'.format(**item);folder=study/name
        record=json.loads((folder/'record.json').read_text());records.append(record)
        if any(record[k]!=item[k] for k in ['case','mode','repeat','command']):raise ValueError('Schedule/record mismatch')
        if record['manifest']!=plan['manifest']:raise ValueError('Mixed build/source identities')
        attempts.append(dict(case=item['case'],mode=item['mode'],repeat=item['repeat'],returncode=record['returncode'],error=record['error'],path=str(folder)))
        if record['returncode'] or record['error']:continue
        sig=result_signature(record)
        if item['case'] in signatures and signatures[item['case']]!=sig:raise ValueError('Workload results differ across layouts/repeats')
        signatures[item['case']]=sig
        samples=list(csv.DictReader((folder/'memory.csv').open()))
        if len(samples)!=record['sample_count']:raise ValueError('Raw sample count mismatch')
        rows+=metrics_for(record,samples)
    summary=summarize(rows)
    write_csv(out/'attempts.csv',attempts);write_csv(out/'metrics_long.csv',rows);write_csv(out/'summary.csv',summary)
    write_json(out/'audit.json',{'planned':len(plan['schedule']),'attempted':len(attempts),'failed':sum(bool(r['returncode'] or r['error']) for r in attempts),
               'signature_matches':True,'signatures':signatures,'scope':'fresh-process components only; no SLAM, accuracy or concurrency validation',
               'short_stage_weighted_memory':'Unavailable unless duration >=0.2 s, >=5 samples, coverage >=0.90 and gaps <=0.20 s',
               'control_manifest':str(study.parent/('overhead-final' if (study.parent/'overhead-final').exists() else 'overhead')/'plan.json'),
               'analysis_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=str(Path(__file__).resolve().parents[2])).decode().strip(),
               'native_peak_scope':'wait4 includes pre-exec launch; small-case values may be launcher-dominated; never subtract or replace the raw peak',
               'primary_snapshot':'smaps_rollup Rss/Pss mean of three held snapshots per run; status RSS and shared PSS retained separately'})
    plot(rows,records,study,out)

def plot(rows,records,study,out):
    os.environ.setdefault('MPLCONFIGDIR',str(out/'matplotlib-cache'))
    import matplotlib;matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator
    plt.rcParams.update({'font.size':10,'axes.grid':True,'axes.axisbelow':True,'grid.alpha':.20})
    colors={'reference':'#D9822B','compact':'#2679B5'};figures=[]
    measured_commit=records[0]['manifest']['source_commit'][:10]
    def footer(fig,message):
        lines='\n'.join(textwrap.fill(line,100) for line in message.split('\n'))
        fig.text(.02,.02,lines,fontsize=7.5)
    def bars(case,metric,phases,title,ylabel,filename,scale=1,log=False,note=''):
        fig,ax=plt.subplots(figsize=(max(7,len(phases)*1.15),4.8))
        for m,mode in enumerate(['reference','compact']):
            for i,phase in enumerate(phases):
                vals=[float(r['value'])*scale for r in rows if r['case']==case and r['mode']==mode and r['phase']==phase and r['metric']==metric and r['value'] is not None]
                if not vals:continue
                x=i+(m-.5)*.34;mean=statistics.mean(vals);sd=statistics.stdev(vals) if len(vals)>1 else 0
                ax.bar(x,mean,.31,color=colors[mode],alpha=.75,label=mode if i==0 else None)
                ax.annotate('n='+str(len(vals)),(x,mean),xytext=(0,4),textcoords='offset points',ha='center',fontsize=6)
                ax.errorbar(x,mean,yerr=sd,fmt='none',color='#333333',capsize=3)
                ax.scatter([x+(j-(len(vals)-1)/2)*.026 for j in range(len(vals))],vals,color='#222222',s=13,zorder=3)
        ax.set_xticks(range(len(phases)));ax.set_xticklabels([s.replace('_','\n') for s in phases]);ax.set_ylabel(ylabel)
        if log:ax.set_yscale('log')
        elif not metric.startswith('delta_'):ax.set_ylim(bottom=0)
        ax.set_title(textwrap.fill(title,70));ax.legend(loc='best');footer(fig,'Source '+measured_commit+' | Release | profiler ON | effective n per bar | dots: runs; error bars: sample SD\n'+note)
        fig.tight_layout(rect=[0,.18,1,1]);fig.savefig(str(out/(filename+'.png')),dpi=170);fig.savefig(str(out/(filename+'.pdf')));plt.close(fig);figures.append(filename)
    bars('vocabulary','smaps_rss_mib',['initial','loaded','before_reload','reloaded','destroyed'],'Vocabulary: resident memory by state','RSS (MiB)','vocabulary-rss',note='Identical normalized text input; destruction leaves benchmark descriptor fixtures resident.')
    bars('vocabulary','smaps_pss_mib',['initial','loaded','before_reload','reloaded','destroyed'],'Vocabulary: apportioned resident memory by state','PSS (MiB)','vocabulary-pss')
    for metric,label in [('delta_smaps_rss_mib','RSS'),('delta_smaps_pss_mib','PSS')]:
        bars('vocabulary',metric,['loaded','reloaded','destroyed'],'Vocabulary: change from own initial state',label+' change (MiB)','vocabulary-delta-'+label.lower(),note='Within-process difference includes allocator/library first touches; not isolated object size.')
    bars('vocabulary','peak_rss_mib',['lifecycle'],'Vocabulary: native process-lifetime high-water mark','Peak RSS (MiB)','vocabulary-lifetime-peak',note='Includes launch, first load, queries, reload and destruction; not a first-load-only peak.')
    bars('vocabulary','seconds',['load','reload'],'Vocabulary: first load and replacement time','Wall time (s)','vocabulary-load-time',note='Warm file-cache protocol; sampler waiting is outside benchmark timing.')
    bars('vocabulary','ns_per_operation',['quantize','bow','direct_index','get_word','score'],'Vocabulary: query and descriptor access cost','ns / descriptor, getWord or score call','vocabulary-query-time',log=True,note='Synthetic fixed descriptors; BoW/direct costs include batch construction and output hashing.')
    bars('vocabulary','user_s',['load','reload'],'Vocabulary: loader user CPU cost','User CPU time (s)','vocabulary-user-cpu')
    bars('vocabulary','system_s',['load','reload'],'Vocabulary: loader kernel CPU cost','System CPU time (s)','vocabulary-system-cpu')
    bars('vocabulary','rchar',['load','reload'],'Vocabulary: logical read volume','Logical read volume (MiB)','vocabulary-logical-reads',scale=1/1048576,note='/proc/self/io rchar includes observer bookkeeping; not physical disk traffic.')
    bars('vocabulary','read_bytes',['load','reload'],'Vocabulary: storage read accounting','Accounted storage reads (MiB)','vocabulary-storage-reads',scale=1/1048576,note='Zero is possible with warm page cache; does not imply no text parsing or logical reads.')
    bars('vocabulary','minor_faults',['load','reload'],'Vocabulary: minor page faults','Minor faults (count)','vocabulary-minor-faults')
    bars('vocabulary','sampled_peak_rss_mib',['load','reload'],'Vocabulary: phase RSS sampled peaks','Sampled peak RSS (MiB)','vocabulary-phase-peaks',note='20 ms target RSS cadence; peaks are lower bounds, unlike native lifetime high-water.')
    for case,label in [('index-large','W=971814, P=500000'),('index-small','W=256, P=64')]:
        phases=['heads','first_insert','filled','partial','refilled','empty','cleared']
        bars(case,'smaps_rss_mib',phases,'Synthetic index: RSS ('+label+')','RSS (MiB)',case+'-rss',note='Partial deletion retains i % 10 == 0; synthetic pointer tokens are never dereferenced.')
        bars(case,'smaps_pss_mib',phases,'Synthetic index: PSS ('+label+')','PSS (MiB)',case+'-pss')
        for metric,kind in [('delta_smaps_rss_mib','RSS'),('delta_smaps_pss_mib','PSS')]:
            bars(case,metric,phases,'Synthetic index: change from own initial state ('+label+')',kind+' change (KiB)',case+'-delta-'+kind.lower(),scale=1024,note='Includes first-touch code/library and allocator effects; raw absolute snapshots are retained.')
        bars(case,'capacity_bytes',phases,'Synthetic index: modeled storage ('+label+')','Capacity proxy (KiB)',case+'-capacity',scale=1/1024,note='Not RSS: reference assumes 24-byte list nodes; compact counts allocated layout capacity.')
        bars(case,'occupancy',['first_insert','filled','partial','refilled'],'Synthetic index: reserved-slot utilization ('+label+')','Live entries / retained slots',case+'-occupancy',note='Reference counts live list nodes as retained slots; compact slots come in blocks of 4096.')
        bars(case,'seconds',['heads','first_insert','insert','scan','partial_erase','refill','erase_all','clear'],'Synthetic index: operation times ('+label+')','Wall time (s)',case+'-operation-time',log=True,note='Scan includes 16 traversals of all word heads and postings; deletion includes word-head scans.')
        bars(case,'peak_rss_mib',['lifecycle'],'Synthetic index: native lifetime peak ('+label+')','Peak RSS (MiB)',case+'-lifetime-peak',note='wait4 includes pre-exec launch; small-case peaks are launcher-dominated, not equal layout peaks.')
    # Curves preserve full individual durations; no zero fill, rescaling or favorable cropping.
    for key,label in [('rss_kib','RSS'),('pss_kib','PSS')]:
        fig,ax=plt.subplots(figsize=(9,4.8))
        for record in records:
            if record['case']!='vocabulary':continue
            name='{case}-{mode}-{repeat:02d}'.format(**record);samples=list(csv.DictReader((study/name/'memory.csv').open()))
            time_key='sample_s' if key=='rss_kib' else 'pss_sample_s'
            pairs=[(float(r[time_key])-record['start_s'],float(r[key])/1024) for r in samples if r.get(time_key,'')!='' and r.get(key,'')!='']
            ax.plot([p[0] for p in pairs],[p[1] for p in pairs],color=colors[record['mode']],alpha=.55,lw=.9,label=record['mode'] if record['repeat']==1 else None)
        ax.set_xlabel('Elapsed process time (s)');ax.set_ylabel(label+' (MiB)');ax.set_title('Vocabulary: full '+label+' curves, including reload');ax.legend()
        footer(fig,'Source '+measured_commit+' | Release | profiler ON | n=5/layout | curves include fixed sampler holds outside operation timers\nShared sampler: status RSS / smaps PSS; no curve padding or common-duration truncation.')
        fig.tight_layout(rect=[0,.18,1,1]);name='vocabulary-'+label.lower()+'-curves';fig.savefig(str(out/(name+'.png')),dpi=170);fig.savefig(str(out/(name+'.pdf')));plt.close(fig);figures.append(name)
    overhead_root=study.parent/('overhead-final' if (study.parent/'overhead-final').exists() else 'overhead')
    overhead=overhead_root/'per_run.csv'
    if overhead.exists():
        control=list(csv.DictReader(overhead.open()))
        control_commit=json.loads((overhead_root/'plan.json').read_text())['manifests']['on']['source_commit'][:10]
        for case,phases in [('vocabulary',['load','reload','quantize','get_word']),('index-large',['insert','scan','partial_erase','refill'])]:
            fig,ax=plt.subplots(figsize=(9,5))
            for j,(mode,switch) in enumerate([(m,s) for m in ['reference','compact'] for s in ['off','on']]):
                for i,phase in enumerate(phases):
                    values=[float(r['seconds']) for r in control if r['case']==case and r['mode']==mode and r['switch']==switch and r['phase']==phase]
                    x=i+(j-1.5)*.20
                    ax.bar(x,statistics.mean(values),.18,color=colors[mode],alpha=.4 if switch=='off' else .9,label=mode+' '+switch.upper() if i==0 else None)
                    ax.errorbar(x,statistics.mean(values),yerr=statistics.stdev(values),color='#333333',fmt='none',capsize=2)
                    ax.scatter([x+(k-1)*.025 for k in range(len(values))],values,color='#222222',s=12,zorder=3)
            ax.set_xticks(range(len(phases)));ax.set_xticklabels(phases);ax.set_yscale('log');ax.set_ylabel('Active benchmark wall time (s)')
            ax.set_title('Optional profiler hooks ON/OFF: '+case);ax.legend(ncol=2)
            footer(fig,'Source '+control_commit+' | Release | separate n=3/layout/switch; dots: runs; error bars: sample SD\nCommon external sampler stays active; ON adds checkpoints; not an isolated causal overhead estimate.')
            fig.tight_layout(rect=[0,.18,1,1]);name='profiler-control-'+case
            fig.savefig(str(out/(name+'.png')),dpi=170);fig.savefig(str(out/(name+'.pdf')));plt.close(fig);figures.append(name)
    write_json(out/'figures.json',figures)
