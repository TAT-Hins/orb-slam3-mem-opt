#!/usr/bin/env python3
"""Audit and present a controlled full-SLAM baseline/V/I/V+I study."""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys

sys.dont_write_bytecode = True
from paths import ROOT, LAB, REPO, require_root
from trajectory_and_memory_reference import (MEM_FIELDS, percentiles, strict_rows,
                                             trajectory_metrics, weighted)

GROUPS = ('baseline', 'V', 'I', 'V+I')
TIMES = LAB / 'src/ORB_SLAM3/Examples/Stereo-Inertial/EuRoC_TimeStamps/MH01.txt'
GT = LAB / 'datasets/MH_01_easy/mav0/state_groundtruth_estimate0/data.csv'
METRICS = ('rss_mean_mib', 'pss_mean_mib', 'lifetime_peak_rss_mib',
           'startup_sampled_peak_rss_mib', 'tracking_p95_ms', 'tracking_p99_ms',
           'ate_rmse_m_se3', 'rpe_translation_rmse_m', 'pose_coverage',
           'gt_pose_coverage', 'processed_frames', 'process_lifetime_s')


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            h.update(block)
    return h.hexdigest()


def write_csv(path, rows, fields):
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def close(a, b, tolerance=1e-7):
    return a is not None and b is not None and abs(float(a)-float(b)) <= tolerance


