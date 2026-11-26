#!/usr/bin/env python3
"""Build the current canonical checkout without copying source or replaying SLAM."""
import argparse, hashlib, json, subprocess
from pathlib import Path

def main():
    repo=Path(__file__).resolve().parents[2]
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build-dir',type=Path,required=True,help='New or matching binary directory, outside the source checkout')
    p.add_argument('--profile',action='store_true',help='Enable ORB_KF_PROFILER; default OFF')
    p.add_argument('--define',action='append',default=[],metavar='OPTION=ON|OFF',help='Repeatable declared CMake option; default is each branch option default')
    p.add_argument('--jobs',type=int,default=2,help='Parallel compiler jobs, default 2; builds/configures must remain sequential across configurations')
    p.add_argument('--configure-only',action='store_true',help='Generate build files without compiling')
    p.add_argument('--cc',default='/usr/bin/gcc-7',help='C compiler executable')
    p.add_argument('--cxx',default='/usr/bin/g++-7',help='C++ compiler executable')
    p.add_argument('--opencv-dir',default='/opt/opencv-4.4.0/lib/cmake/opencv4',help='OpenCV CMake package directory')
    p.add_argument('--pangolin-dir',default='/opt/pangolin-0.6/lib/cmake/Pangolin',help='Pangolin CMake package directory')
    a=p.parse_args();b=a.build_dir.resolve()
    if a.jobs<1:p.error('--jobs must be positive')
    if b==repo or repo in b.parents:p.error('Use a binary directory outside source')
    options={}
    import re
    allowed=set(re.findall(r'option\((\w+)',(repo/'CMakeLists.txt').read_text(),re.I))
    for item in a.define:
        k,sep,v=item.partition('=')
        if not sep or k not in allowed or v not in ('ON','OFF'):p.error('Unknown or invalid option: '+item)
        options[k]=v
    options.setdefault('ORB_KF_PROFILER','ON' if a.profile else 'OFF')
    git=lambda *args:subprocess.check_output(['git']+list(args),cwd=str(repo)).decode().strip()
    current=git('rev-parse','HEAD')
    if (b/'build-manifest.json').exists():
        previous=json.loads((b/'build-manifest.json').read_text())
        if previous.get('validated_source_commit',previous['commit'])!=current or previous['options']!=options or git('status','--porcelain','--untracked-files=no'):
            p.error('This binary directory belongs to another commit/configuration; choose a new directory')
    elif (b/'CMakeCache.txt').exists():
        p.error('Unmanaged existing CMake cache; choose a new binary directory')
    b.mkdir(parents=True,exist_ok=True)
    record=dict(source=str(repo),commit=git('rev-parse','HEAD'),branch=git('rev-parse','--abbrev-ref','HEAD'),
                tracked_dirty=bool(git('status','--porcelain','--untracked-files=no')),options=options,slam_replay=False)
    command=['cmake',str(repo),'-DCMAKE_BUILD_TYPE=Release','-DCMAKE_C_COMPILER='+a.cc,
             '-DCMAKE_CXX_COMPILER='+a.cxx,'-DOpenCV_DIR='+a.opencv_dir,'-DPangolin_DIR='+a.pangolin_dir,
             '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON']+['-D'+k+'='+v for k,v in sorted(options.items())]
    if (b/'build-manifest.json').exists() and previous['configure_command']!=command:
        p.error('Compiler/dependency arguments differ; choose a new binary directory')
    record['configure_command']=command
    with (b/'configure.log').open('w') as f:record['configure_returncode']=subprocess.call(command,cwd=str(b),stdout=f,stderr=subprocess.STDOUT)
    if record['configure_returncode']==0 and not a.configure_only:
        command=['cmake','--build',str(b),'--target','stereo_inertial_euroc','--','-j'+str(a.jobs)]
        record['build_command']=command
        with (b/'build.log').open('w') as f:record['build_returncode']=subprocess.call(command,stdout=f,stderr=subprocess.STDOUT)
    for filename in ['lib/libORB_SLAM3.so','Examples/Stereo-Inertial/stereo_inertial_euroc','dependencies/libg2o.so','generated/KfExperimentConfig.h']:
        if (b/filename).is_file():record.setdefault('sha256',{})[filename]=hashlib.sha256((b/filename).read_bytes()).hexdigest()
    (b/'build-manifest.json').write_text(json.dumps(record,indent=2)+'\n')
    print(json.dumps(record))
    if record['configure_returncode'] or record.get('build_returncode',0):raise SystemExit(1)

if __name__=='__main__':main()
