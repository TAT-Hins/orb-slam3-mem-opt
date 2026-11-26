#!/usr/bin/env python3
"""Three reproducible figures; all attempts remain visible in the source tables."""
import csv
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode=True
from paths import ROOT, require_root
from study_context import context
os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'analysis/matplotlib-cache'))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D

COLORS=['#4c566a','#0072b2','#009e73','#d55e00']
LABELS=['Baseline*','A: G+D+B','B: G+D','C: G+B']
GROUPS=['baseline','A_grid_desc_bow','B_grid_desc','C_grid_bow']
STYLES=['-','--','-.',':',(0,(5,1,1,1))]

def main():
    require_root()
    audits=json.loads((ROOT/'analysis/run_audits.json').read_text())
    ctx=context(ROOT,audits)
    provenance=ctx['build']+' | '+str(ctx['sequence'])+' | '+ctx['counts']+'\n'+ctx['versions']
    aggregates=json.loads((ROOT/'analysis/aggregate.json').read_text())
    table={(r['group'],r['metric']):r for r in aggregates}
    plt.rcParams.update({'font.size':10,'axes.titlesize':11,'axes.labelsize':10,
                         'figure.titlesize':15,'legend.fontsize':8,'axes.spines.top':False,
                         'axes.spines.right':False})
    def grouped(ax,metrics,title,ylabel,zero=False):
        width=.74/len(metrics)
        for j,(metric,name) in enumerate(metrics):
            for i,group in enumerate(GROUPS):
                r=table[(group,metric)]; x=i-.37+width*(j+.5)
                subset=[a for a in audits if a['group']==group]
                if r['n']:
                    ax.bar(x,r['mean'],width*.85,color=COLORS[i],alpha=.55+.35*j/max(1,len(metrics)-1),
                           edgecolor=COLORS[i],hatch=['','//','..'][j%3],zorder=2)
                    if r['sd'] is not None:
                        ax.errorbar(x,r['mean'],yerr=r['sd'],color='#202020',capsize=3,fmt='none',lw=1,zorder=4)
                    if r['n']!=len(subset):
                        ax.annotate('n='+str(r['n']),(x,r['mean']),xytext=(0,7),textcoords='offset points',ha='center',fontsize=8)
                else:
                    ax.text(x,.04,'N/A\nn=0',transform=ax.get_xaxis_transform(),ha='center',fontsize=8)
                for a in subset:
                    value=a['metrics'].get(metric)
                    if value is None: continue
                    shift=(a['repeat']-3)*width*.12
                    if not a['metric_reasons'].get(metric,['unavailable']):
                        ax.scatter(x+shift,value,s=17,facecolors='white',edgecolors=COLORS[i],lw=.8,zorder=5)
                    elif not any('not_instrumented' in r or 'unavailable' in r for r in a['metric_reasons'][metric]):
                        ax.scatter(x+shift,value,s=38,marker='x',color='#999999',lw=1.3,zorder=5)
        ax.set_xticks(range(4));ax.set_xticklabels(LABELS)
        ax.set_title(title);ax.set_ylabel(ylabel);ax.grid(axis='y',alpha=.2,zorder=0)
        if zero: ax.set_ylim(bottom=0)
        if len(metrics)>1:
            from matplotlib.patches import Patch
            handles=[Patch(facecolor='white',edgecolor='#555555',hatch=['','//','..'][i%3],label=name) for i,(_,name) in enumerate(metrics)]
            ax.legend(handles=handles,loc='best')
    def save(fig,name,footnote):
        fig.text(.02,.015,footnote,ha='left',va='bottom',fontsize=9)
        fig.tight_layout(rect=[0,.075,1,.90],h_pad=2.4,w_pad=2)
        fig.savefig(str(ROOT/'analysis'/name)+'.png',dpi=180)
        fig.savefig(str(ROOT/'analysis'/name)+'.pdf')
        plt.close(fig)
    fig,axes=plt.subplots(2,2,figsize=(15,10))
    for index,field in enumerate(('rss_kib','pss_kib')):
        ax=axes[0,index]
        counts=[]
        for group,color in zip(GROUPS,COLORS):
            ns=[]
            for a in [r for r in audits if r['group']==group]:
                first,last=a['frame_window'];x=[];y=[]
                if first is None: continue
                with (ROOT/'runs'/a['run']/'profile_memory.csv').open(newline='') as f:
                    for r in csv.DictReader(f):
                        key='sample_s' if field=='rss_kib' else 'pss_sample_s'
                        if r[key] and r[field] and first<=float(r[key])<=last:
                            x.append(float(r[key])-first);y.append(float(r[field])/1024)
                ns.append(len(x))
                excluded=bool(a['metric_reasons'].get(field[:3]+'_mean_mib',['missing']))
                ax.plot(x,y,color='#aaaaaa' if excluded else color,alpha=.70,lw=.9,
                        linestyle=':' if excluded else STYLES[(a['repeat']-1)%len(STYLES)])
            counts.append(str(min(ns))+'-'+str(max(ns)) if ns else '0')
        handles=[Line2D([0],[0],color=c,label=l+' (samples/run '+n+')') for c,l,n in zip(COLORS,LABELS,counts)]
        handles.append(Line2D([0],[0],color='#aaaaaa',linestyle=':',label='Excluded attempt (retained)'))
        group_legend=ax.legend(handles=handles,loc='lower right',fontsize=8)
        ax.add_artist(group_legend)
        ax.legend(handles=[Line2D([0],[0],color='#333333',linestyle=style,label='r'+str(i+1))
                           for i,style in enumerate(STYLES)],loc='upper left',ncol=5,fontsize=8)
        ax.set_title(('RSS' if index==0 else 'PSS')+': '+str(ctx['total'])+' attempts; recorded frame windows')
        ax.set_xlabel('Seconds since first Tracking start');ax.set_ylabel('MiB');ax.grid(alpha=.2)
    grouped(axes[1,0],[('rss_mean_mib','Time-weighted RSS'),('pss_mean_mib','Time-weighted PSS'),
                       ('lifetime_peak_rss_mib','Lifetime peak RSS')],
            'Per-run means and lifetime peaks, then group mean +/- sample SD','MiB',True)
    legend=axes[1,0].get_legend()
    axes[1,0].legend(handles=legend.legendHandles, labels=[t.get_text() for t in legend.get_texts()], loc='lower left')
    grouped(axes[1,1],[('tracking_p95_ms','P95'),('tracking_p99_ms','P99')],
            'Mean of per-run Tracking percentiles +/- sample SD','ms',True)
    fig.suptitle('GDB study: memory and overhead\n'+provenance)
    save(fig,'figure_1_memory_overhead',
         'G = grids; D = descriptors; B = BoW/direct index. Dots = repeats; gray crosses = excluded; bars = means; whiskers = sample SD.\n'
         '* Baseline background completion is unverified; its frame-window measures and observed process peak are descriptive.\n'
         'Curves end at each last Tracking end; no padding or trimming. Dots follow repeat order; attempted n is in the title; reduced effective n is labeled.')
    fig,axes=plt.subplots(2,2,figsize=(15,9.5))
    grouped(axes[0,0],[('archive_end_count','Archived'),('released_count','Released')],
            'Successful archive and release counts','KeyFrames',True)
    grouped(axes[0,1],[('release_proxy_mib','Released capacity proxy')],
            'Capacity released by selected fields; this is not RSS/PSS reduction','MiB',True)
    grouped(axes[1,0],[('archive_logical_mib','Logical bytes'),('archive_allocated_mib','Allocated blocks')],
            'Archive files retained at process exit','MiB',True)
    grouped(axes[1,1],[('archive_mean_ms','Mean'),('archive_p95_ms','P95')],
            'Archive operation latency (baseline performs no archive)','ms',True)
    fig.suptitle('GDB study: release behavior and storage\n'+provenance)
    save(fig,'figure_2_release_storage',
         'All modified groups archive before release and retain seven geometry arrays. G = grids; D = descriptors; B = BoW/direct index.\n'
         'Dots follow repeat order; gray crosses = excluded; bars = means; whiskers = sample SD. Missing operations are N/A.\n'
         'Proxy excludes map-tree nodes and allocator overhead; it is not RAM. * Baseline = upstream + probes; background completion unverified.')
    fig,axes=plt.subplots(3,2,figsize=(15,12))
    grouped(axes[0,0],[('ate_rmse_m_se3','ATE')],'ATE RMSE: rigid SE(3) alignment, no scale correction','m',True)
    grouped(axes[0,1],[('rpe_translation_rmse_m','RPE')],'Fixed 1 s translational RPE RMSE','m',True)
    grouped(axes[1,0],[('pose_coverage','Exported/input'),('gt_pose_coverage','Associated/GT-eligible')],
            'Coverage uses two explicit denominators','fraction',True)
    axes[1,0].set_ylim(0,1.1)
    grouped(axes[1,1],[('processed_frames','Processed frames')],'Input frame count, all attempts','frames',True)
    grouped(axes[2,0],[('tracking_mean_ms','Tracking mean')],'Tracking operation mean +/- sample SD','ms',True)
    ax=axes[2,1];ax.axis('off')
    cell=[]
    for group,label in zip(GROUPS,LABELS):
        subset=[a for a in audits if a['group']==group]
        gba='N/A' if group=='baseline' else ','.join(str(int(a['metrics']['gba_begin_count'])) for a in sorted(subset,key=lambda a:a['repeat']))
        cell.append([label,str(len(subset)),str(sum(a['return_code']==0 for a in subset)),
                     str(sum(not a['core_reasons'] for a in subset)),
                     str(sum(not a['background_reasons'] and a['return_code']==0 for a in subset)),gba])
    tab=ax.table(cellText=cell,colLabels=['Group','Runs','Exit 0','Input valid','BG verified','GBA by repeat'],
                 loc='center',cellLoc='center',colWidths=[.22,.09,.10,.16,.18,.25])
    tab.auto_set_font_size(False);tab.set_fontsize(9);tab.scale(1,2.0)
    ax.set_title('Execution and data quality are separate from trajectory fidelity')
    fig.suptitle('GDB study: trajectory and completion\n'+provenance)
    save(fig,'figure_3_trajectory_completion',
         'Nearest ground truth within 10 ms. ATE is rigidly aligned; RPE pairs are 1 s apart within 10 ms, using body poses.\n'
         'Coverage denominators: all input frames, and inputs with GT within 10 ms; per-run counts are in summaries.\n'
         '* Baseline background completion is unverified. Dots follow repeat order; gray crosses = excluded. Large errors are retained; comparisons are descriptive.')
    print('Saved three PNG/PDF pairs')

if __name__=='__main__':main()