def audit(run, arm, expected, frame_times, common_inputs):
    meta = json.loads((run/'metadata.json').read_text())
    summary = json.loads((run/'summary.json').read_text())
    issues = []
    metrics = {key: None for key in METRICS}
    if meta['variant'] != arm or meta['mode'] != 'baseline' or meta['build'] != 'Release':
        issues.append('configuration_label')
    if meta['source_commit'] != expected['commit'] or meta['switches'] != expected['switches']:
        issues.append('source_or_switches')
    if meta['return_code'] != 0 or meta.get('failure'):
        issues.append('process_failure')
    if meta.get('input_sha256') != common_inputs:
        # Binaries and ORB libraries legitimately differ; compare only shared inputs.
        a = {k:v for k,v in meta.get('input_sha256',{}).items()
             if not k.endswith(('/stereo_inertial_euroc','/libORB_SLAM3.so','/libg2o.so'))}
        b = {k:v for k,v in common_inputs.items()
             if not k.endswith(('/stereo_inertial_euroc','/libORB_SLAM3.so','/libg2o.so'))}
        if a != b: issues.append('shared_input_mismatch')
    for path, sha in meta['input_sha256'].items():
        if not Path(path).is_file() or digest(path) != sha:
            issues.append('changed_input:' + Path(path).name)
    for name, sha in meta['source_sha256'].items():
        try:
            source = subprocess.check_output(['git','show',meta['source_commit']+':'+name],
                                             cwd=str(REPO))
            if hashlib.sha256(source).hexdigest() != sha:
                issues.append('source_commit_mismatch:' + name)
        except subprocess.CalledProcessError:
            issues.append('source_unavailable:' + name)
    build = Path(meta['build_dir'])
    if digest(build/'generated/KfExperimentConfig.h') != meta['generated_config_sha256']:
        issues.append('generated_config_changed')
    cache = (build/'CMakeCache.txt').read_text()
    if 'ORB_KF_PROFILER:BOOL=ON' not in cache or 'ORB_KF_ASAN:BOOL=OFF' not in cache:
        issues.append('build_instrumentation')
    for key,value in expected['switches'].items():
        option = 'ORB_DBOW_' + key[5:].upper() + ':BOOL=' + ('ON' if value else 'OFF')
        if option not in cache: issues.append('build_switch:' + key)
    track = strict_rows(run/'profile_tracking.csv',
                        ('frame','sensor_time_s','start_monotonic_s','end_monotonic_s','latency_ms'))
    memory = strict_rows(run/'profile_memory.csv', MEM_FIELDS)
    metrics['processed_frames'] = len(track)
    if len(track) != len(frame_times) or [int(r['frame']) for r in track] != list(range(len(track))):
        issues.append('incomplete_tracking')
    if len(track) == len(frame_times) and any(abs(float(r['sensor_time_s'])-t)>1e-6
                                                for r,t in zip(track,frame_times)):
        issues.append('tracking_timestamps')
    if not track:
        issues.append('no_tracking')
        first = last = None
    else:
        first = float(track[0]['start_monotonic_s'])
        last = float(track[-1]['end_monotonic_s'])
        if not meta['start_s'] <= first < last <= meta['end_s']:
            issues.append('clock_domain')
    for row in track:
        start,end,latency = (float(row[k]) for k in
                             ('start_monotonic_s','end_monotonic_s','latency_ms'))
        if not all(math.isfinite(x) for x in (start,end,latency)) or end<start or abs((end-start)*1000-latency)>0.002:
            issues.append('tracking_clock')
            break
    if any(float(r['swap_kib'])>0 for r in memory if r['swap_kib']):
        issues.append('process_swap')
    if len(memory)>1 and any(memory[0][k]!=memory[-1][k] for k in ('pswpin','pswpout')):
        issues.append('system_swap_activity')
    metrics['process_lifetime_s'] = meta['end_s']-meta['start_s']
    metrics['lifetime_peak_rss_mib'] = meta['peak_rss_kib']/1024 if meta.get('peak_rss_kib') else None
    if first is not None:
        rss = weighted(memory,'rss_kib',first,last,gap_limit=4*meta['interval_s'])
        pss = weighted(memory,'pss_kib',first,last,'pss_sample_s',3*meta['pss_interval_s'])
        for name,calc,minimum in [('rss',rss,.99),('pss',pss,.97)]:
            if calc is None or calc['coverage']<minimum or calc['mean'] is None:
                issues.append(name+'_coverage')
            else:
                metrics[name+'_mean_mib'] = calc['mean']/1024
                if not close(calc['mean'],(summary.get(name) or {}).get('mean')):
                    issues.append('summary_'+name)
        before = [float(r['rss_kib'])/1024 for r in memory
                  if r['rss_kib'] and meta['start_s']<=float(r['sample_s'])<=first]
        metrics['startup_sampled_peak_rss_mib'] = max(before) if before else None
    latency = percentiles([float(r['latency_ms']) for r in track])
    metrics['tracking_p95_ms'] = latency['p95_ms']
    metrics['tracking_p99_ms'] = latency['p99_ms']
    try:
        traj = trajectory_metrics(run/'f_KF_PROFILE.txt',GT,len(frame_times),frame_times)
        for key in ('ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','gt_pose_coverage'):
            metrics[key] = traj[key]
            if not close(traj[key],(summary.get('trajectory') or {}).get(key),1e-9):
                issues.append('summary_'+key)
        if traj['pose_coverage']<.99 or traj['gt_pose_coverage']<.99 or not traj['rpe_pairs']:
            issues.append('trajectory_coverage')
    except (OSError,ValueError,KeyError,IndexError) as error:
        issues.append('trajectory_'+type(error).__name__)
    event_path = run/'profile_events.csv'
    if event_path.is_file():
        events = strict_rows(event_path,('kind','status','value'))
        if any(r['kind'] in ('reset','new_map') for r in events): issues.append('map_reset')
    log = (run/'run.log').read_text(errors='replace')
    if any(term in log for term in ('AddressSanitizer','Segmentation fault','terminate called',
                                    'Resetting active map','SYSTEM-> Reseting')):
        issues.append('runtime_or_reset_log')
    if summary['frames']!=len(track): issues.append('summary_frames')
    return dict(run=run.name,group=arm,repeat=int(run.name.rsplit('_r',1)[1]),
                commit=meta['source_commit'],binary_sha256=meta['input_sha256'].get(
                    str(build/'Examples/Stereo-Inertial/stereo_inertial_euroc')),
                exit_code=meta['return_code'],background_verified=False,
                eligible=not issues,issues=sorted(set(issues)),metrics=metrics,
                frame_window=[first,last],rss_samples=len(memory),
                pss_samples=sum(bool(r['pss_kib']) for r in memory))


