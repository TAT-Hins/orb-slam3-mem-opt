"""Explicit output selection for migrated study tools; no historical default."""
import os, sys
from pathlib import Path
REPO=Path(__file__).resolve().parents[2]
LAB=REPO.parents[1]
if '--study-root' in sys.argv:
    i=sys.argv.index('--study-root')
    if i+1==len(sys.argv): raise SystemExit('--study-root needs a directory')
    os.environ['ORB_STUDY_ROOT']=sys.argv[i+1]
    del sys.argv[i:i+2]
ROOT=Path(os.environ.get('ORB_STUDY_ROOT','/tmp/orb-profiler-output-not-configured')).resolve()
def require_root():
    if not os.environ.get('ORB_STUDY_ROOT'):
        raise SystemExit('Set --study-root DIR or ORB_STUDY_ROOT explicitly; no historical output is selected.')
    if ROOT==REPO or REPO in ROOT.parents:
        raise SystemExit('Keep experiment outputs outside the source repository.')
