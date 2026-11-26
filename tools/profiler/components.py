#!/usr/bin/env python3
"""Controlled component studies through the shared profiler; never starts SLAM."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import time
from trajectory_and_memory_reference import sample_memory

REPO = Path(__file__).resolve().parents[2]

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for data in iter(lambda:f.read(1048576),b''):h.update(data)
    return h.hexdigest()

def write_json(path, value):
    Path(path).write_text(json.dumps(value,indent=2,sort_keys=True)+'\n')

def write_csv(path, rows):
    fields=sorted(set(k for r in rows for k in r))
    with Path(path).open('w') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)

def build(a):
    a.out.mkdir(parents=True,exist_ok=False)
    compact=(REPO/'include/CompactORBVocabulary.h').exists()
    info={'compact':compact,'profiler':a.profile,'build_type':'Release','commands':[],
          'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=str(REPO)).decode().strip(),
          'dirty_status':subprocess.check_output(['git','status','--porcelain'],cwd=str(REPO)).decode(),
          'compiler':subprocess.check_output([a.cxx,'--version']).decode(),'inputs':{},'binaries':{}}
    for component,feature in [('vocabulary','CompactORBVocabulary'),('index','CompactInvertedFile')]:
        sources=[Path(__file__).parent/'probes'/(component+'_probe.cc')]
        if compact:sources.append(REPO/'src'/(feature+'.cc'))
        cmd=[a.cxx,'-std=c++11','-O3','-DNDEBUG','-DORB_PROFILE_HAVE_COMPACT='+str(int(compact)),
             '-DORB_KF_PROFILER='+str(int(a.profile)),'-I'+str(REPO),'-I'+str(REPO/'include'),
             '-I'+a.opencv_prefix+'/include/opencv4']+[str(s) for s in sources]
        cmd+=['-L'+str(REPO/'Thirdparty/DBoW2/lib'),'-lDBoW2','-L'+a.opencv_prefix+'/lib','-lopencv_core',
              '-Wl,-rpath,'+str(REPO/'Thirdparty/DBoW2/lib'),'-Wl,-rpath,'+a.opencv_prefix+'/lib',
              '-o',str(a.out/(component+'_probe'))]
        info['commands'].append(cmd)
        for s in sources:info['inputs'][str(s)]=sha(s)
        with (a.out/(component+'-build.log')).open('w') as f:subprocess.check_call(cmd,stdout=f,stderr=subprocess.STDOUT)
        exe=a.out/(component+'_probe');info['binaries'][component]=sha(exe)
        info[component+'_ldd']=subprocess.check_output(['ldd',str(exe)]).decode()
    for s in [Path(__file__),Path(__file__).parent/'probes/component_profile.h',Path(__file__).parent/'trajectory_and_memory_reference.py']:
        info['inputs'][str(s)]=sha(s)
    if compact:
        for name in ['CompactORBVocabulary','CompactInvertedFile']:info['inputs'][str(REPO/'include'/(name+'.h'))]=sha(REPO/'include'/(name+'.h'))
    # Pin actual dynamic-library bytes, not merely their paths.
    deps={}
    for key in ['vocabulary_ldd','index_ldd']:
        for line in info[key].splitlines():
            tokens=line.split();paths=[x for x in tokens if x.startswith('/')]
            if paths and Path(paths[0]).is_file():deps[paths[0]]=sha(paths[0])
    info['dependencies']=deps;write_json(a.out/'manifest.json',info)

def snapshot(pid):
    row=sample_memory(pid,True)
    begin=time.monotonic();raw=Path('/proc/{}/smaps_rollup'.format(pid)).read_text();end=time.monotonic()
    fields={line.split(':')[0]:int(line.split()[1]) for line in raw.splitlines() if ':' in line and line.split()[1].isdigit()}
    row.update(smaps_sample_s=(begin+end)/2,smaps_read_ms=1000*(end-begin),
               smaps_rss_kib=fields.get('Rss',''),smaps_pss_kib=fields.get('Pss',''))
    return row,raw

def collect(command, directory, manifest, case, mode, repeat, interval=.02, pss_interval=.10, timeout=120):
    """Line protocol is nonblocking; every attempted process gets a durable raw record."""
    directory.mkdir(parents=True,exist_ok=False)
    events=[];samples=[];stdout=[];error=None;buffer=b'';current='startup'
    start=time.monotonic();next_sample=start;next_pss=start
    with (directory/'stderr.log').open('w') as err:
        proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,bufsize=0)
        selector=selectors.DefaultSelector();selector.register(proc.stdout,selectors.EVENT_READ)
        try:
            while True:
                if time.monotonic()-start>timeout:raise TimeoutError('Component timeout')
                ready=selector.select(max(0,min(interval,next_sample-time.monotonic())))
                if ready:
                    chunk=os.read(proc.stdout.fileno(),65536)
                    if not chunk:break
                    buffer+=chunk
                    while b'\n' in buffer:
                        line,buffer=buffer.split(b'\n',1);stdout.append(line.decode())
                        event=json.loads(line.decode());event['received_s']=time.monotonic();events.append(event)
                        if event['type']=='begin':current=event['phase']
                        if event['type']=='metric':current='between'
                        if event['type']=='checkpoint':
                            current='hold:'+event['phase']
                            for i in range(3):
                                row,raw=snapshot(proc.pid);row['checkpoint']=event['phase'];row['phase']=current;samples.append(row)
                                if i==2:(directory/('smaps-'+event['phase']+'.txt')).write_text(raw)
                                if i<2:time.sleep(.05)
                            proc.stdin.write(b'\n');proc.stdin.flush();current='between'
                            next_sample=time.monotonic()+interval;next_pss=time.monotonic()+pss_interval
                now=time.monotonic()
                if now>=next_sample:
                    try:
                        row=sample_memory(proc.pid,now>=next_pss);row['phase']=current;row['checkpoint']='';samples.append(row)
                    except (OSError,KeyError,ValueError):pass
                    next_sample=time.monotonic()+interval
                    if now>=next_pss:next_pss=time.monotonic()+pss_interval
            if buffer:raise ValueError('Truncated protocol line')
        except Exception as e:
            error=type(e).__name__+': '+str(e)
            proc.kill()
        finally:
            selector.close();proc.stdout.close();proc.stdin.close()
            _,status,usage=os.wait4(proc.pid,0)
            proc.returncode=os.WEXITSTATUS(status) if os.WIFEXITED(status) else -os.WTERMSIG(status)
    record={'command':command,'case':case,'mode':mode,'repeat':repeat,'manifest':manifest,
            'start_s':start,'end_s':time.monotonic(),'returncode':proc.returncode,'error':error,
            'wait4':{k:getattr(usage,k) for k in ['ru_maxrss','ru_utime','ru_stime','ru_minflt','ru_majflt','ru_inblock','ru_oublock']},
            'events':events,'sample_count':len(samples),'scope':'component lifecycle; not a full-SLAM measurement'}
    (directory/'stdout.jsonl').write_text('\n'.join(stdout)+'\n');write_csv(directory/'memory.csv',samples)
    write_json(directory/'record.json',record)
    if error or proc.returncode or sum(e['type']=='result' for e in events)!=1:
        raise RuntimeError('Failed attempt retained: '+str(directory))
    return record

def parser():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action')
    b=sub.add_parser('build',help='Compile probes in a new binary directory')
    b.add_argument('--out',type=Path,required=True);b.add_argument('--cxx',default='/usr/bin/g++-7')
    b.add_argument('--opencv-prefix',default='/opt/opencv-4.4.0');b.add_argument('--profile',action='store_true',help='Enable ORB_KF_PROFILER; default OFF')
    for name in ['measure','study']:
        m=sub.add_parser(name,help='One case/mode' if name=='measure' else 'Balanced 30-process repeated study')
        m.add_argument('--probes',type=Path,required=True);m.add_argument('--out',type=Path,required=True)
        m.add_argument('--vocabulary',type=Path,required=name=='study')
        m.add_argument('--repeats',type=int,default=5,help='Fresh processes per case and layout; no magnitude exclusions')
        m.add_argument('--interval',type=float,default=.02,help='RSS sampling interval in seconds')
        m.add_argument('--pss-interval',type=float,default=.10,help='PSS sampling interval in seconds')
        m.add_argument('--timeout',type=float,default=120,help='Seconds per child, including sampler holds')
        if name=='measure':
            m.add_argument('--component',choices=['vocabulary','index'],required=True);m.add_argument('--mode',choices=['reference','compact'],required=True)
            m.add_argument('--words',type=int,default=971814);m.add_argument('--postings',type=int,default=500000)
    q=sub.add_parser('plot',help='Analyze a new study; write one figure per metric')
    q.add_argument('--study',type=Path,required=True);q.add_argument('--out',type=Path,required=True)
    return p

def main():
    p=parser();a=p.parse_args()
    if a.action=='build':build(a);return
    if a.action=='plot':
        from component_analysis import analyze
        analyze(a.study,a.out);return
    if a.action not in ['study','measure']:p.error('Choose build, study, measure, or plot')
    if a.repeats<1 or min(a.interval,a.pss_interval,a.timeout)<=0:p.error('Positive repeat/timing values required')
    manifest=json.loads((a.probes/'manifest.json').read_text())
    for comp,digest in manifest['binaries'].items():
        if sha(a.probes/(comp+'_probe'))!=digest:p.error('Probe binary changed')
    for path,digest in manifest['dependencies'].items():
        if sha(path)!=digest:p.error('Dependency changed: '+path)
    if a.action=='study' and (not manifest['profiler'] or not manifest['compact']):p.error('Study requires profiled reference+compact probes')
    if a.action=='measure' and (not 0<a.words<4294967295 or not 0<=a.postings<4294967295):p.error('Invalid counts')
    if a.action=='measure' and a.component=='vocabulary' and not a.vocabulary:p.error('--vocabulary required')
    cases=[('vocabulary','vocabulary',None,None),('index-large','index',971814,500000),('index-small','index',256,64)] if a.action=='study' else [(a.component,a.component,a.words,a.postings)]
    a.out.mkdir(parents=True,exist_ok=False)
    schedule=[]
    for case,component,w,n in cases:
        for repeat in range(1,a.repeats+1):
            modes=(['reference','compact'] if repeat%2 else ['compact','reference']) if a.action=='study' else [a.mode]
            for mode in modes:
                if mode=='compact' and not manifest['compact']:p.error('Compact layout unavailable')
                args=[str(a.vocabulary.resolve())] if component=='vocabulary' else [str(w),str(n)]
                schedule.append(dict(case=case,mode=mode,repeat=repeat,command=[str(a.probes/(component+'_probe')) ,mode]+args))
    write_json(a.out/'plan.json',{'schedule':schedule,'manifest':manifest,'vocabulary':str(a.vocabulary) if a.vocabulary else None,
               'vocabulary_sha256':sha(a.vocabulary) if a.vocabulary else None,'controls':vars_for_json(a),
               'cache_policy':'Warm file by reading identical input once before schedule; no drop_caches or affinity tuning',
               'exclusion_policy':'Retain all attempts; stop on failure; no magnitude-based exclusion'})
    if a.vocabulary:
        with a.vocabulary.open('rb') as f:
            for chunk in iter(lambda:f.read(1048576),b''):pass
    for item in schedule:
        name='{case}-{mode}-{repeat:02d}'.format(**item);print(name,flush=True)
        collect(item['command'],a.out/name,manifest,item['case'],item['mode'],item['repeat'],a.interval,a.pss_interval,a.timeout)
    write_json(a.out/'completed.json',{'attempts':len(schedule),'complete':True})

def vars_for_json(a):return {k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()}
if __name__=='__main__':main()