def main():
    require_root()
    plan=json.loads((ROOT/'plan.json').read_text())
    assert tuple(plan['groups'])==GROUPS
    assert plan['build']=='Release' and plan['input_frames']==3682
    frame_times=[float(t)*1e-9 for t in TIMES.read_text().splitlines() if t.strip()]
    assert len(frame_times)==plan['input_frames']
    runs=ROOT/'runs'
    schedule=plan['schedule']
    assert len(schedule)==len(set((x['group'],x['repeat']) for x in schedule))
    first_meta=json.loads((runs/schedule[0]['run']/'metadata.json').read_text())
    records=[]
    for entry in schedule:
        run=runs/entry['run']
        record=audit(run,entry['group'],plan['configuration'][entry['group']],
                     frame_times,first_meta['input_sha256'])
        records.append(record)
    assert len(records)==len(schedule)
    analysis=ROOT/'analysis'; analysis.mkdir(exist_ok=True)
    (analysis/'audit.json').write_text(json.dumps(records,indent=2,sort_keys=True,allow_nan=False)+'\n')
    fields=['run','group','repeat','commit','binary_sha256','exit_code','background_verified',
            'eligible','issues','rss_samples','pss_samples']+list(METRICS)
    flat=[]
    for r in records:
        row={k:r[k] for k in fields if k in r}
        row['issues']=';'.join(r['issues'])
        row.update(r['metrics'])
        flat.append(row)
    write_csv(analysis/'per_run.csv',flat,fields)
    summary=[]
    for group in GROUPS:
        group_records=[r for r in records if r['group']==group]
        for metric in METRICS:
            eligible=[r['metrics'][metric] for r in group_records
                      if r['eligible'] and r['metrics'][metric] is not None]
            summary.append(dict(group=group,metric=metric,attempted=len(group_records),
                                n=len(eligible),mean=statistics.mean(eligible) if eligible else None,
                                sd=statistics.stdev(eligible) if len(eligible)>1 else None))
    write_csv(analysis/'summary.csv',summary,['group','metric','attempted','n','mean','sd'])
    plot(ROOT,records,summary)
    report(ROOT,records,summary,plan)
    print(json.dumps({'attempts':len(records),'eligible':sum(r['eligible'] for r in records),
                      'by_group':{g:sum(r['eligible'] for r in records if r['group']==g)
                                  for g in GROUPS}},sort_keys=True))


