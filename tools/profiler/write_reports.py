#!/usr/bin/env python3
"""Render parallel short reports from the final, audited aggregates."""
import json
from pathlib import Path

from paths import ROOT, require_root
from study_context import context
GROUPS=['baseline','A_grid_desc_bow','B_grid_desc','C_grid_bow']
LABELS=['Baseline','A: G+D+B','B: G+D','C: G+B']

def main():
    require_root()
    audits=json.loads((ROOT/'analysis/run_audits.json').read_text())
    ctx=context(ROOT,audits)
    agg=json.loads((ROOT/'analysis/aggregate.json').read_text())
    tab={(r['group'],r['metric']):r for r in agg}
    def fmt(g,k,precision=2):
        r=tab[(g,k)]
        if not r['n']: return 'N/A (n=0)'
        value=('{:.'+str(precision)+'f}').format(r['mean'])
        sd=('{:.'+str(precision)+'f}').format(r['sd']) if r['sd'] is not None else 'N/A'
        return value+' ± '+sd+' (n='+str(r['n'])+')'
    def table(headers,rows):
        return '| '+' | '.join(headers)+' |\n| '+' | '.join('---' for _ in headers)+' |\n'+''.join('| '+' | '.join(map(str,r))+' |\n' for r in rows)
    mem=[];acc=[];storage=[]
    for g,label in zip(GROUPS,LABELS):
        mem.append([label]+[fmt(g,k,1) for k in ('rss_mean_mib','pss_mean_mib','lifetime_peak_rss_mib','tracking_p95_ms','tracking_p99_ms')])
        acc.append([label,fmt(g,'ate_rmse_m_se3',5),fmt(g,'rpe_translation_rmse_m',5),fmt(g,'pose_coverage',5),fmt(g,'gt_pose_coverage',5)])
        storage.append([label]+[fmt(g,k,2) for k in ('archive_end_count','released_count','release_proxy_mib','archive_allocated_mib')])
    excluded=[a for a in audits if a['core_reasons']]
    failure_rows=[[a['run'],', '.join(a['core_reasons']),a['metrics']['processed_frames']] for a in excluded]
    if not failure_rows: failure_rows=[['None / 无','—','—']]
    module_rows_en=[
        ['KeyFrame.cc: selected payloads','Archive retired payloads, then release G/D/B selected by compile switches; keep seven geometry arrays.','Reduce retained container storage while preserving geometric inputs.'],
        ['LocalMapping.cc / LoopClosing.cc / System.cc','Existing queue protection and complete background shutdown enabled in A/B/C.','Delay retirement during queued work; drain and join workers.'],
        ['OptimizableTypes.cpp','Existing explicit Eigen Jacobian temporary lifetime fix enabled in A/B/C.','Avoid the recorded temporary-lifetime invalid access.'],
        ['CMake / profiler','Recorded build flags/dependencies; common timing, event/capacity observations and external RSS/PSS sampling.','Control build and measurement; these are separate from payload changes.']]
    module_rows_zh=[
        ['KeyFrame.cc：选定数据字段','先归档已淘汰关键帧，再按编译开关释放 G/D/B；保留七个几何数组。','减少保留的容器存储，并保留几何计算输入。'],
        ['LocalMapping.cc / LoopClosing.cc / System.cc','A/B/C 启用已有队列保护和完整后台关闭。','在排队使用期间延迟释放，并排空、等待工作线程。'],
        ['OptimizableTypes.cpp','A/B/C 启用已有 Eigen Jacobian 临时对象生命周期修复。','避免已记录的临时对象失效访问。'],
        ['CMake / profiler','记录构建参数与依赖；使用公共计时、事件/容量观测及外部 RSS/PSS 采样。','控制构建与测量，区别于数据字段修改。']]
    n_valid=sum(not a['core_reasons'] for a in audits)
    n_bg=sum(not a['background_reasons'] and a['return_code']==0 for a in audits)
    n_exit=sum(a['return_code']==0 for a in audits)
    # Values are descriptive. The final interpretation is supplied in a reviewed,
    # bilingual file so report prose cannot silently invent causal conclusions.
    interpretation=json.loads((ROOT/'analysis/interpretation.json').read_text())
    for lang in ('en','zh'):
        en=lang=='en'
        title='# GDB experiment observations\n\n' if en else '# GDB 实验观测\n\n'
        sec1='## 1. What changed, how, and why\n\n' if en else '## 1. 修改内容、方法和目的\n\n'
        intro=(
            'The baseline and modified groups use the source commits/manifests, switches and binaries recorded for each run. '
            'G = grids, D = descriptors, B = BoW/direct index. Capacity proxies are not physical RAM reductions. '
            'Source is managed in the canonical repository; outputs and build provenance are recorded separately.\n\n' if en else
            'Baseline 与修改组采用各次运行所记录的源码提交/清单、开关和二进制。'
            'G 为网格，D 为描述子，B 为 BoW/直接索引；容量代理量不等于物理 RAM 降幅。'
            '源码统一在主仓库管理，输出与构建来源另行记录。\n\n')
        text=title+sec1+intro+table(['Location','Method','Purpose'] if en else ['位置','方法','目的'],module_rows_en if en else module_rows_zh)
        text+='\n'+('## 2. What the experiments observed\n\n' if en else '## 2. 实验观测\n\n')
        provenance=[]
        for group,label in zip(GROUPS,LABELS):
            g=ctx['groups'].get(group,{'n':0,'commits':set()})
            provenance.append([label,g['n'],ctx['build'],', '.join(sorted(g['commits'])) or 'N/A'])
        text+=(('Source: '+str(ctx['total'])+' preserved attempts in `runs/`; input: '+str(ctx['sequence'])+'. See `plan.json` and run metadata for order, flags, controls and hashes. '
                'Each cell is arithmetic mean ± sample SD (effective n); eligible runs have equal weight.\n\n') if en else
               ('来源：`runs/` 中保留的 '+str(ctx['total'])+' 次尝试；输入：'+str(ctx['sequence'])+'。顺序、编译参数、控制条件及哈希见 `plan.json` 和各次元数据。'
                '各单元格为算术均值 ± 样本标准差（有效 n），可纳入运行等权。\n\n'))
        text+=table(['Group','Attempts','Build','Source commit/manifest'] if en else ['组别','尝试数','构建','源码提交/清单'],provenance)+'\n'
        text+=table(['Group','RSS mean MiB','PSS mean MiB','Lifetime peak RSS MiB','Tracking P95 ms','Tracking P99 ms'] if en else ['组别','RSS 均值 MiB','PSS 均值 MiB','生命周期峰值 RSS MiB','Tracking P95 ms','Tracking P99 ms'],mem)
        text+='\n'+table(['Group','ATE RMSE m','1 s RPE RMSE m','Export/input coverage','Associated/eligible GT'] if en else ['组别','ATE RMSE m','1 秒 RPE RMSE m','导出/输入覆盖率','关联/可评估 GT'],acc)
        text+='\n'+table(['Group','Archives','Releases','Capacity proxy MiB','Allocated archive MiB'] if en else ['组别','归档数','释放数','容量代理量 MiB','归档分配空间 MiB'],storage)
        text+='\n'+(
            'Memory means use first Tracking start to last Tracking end; peaks use the entire process. P95/P99 are averaged per-run percentiles. Nearest GT tolerance is 10 ms; ATE uses rigid SE(3), no scale; RPE uses fixed 1 s pairs with 10 ms tolerance. Coverage denominators are all input frames and inputs with GT within 10 ms, respectively; per-run counts are retained in summaries.\n\n' if en else
            '内存均值区间为首帧 Tracking 开始至末帧结束；峰值覆盖进程生命周期。P95/P99 为逐次分位数的平均。最近 GT 关联容差为 10 ms；ATE 用无尺度校正的刚体 SE(3) 对齐；RPE 用间隔一秒、容差 10 ms 的配对。覆盖率分母分别为全部输入帧和 10 ms 内存在 GT 的输入帧；逐次计数保留在 summary 中。\n\n')
        text+=(
            'Predeclared execution/data-quality exclusions are listed below. Large metric values alone are retained. Metric-specific exclusions, including damaged or unverified baseline LM/LC records, remain in `analysis/exclusions.csv`; every attempt is in `analysis/per_run.csv`.\n\n' if en else
            '下表为按预定执行/数据质量规则作出的整次排除。指标数值大本身不导致排除。单项排除（包括损坏或未验证完整性的 baseline LM/LC 记录）见 `analysis/exclusions.csv`，全部运行见 `analysis/per_run.csv`。\n\n')
        text+=table(['Attempt','Exclusion reason','Processed frames'] if en else ['运行','排除原因','处理帧数'],failure_rows)
        for stem,caption_en,caption_zh in [
            ('figure_1_memory_overhead','Memory and overhead. Dots are repeats; gray crosses/curves are excluded observations; bars show means and sample SD. Full curves keep their own endpoints.','内存与开销。点表示重复运行；灰色叉号/曲线为排除观测；柱和误差线为均值与样本标准差；完整曲线保留各自终点。'),
            ('figure_2_release_storage','Release and archive storage. Capacity proxies omit map-tree nodes and allocator overhead; they do not measure RSS/PSS reduction.','释放与归档存储。容量代理量未计入树节点和分配器开销，不表示实测 RSS/PSS 降幅。'),
            ('figure_3_trajectory_completion','Trajectory and completion. Process exit, background completion and fidelity are separate judgments.','轨迹与完成情况。进程退出、后台完成和功能保真分别判断。')]:
            text+='\n!['+(caption_en if en else caption_zh)+'](analysis/'+stem+'.png)\n\n'+(caption_en if en else caption_zh)+'\n'
        text+='\n'+('## 3. Did the observations support the intended changes?\n\n' if en else '## 3. 观测是否支持修改预期\n\n')
        text+=(
            '**Execution:** '+str(n_exit)+'/'+str(ctx['total'])+' attempts exited normally; '+str(n_valid)+'/'+str(ctx['total'])+' have eligible input-window data; '+str(n_bg)+'/'+str(ctx['total'])+' have verified background completion. Background completeness follows recorded switches and endpoints; process exit alone does not establish it. These are distinct from fidelity or concurrent-reader safety.\n\n' if en else
            '**运行：**'+str(n_exit)+'/'+str(ctx['total'])+' 次正常退出，'+str(n_valid)+'/'+str(ctx['total'])+' 次输入区间数据可纳入，'+str(n_bg)+'/'+str(ctx['total'])+' 次后台完成得到验证。后台完整性依据所记录的开关和端点判断，单独的进程退出不足以证明它；这些状态均不等于精度保真或并发读取安全。\n\n')
        text+=interpretation[lang]['judgment']+'\n\n'+interpretation[lang]['student']+'\n\n'
        text+=(
            'These observations are descriptive, not formal performance or causal validation. Recorded ordering, OS scheduling/cache and bundled functional changes limit attribution. Reports preserve all attempts and make no numerical RAM acceptance requirement.\n' if en else
            '这些观测只提供描述性证据，不构成正式性能或因果验证。所记录的顺序、系统调度/缓存，以及捆绑的功能改动限制归因。全部运行均保留，不设 RAM 数值达标要求。\n')
        (ROOT/('report.md' if en else 'report-zh.md')).write_text(text)
    print('Wrote parallel English and Chinese reports from identical numeric rows')

if __name__=='__main__':main()