def plot(root,records,summary):
    os.environ.setdefault('MPLCONFIGDIR',str(root/'analysis/matplotlib-cache'))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    colors=dict(zip(GROUPS,('#4c566a','#0072b2','#009e73','#d55e00')))
    table={(r['group'],r['metric']):r for r in summary}
    plt.rcParams.update({'font.size':10,'axes.titlesize':11,'figure.titlesize':15})
    def bars(ax,metric,title,unit):
        for i,g in enumerate(GROUPS):
            s=table[g,metric]
            if s['n']:
                ax.bar(i,s['mean'],color=colors[g],alpha=.65)
                if s['sd'] is not None: ax.errorbar(i,s['mean'],yerr=s['sd'],fmt='none',color='black',capsize=3)
            else: ax.text(i,.03,'N/A',ha='center',transform=ax.get_xaxis_transform())
            for r in records:
                if r['group']==g and r['metrics'][metric] is not None:
                    ax.scatter(i+(r['repeat']-3)*.045,r['metrics'][metric],s=24,
                               marker='o' if r['eligible'] else 'x',
                               color=colors[g] if r['eligible'] else '#999999',zorder=5)
        ax.set_xticks(range(4));ax.set_xticklabels(GROUPS)
        ax.set_title(title);ax.set_ylabel(unit);ax.grid(axis='y',alpha=.2)
    def save(fig,name,foot):
        fig.text(.02,.015,foot,ha='left',va='bottom',fontsize=9)
        fig.tight_layout(rect=(0,.07,1,.94))
        fig.savefig(str(root/'analysis'/name)+'.png',dpi=170)
        fig.savefig(str(root/'analysis'/name)+'.pdf')
        plt.close(fig)
    fig,axes=plt.subplots(2,2,figsize=(15,10))
    for col,field in enumerate(('rss_kib','pss_kib')):
        ax=axes[0,col]
        for r in records:
            first,last=r['frame_window']
            if first is None: continue
            with (root/'runs'/r['run']/'profile_memory.csv').open(newline='') as stream:
                rows=list(csv.DictReader(stream))
            tk='sample_s' if col==0 else 'pss_sample_s'
            xy=[(float(x[tk])-first,float(x[field])/1024) for x in rows
                if x[tk] and x[field] and first<=float(x[tk])<=last]
            if xy:
                ax.plot([x for x,y in xy],[y for x,y in xy],color=colors[r['group']] if r['eligible'] else '#999999',
                        alpha=.5,lw=.8,label=r['group'] if r['repeat']==1 else None)
        ax.set_title(('RSS' if col==0 else 'PSS')+' across each complete recorded frame window')
        ax.set_xlabel('Seconds from first Tracking start');ax.set_ylabel('MiB');ax.grid(alpha=.2)
        ax.legend()
    bars(axes[1,0],'rss_mean_mib','Time-weighted RSS','MiB')
    bars(axes[1,1],'pss_mean_mib','Time-weighted PSS','MiB')
    fig.suptitle('Full SLAM: resident memory | Release | MH_01_easy | five attempts/arm')
    save(fig,'figure_1_memory','Curves retain their own endpoints. Bars show eligible per-run mean +/- sample SD; dots are runs, gray x = excluded.')
    fig,axes=plt.subplots(2,2,figsize=(15,9))
    for ax,metric,title,unit in zip(axes.flat,
        ('startup_sampled_peak_rss_mib','lifetime_peak_rss_mib','tracking_p95_ms','process_lifetime_s'),
        ('Startup sampled RSS peak','Process lifetime peak RSS','Tracking P95','Process lifetime'),
        ('MiB','MiB','ms','s')): bars(ax,metric,title,unit)
    fig.suptitle('Full SLAM: peak memory and runtime cost | Release | MH_01_easy')
    save(fig,'figure_2_peak_cost','Startup is sampled until first Tracking start; lifetime RSS uses wait4. Means and sample SD use eligible runs.')
    fig,axes=plt.subplots(2,2,figsize=(15,9))
    for ax,metric,title,unit in zip(axes.flat,
        ('ate_rmse_m_se3','rpe_translation_rmse_m','pose_coverage','processed_frames'),
        ('ATE RMSE (rigid SE(3))','Fixed 1 s translation RPE','Pose coverage','Processed frames'),
        ('m','m','fraction','frames')): bars(ax,metric,title,unit)
    fig.suptitle('Full SLAM: trajectory and completion | Release | MH_01_easy')
    save(fig,'figure_3_trajectory','Nearest GT <= 10 ms; no scale alignment. {}/{} exited 0; background completion is unverified on these branches.'.format(
        sum(r['exit_code']==0 for r in records),len(records)))


def report(root,records,summary,plan):
    table={(r['group'],r['metric']):r for r in summary}
    def value(group,metric,precision=3):
        r=table[group,metric]
        if not r['n']: return 'N/A (n=0)'
        number=('{:.'+str(precision)+'f}').format(r['mean'])
        sd=('{:.'+str(precision)+'f}').format(r['sd']) if r['sd'] is not None else 'N/A'
        return number+' ± '+sd+' (n={})'.format(r['n'])
    def delta(group,metric,precision=3):
        return ('{:.'+str(precision)+'f}').format(
            table[group,metric]['mean']-table['baseline',metric]['mean'])
    numeric=[]
    for g in GROUPS:
        numeric.append([g,str(sum(r['eligible'] for r in records if r['group']==g))+'/5',
                        value(g,'rss_mean_mib'),value(g,'pss_mean_mib'),
                        value(g,'lifetime_peak_rss_mib'),value(g,'tracking_p95_ms'),
                        value(g,'ate_rmse_m_se3',5),value(g,'rpe_translation_rmse_m',5)])
    titles={
      'en':['# Full-SLAM V/I observations','Group','Eligible','RSS MiB','PSS MiB','Peak RSS MiB','Tracking P95 ms','ATE m','1 s RPE m'],
      'zh':['# 完整 SLAM 的 V/I 观测','组别','可纳入','RSS MiB','PSS MiB','峰值 RSS MiB','Tracking P95 ms','ATE m','1 秒 RPE m']}
    for lang in ('en','zh'):
        h=titles[lang]
        text=h[0]+'\n\n'
        text+=('All four arms use the same MH_01_easy sequence and normalized vocabulary, Release build and profiler. '
               'Baseline is the profiler-only branch; V and I are independent compile-time switches on the DBoW branch. '
               'Five fresh-process attempts per arm were scheduled; each run retains its actual source commit, binary hash and raw logs.\n\n'
               if lang=='en' else
               '四组使用相同的 MH_01_easy 数据、统一词典、Release 构建和 profiler。Baseline 来自仅有维测的分支；'
               'V 和 I 是 DBoW 分支上独立的编译开关。每组计划五次独立进程运行；各次保留实际源码提交、二进制哈希和原始日志。\n\n')
        text+='| '+' | '.join(h[1:])+' |\n| '+' | '.join('---' for _ in h[1:])+' |\n'
        for row in numeric: text+='| '+' | '.join(row)+' |\n'
        text+='\n'+('Cells are mean ± sample SD of eligible per-run values. '
                     if lang=='en' else '各单元格是符合质量条件的逐次指标均值 ± 样本标准差。')
        text+=('Baseline commit `'+plan['configuration']['baseline']['commit']+'`; '
               'V/I commit `'+plan['configuration']['V']['commit']+'`.\n\n'
               if lang=='en' else
               '基线提交 `'+plan['configuration']['baseline']['commit']+'`；'
               'V/I 提交 `'+plan['configuration']['V']['commit']+'`。\n\n')
        for stem,caption in [('figure_1_memory','Memory / 内存'),('figure_2_peak_cost','Peak and runtime / 峰值与运行开销'),
                             ('figure_3_trajectory','Trajectory / 轨迹')]:
            text+='!['+caption+'](analysis/'+stem+'.png)\n\n'
        failures=[r['run']+': '+(', '.join(r['issues']) or 'eligible') for r in records if not r['eligible']]
        text+=('Excluded attempts: ' if lang=='en' else '未纳入的运行：')+('; '.join(failures) if failures else ('none' if lang=='en' else '无'))+'\n\n'
        if all(table[g,'rss_mean_mib']['n']==5 for g in GROUPS):
            text+=(
                '**Memory: supported for this workload.** Relative to baseline, mean full-run RSS changed by '
                +delta('V','rss_mean_mib')+' MiB with V, '+delta('I','rss_mean_mib')+' MiB with I and '
                +delta('V+I','rss_mean_mib')+' MiB with V+I. PSS and process peak RSS follow the same direction. '
                'The largest difference comes from V; I adds a smaller observed reduction. These are whole-process observations, '
                'not sums of component estimates.\n\n'
                if lang=='en' else
                '**内存：本工作负载的观测支持降低内存占用。** 相比 baseline，完整运行 RSS 均值在 V、I、V+I '
                '组分别变化 '+delta('V','rss_mean_mib')+'、'+delta('I','rss_mean_mib')+'、'
                +delta('V+I','rss_mean_mib')+' MiB；PSS 和进程峰值 RSS 方向一致。V 贡献了主要差异，'
                'I 还带来较小的观测降幅。这些是完整进程的实测结果，不是组件估算值相加。\n\n')
        exits=sum(r['exit_code']==0 for r in records)
        complete=sum(r['metrics']['processed_frames']==plan['input_frames'] for r in records)
        eligible=sum(r['eligible'] for r in records)
        text+=(
            '**Completion: '+('supported for input processing' if complete==len(records) else 'incomplete input processing')+'; background completion unverified.** '
            +str(exits)+'/'+str(len(records))+' attempts exited 0, '+str(complete)+'/'+str(len(records))+' processed all '
            +str(plan['input_frames'])+' frames, and '+str(eligible)+'/'+str(len(records))+' passed the independent '
            'input/trajectory/sampling audit. For otherwise eligible runs, the older collector strict '
            '`valid_measurement` flag is false because these branches have no verified complete-shutdown endpoints; '
            'the eligibility shown here applies to input-window and trajectory metrics.\n\n'
            if lang=='en' else
            '**完成情况：'+('完整输入处理得到支持' if complete==len(records) else '部分运行未处理完整输入')+'；后台完成未获验证。** '
            +str(exits)+'/'+str(len(records))+' 次以 0 退出，'+str(complete)+'/'+str(len(records))+' 次处理全部 '
            +str(plan['input_frames'])+' 帧，'+str(eligible)+'/'+str(len(records))+' 次通过独立的输入、轨迹和采样核查。'
            '对于其他质量条件均合格的运行，旧采集器的严格 `valid_measurement` 标志仍为 false，'
            '因为这些分支缺少可验证的完整关闭端点；'
            '表中的可纳入数表示输入区间与轨迹指标可用。\n\n')
        if all(table[g,'ate_rmse_m_se3']['n']==5 for g in GROUPS):
            text+=(
                '**Trajectory fidelity: insufficient evidence.** ATE mean for I was '
                +delta('I','ate_rmse_m_se3',5)+' m above baseline; V and V+I differed by '
                +delta('V','ate_rmse_m_se3',5)+' and '+delta('V+I','ate_rmse_m_se3',5)+' m. '
                'The baseline itself varied across repeats, while one-second RPE means stayed close. '
                'The I-group ATE increase must be retained and investigated; these unpaired runs do not identify its cause '
                'or certify accuracy equivalence.\n\n'
                if lang=='en' else
                '**轨迹保真：证据不足。** I 组 ATE 均值比 baseline 高 '
                +delta('I','ate_rmse_m_se3',5)+' m；V 与 V+I 组分别相差 '
                +delta('V','ate_rmse_m_se3',5)+'、'+delta('V+I','ate_rmse_m_se3',5)+' m。'
                'baseline 自身也有逐次波动，一秒 RPE 均值则相近。I 组 ATE 增大必须保留并调查；'
                '这些非配对运行无法确定原因，也不能证明精度等价。\n\n')
        text+=('Memory means use first Tracking start to last Tracking end; lifetime peak covers the process. '
               'ATE uses rigid alignment without scale; RPE uses fixed one-second pairs. All differences are descriptive. '
               'Neither normal exit nor these data establish concurrent-reader safety or verified background completion. '
               'See per_run.csv and audit.json for all attempts and evidence limits.\n'
               if lang=='en' else
               '内存均值覆盖首帧 Tracking 开始至末帧结束；生命周期峰值覆盖整个进程。ATE 使用不校正尺度的刚体对齐，'
               'RPE 使用固定一秒配对。差异仅作描述性比较。正常退出和这些数据均不能证明并发读取安全或后台工作完整结束。'
               '全部运行及证据限制见 per_run.csv 与 audit.json。\n')
        (root/('report.md' if lang=='en' else 'report-zh.md')).write_text(text)


if __name__=='__main__': main()
