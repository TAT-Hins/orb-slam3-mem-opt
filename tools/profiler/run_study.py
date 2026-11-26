#!/usr/bin/env python3
"""Collect one fresh-process run from an immutable build configuration.

This runner uses the same input sequence, settings, sampling definitions, and
trajectory evaluator for both upstream-plus-probes and switched variants.
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True
from trajectory_and_memory_reference import (MEM_FIELDS, sample_memory, strict_rows,
    trajectory_metrics, weighted, percentiles)

from paths import ROOT as STUDY, LAB as ROOT, REPO, require_root
SEQUENCE = ROOT / 'datasets/MH_01_easy'
SETTINGS = ROOT / 'src/ORB_SLAM3/Examples/Stereo-Inertial/EuRoC.yaml'
TIMES = ROOT / 'src/ORB_SLAM3/Examples/Stereo-Inertial/EuRoC_TimeStamps/MH01.txt'
GT = SEQUENCE / 'mav0/state_groundtruth_estimate0/data.csv'
SOURCE_FILES = ['CMakeLists.txt', 'include/KeyFrame.h', 'src/KeyFrame.cc',
    'src/LocalMapping.cc', 'src/LoopClosing.cc', 'src/System.cc',
    'src/Tracking.cc', 'src/Frame.cc', 'src/OptimizableTypes.cpp',
    'include/ORBVocabulary.h', 'Thirdparty/DBoW2/DBoW2/TemplatedVocabulary.h',
    'Examples/Stereo-Inertial/stereo_inertial_euroc.cc',
    'include/KeyFrameDatabase.h', 'src/KeyFrameDatabase.cc']
OPTIONAL_SOURCE_FILES = ['include/CompactORBVocabulary.h',
    'src/CompactORBVocabulary.cc', 'include/CompactInvertedFile.h',
    'src/CompactInvertedFile.cc', 'include/KfRuntime.h', 'src/KfRuntime.cc']

def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1048576), b''):
            result.update(chunk)
    return result.hexdigest()

def save(path, data):
    with Path(path).open('w') as stream:
        json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')

def summarize(run):
    meta = json.loads((run / 'metadata.json').read_text())
    reasons = []
    try:
        tracking = strict_rows(run / 'profile_tracking.csv',
            ['frame', 'sensor_time_s', 'start_monotonic_s', 'end_monotonic_s', 'latency_ms'])
    except (OSError, ValueError) as error:
        tracking = []
        reasons.append('tracking_csv_' + type(error).__name__)
    try:
        memory = strict_rows(run / 'profile_memory.csv', MEM_FIELDS)
    except (OSError, ValueError) as error:
        memory = []
        reasons.append('memory_csv_' + type(error).__name__)
    times_path = Path(meta.get('inputs',{}).get('timestamps',str(TIMES)))
    gt_path = Path(meta.get('inputs',{}).get('ground_truth',str(GT)))
    frame_times = [float(x) * 1e-9 for x in times_path.read_text().splitlines() if x.strip()]
    frame_count = len(frame_times)
    if meta['return_code'] != 0 or meta['failure']:
        reasons.append('process_failure')
    if not meta['switches'].get('complete_shutdown', False):
        reasons.append('background_completion_unverified')
    if len(tracking) != frame_count:
        reasons.append('incomplete_tracking')
    if [int(r['frame']) for r in tracking] != list(range(len(tracking))):
        reasons.append('frame_sequence')
    trajectory = None
    try:
        trajectory = trajectory_metrics(run / 'f_KF_PROFILE.txt', gt_path, frame_count, frame_times)
    except Exception as error:
        reasons.append('trajectory_unavailable:' + type(error).__name__)
    if trajectory:
        if trajectory['pose_coverage'] < 0.99 or trajectory['gt_pose_coverage'] < 0.99:
            reasons.append('trajectory_incomplete')
    if not tracking:
        reasons.append('no_tracking')
        first = last = None
    else:
        first, last = float(tracking[0]['start_monotonic_s']), float(tracking[-1]['end_monotonic_s'])
    rss = weighted(memory, 'rss_kib', first, last, gap_limit=4 * meta['interval_s']) if first else None
    pss = weighted(memory, 'pss_kib', first, last, 'pss_sample_s',
                   3 * meta['pss_interval_s']) if first else None
    if not rss or rss['coverage'] < 0.99:
        reasons.append('rss_coverage')
    if not pss or pss['coverage'] < 0.97:
        reasons.append('pss_coverage')
    if any(float(r['swap_kib']) > 0 for r in memory if r['swap_kib']):
        reasons.append('process_swap')
    if len(memory) >= 2 and (memory[0]['pswpin'] != memory[-1]['pswpin'] or
                              memory[0]['pswpout'] != memory[-1]['pswpout']):
        reasons.append('system_swap_activity')
    event_counts = {}
    release_bytes = archive_bytes = 0
    if (run / 'profile_events.csv').exists():
        try:
            events = strict_rows(run / 'profile_events.csv', ['kind', 'status', 'value'])
        except (OSError, ValueError) as error:
            events = []
            reasons.append('events_csv_' + type(error).__name__)
        for row in events:
            event_counts[row['kind']] = event_counts.get(row['kind'], 0) + 1
            if row['kind'] == 'released':
                release_bytes += int(row['value'])
            if row['kind'] == 'archive_end':
                archive_bytes += int(row['value'])
                if row['status'] != '1':
                    reasons.append('archive_failure')
        if meta['switches'].get('complete_shutdown', False):
            for kind in ('shutdown_end', 'lm_thread_end', 'lc_thread_end'):
                if event_counts.get(kind) != 1:
                    reasons.append('missing_' + kind)
        if event_counts.get('reset', 0) or event_counts.get('new_map', 0):
            reasons.append('map_reset')
        retired = {r['uid']: r for r in events if r['kind'] == 'retired'}
        if meta['mode'] in ('archive', 'reclaim') and (
                not retired or event_counts.get('archive_end', 0) != len(retired)):
            reasons.append('archive_retirement_count')
        if meta['mode'] not in ('archive', 'reclaim') and event_counts.get('archive_end', 0):
            reasons.append('unexpected_archive')
        if meta['mode'] != 'reclaim' and event_counts.get('released', 0):
            reasons.append('unexpected_release')
        fields = {'descriptor_bytes': 'release_descriptors',
                  'feature_index_capacity_bytes': 'release_bow_index',
                  'grid_capacity_bytes': 'release_grid'}
        for item in (r for r in events if r['kind'] == 'released'):
            before = retired.get(item['uid'])
            if before is None:
                reasons.append('release_without_retirement')
                continue
            if item['status'] != '1' or int(item['vector_capacity_bytes']) != int(before['vector_capacity_bytes']):
                reasons.append('release_status_or_geometry')
            for field, option in fields.items():
                expected = 0 if meta['switches'][option] else int(before[field])
                if int(item[field]) != expected:
                    reasons.append('release_policy_' + field)
            for field in ('bow_entries', 'feature_nodes'):
                expected = 0 if meta['switches']['release_bow_index'] else int(before[field])
                if int(item[field]) != expected:
                    reasons.append('release_policy_' + field)
            expected_difference = sum(int(before[field])-int(item[field]) for field in
                ('descriptor_bytes', 'vector_capacity_bytes', 'grid_capacity_bytes',
                 'feature_index_capacity_bytes'))
            if int(item['value']) != expected_difference or expected_difference < 0:
                reasons.append('release_capacity_proxy')
    else:
        events = []
    swap_files = list((run / 'swap').glob('*.swap'))
    swap_allocated = sum(p.stat().st_blocks * 512 for p in swap_files)
    if event_counts.get('archive_end', 0) != len(swap_files):
        reasons.append('archive_file_mismatch')
    if meta['mode'] == 'reclaim' and event_counts.get('released', 0) != event_counts.get('archive_end', 0):
        reasons.append('release_event_mismatch')
    if list((run / 'swap').glob('*.tmp')):
        reasons.append('partial_archive')
    if (run / 'asan').exists() and list((run / 'asan').glob('report*')):
        reasons.append('asan_report')
    def optional_rows(name):
        try:
            return strict_rows(run / name, ['latency_ms'])
        except (OSError, ValueError) as error:
            reasons.append(name + '_' + type(error).__name__)
            return []
    lm = optional_rows('profile_local_mapping.csv')
    lc = optional_rows('profile_loop_closing.csv')
    result = dict(run=run.name, source=meta['source'], variant=meta['variant'], mode=meta['mode'],
        build=meta['build'], switches=meta['switches'], return_code=meta['return_code'],
        failure=meta['failure'], valid_measurement=not reasons, invalid_reasons=sorted(set(reasons)),
        frames=len(tracking), trajectory=trajectory, rss=rss, pss=pss,
        lifetime_peak_rss_kib=meta['peak_rss_kib'],
        tracking_latency=percentiles([float(r['latency_ms']) for r in tracking]),
        lm_operations=len(lm), lc_operations=len(lc), event_counts=event_counts,
        released_capacity_proxy_bytes=release_bytes, archive_logical_bytes=archive_bytes,
        archive_allocated_bytes=swap_allocated, archive_files=len(swap_files),
        sample_count=len(memory), mapping_window_s=[first, last],
        notes=['Capacity proxy is not physical RAM reduction.',
               'Normal process exit and complete output do not establish reader safety.'])
    save(run / 'summary.json', result)
    return result

def collect(args):
    source = REPO
    artifact = Path(args.build_dir).resolve()
    binary = artifact / 'Examples/Stereo-Inertial/stereo_inertial_euroc'
    library = artifact / 'lib/libORB_SLAM3.so'
    vocab = Path(args.vocabulary).resolve() if args.vocabulary else ROOT / 'src/ORB_SLAM3/Vocabulary/ORBvoc.txt'
    run = STUDY / 'runs' / args.run
    if run.exists():
        raise ValueError('Refusing to overwrite ' + str(run))
    run.mkdir(parents=True)
    (run / 'swap').mkdir()
    sequence = Path(args.sequence).resolve() if args.sequence else SEQUENCE
    settings = Path(args.settings).resolve() if args.settings else SETTINGS
    times = Path(args.timestamps).resolve() if args.timestamps else TIMES
    gt = Path(args.ground_truth).resolve() if args.ground_truth else GT
    if args.cache_state == 'external-cold' and not args.vocabulary_sha256:
        raise ValueError('external-cold requires a predeclared --vocabulary-sha256; do not pre-read the vocabulary')
    inputs = [binary, library, vocab, settings, times, gt,
              REPO / 'Thirdparty/DBoW2/lib/libDBoW2.so',
              artifact / 'dependencies/libg2o.so',
              sequence / 'mav0/imu0/data.csv',
              sequence / 'mav0/cam0/data.csv', sequence / 'mav0/cam1/data.csv']
    switches = json.loads(args.switches)
    command = [str(binary), str(vocab), str(settings), str(sequence), str(times), 'KF_PROFILE']
    metadata = dict(source=args.source, variant=args.variant, mode=args.mode,
        build=args.build, switches=switches, command=command,
        input_sha256={str(p): (args.vocabulary_sha256 if p==vocab and args.cache_state=='external-cold' else digest(p)) for p in inputs},
        inputs=dict(sequence=str(sequence),settings=str(settings),timestamps=str(times),ground_truth=str(gt),vocabulary=str(vocab)),
        host=dict(machine=__import__('platform').machine(),kernel=__import__('platform').release(),clock_ticks=os.sysconf('SC_CLK_TCK'),affinity=sorted(os.sched_getaffinity(0)) if hasattr(os,'sched_getaffinity') else None),
        observation_schema=1, cache_state=args.cache_state, cache_precondition=args.cache_evidence,
        vocabulary_hash_verified_after_run=False,
        source_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=str(REPO)).decode().strip(),
        source_repository=str(REPO), build_dir=str(artifact),
        generated_config_sha256=digest(artifact/'generated/KfExperimentConfig.h'),
        source_sha256={p:digest(source/p) for p in SOURCE_FILES+['include/KfExperimentConfig.h.in','include/KfProfile.h','src/KfProfile.cc']+[
            p for p in OPTIONAL_SOURCE_FILES if (source/p).is_file()]},
        profiler_sha256=digest(__file__), interval_s=args.interval,
        pss_interval_s=args.pss_interval, timeout_s=args.timeout,
        start_s=time.monotonic(), return_code=None, failure=None)
    env = os.environ.copy()
    env.pop('ASAN_OPTIONS', None)
    env['ORB_PROFILE_DETAIL'] = '1' if args.detail else '0'
    env['LD_LIBRARY_PATH'] = ':'.join(map(str,[artifact/'lib',artifact/'dependencies',REPO/'Thirdparty/DBoW2/lib']))
    env['ORB_KF_MODE'] = args.mode
    env.pop('ORB_SLAM3_KF_SWAP_DIR', None)
    if args.mode in ('archive', 'reclaim'):
        env['ORB_SLAM3_KF_SWAP_DIR'] = str(run / 'swap')
    if args.build == 'ASan':
        (run / 'asan').mkdir()
        env['ASAN_OPTIONS'] = ('halt_on_error=1:abort_on_error=1:detect_leaks=0:'
                               'allow_addr2line=1:log_path=' + str(run / 'asan/report'))
    metadata['environment'] = {key: env.get(key) for key in
        ('ORB_KF_MODE', 'ORB_SLAM3_KF_SWAP_DIR', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
         'MALLOC_ARENA_MAX', 'GLIBC_TUNABLES', 'LD_PRELOAD', 'LD_LIBRARY_PATH',
         'ASAN_OPTIONS','ORB_PROFILE_DETAIL')}
    if True:
        cache_dir = 'build_asan' if args.build == 'ASan' else 'build'
        cache = (artifact / 'CMakeCache.txt').read_text()
        asan_option = 'ORB_KF_ASAN:BOOL=' + ('ON' if args.build == 'ASan' else 'OFF')
        if asan_option not in cache:
            raise ValueError('Build instrumentation mismatch: ' + asan_option)
        for key, value in switches.items():
            option = ('ORB_DBOW_' + key[5:].upper() if key.startswith('dbow_') else 'ORB_KF_' + key.upper()) + ':BOOL=' + ('ON' if value else 'OFF')
            if option not in cache:
                raise ValueError('Build configuration mismatch: ' + option)
    if 'ORB_KF_PROFILER:BOOL=ON' not in cache:
        raise ValueError('Collection requires ORB_KF_PROFILER=ON')
    if subprocess.check_output(['git','status','--porcelain','--untracked-files=no'],cwd=str(REPO)).strip():
        raise ValueError('Commit source changes before collecting')
    manifest = json.loads((artifact/'build-manifest.json').read_text())
    if manifest.get('validated_source_commit', manifest['commit']) != metadata['source_commit']:
        raise ValueError('Build and checked-out source commits differ')
    metadata['ldd'] = subprocess.check_output(['ldd',str(binary)],env=env).decode()
    if 'not found' in metadata['ldd']: raise ValueError('Unresolved shared library')
    save(run / 'metadata.json', metadata)
    finished = threading.Event()
    reaped = {}
    process = None
    try:
        with (run / 'run.log').open('w') as log:
            process = subprocess.Popen(command, cwd=str(run), env=env,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            metadata['pid'] = process.pid
            def reap():
                try:
                    _, status, usage = os.wait4(process.pid, 0)
                    reaped['return_code'] = os.WEXITSTATUS(status) if os.WIFEXITED(status) else -os.WTERMSIG(status)
                    reaped['peak_rss_kib'] = usage.ru_maxrss
                    reaped['user_s'] = usage.ru_utime
                    reaped['system_s'] = usage.ru_stime
                    reaped['minor_faults'] = usage.ru_minflt
                    reaped['major_faults'] = usage.ru_majflt
                    reaped['end_s'] = time.monotonic()
                finally:
                    finished.set()
            waiter = threading.Thread(target=reap)
            waiter.start()
            from observation_analysis import sample_resources, RESOURCE_FIELDS
            with (run/'profile_resources.csv').open('w',newline='') as resource_target, (run / 'profile_memory.csv').open('w', newline='') as target:
                resource_writer=csv.DictWriter(resource_target,fieldnames=RESOURCE_FIELDS)
                resource_writer.writeheader()
                writer = csv.DictWriter(target, fieldnames=MEM_FIELDS)
                writer.writeheader()
                next_pss = metadata['start_s']
                while not finished.is_set():
                    tick = time.monotonic()
                    if 'loaded_libraries' not in metadata:
                        try:
                            maps = Path('/proc/{}/maps'.format(process.pid)).read_text()
                            libs = sorted(set(line.split()[-1] for line in maps.splitlines() if '/' in line and '.so' in line))
                            if all(any(x.endswith('/' + name) for x in libs)
                                   for name in ('libORB_SLAM3.so', 'libg2o.so', 'libDBoW2.so')):
                                metadata['loaded_libraries'] = libs
                        except OSError:
                            pass
                    if tick - metadata['start_s'] > args.timeout:
                        raise TimeoutError('run exceeded timeout')
                    try:
                        row = sample_memory(process.pid, tick >= next_pss)
                    except FileNotFoundError:
                        if finished.wait(0.05):
                            break
                        continue
                    resource_writer.writerow(sample_resources(process.pid))
                    resource_target.flush()
                    writer.writerow(row)
                    target.flush()
                    if tick >= next_pss:
                        next_pss = tick + args.pss_interval
                    finished.wait(max(0.0, args.interval - (time.monotonic() - tick)))
            waiter.join()
    except BaseException as error:
        metadata['failure'] = type(error).__name__ + ': ' + str(error)
        if process and not finished.is_set():
            os.killpg(process.pid, signal.SIGTERM)
            if not finished.wait(10):
                os.killpg(process.pid, signal.SIGKILL)
                finished.wait()
    finally:
        metadata.update(reaped)
        actual_vocab_hash = digest(vocab)
        metadata['vocabulary_hash_verified_after_run'] = actual_vocab_hash == metadata['input_sha256'][str(vocab)]
        if not metadata['vocabulary_hash_verified_after_run']:
            metadata['failure'] = 'Vocabulary hash mismatch after run'
        metadata['end_s'] = reaped.get('end_s', time.monotonic())
        save(run / 'metadata.json', metadata)
    from observation_analysis import analyze
    observation_result = analyze(run)
    save(run/'observations-summary.json',observation_result)
    result = summarize(run)
    print(json.dumps({'run': args.run, 'valid': result['valid_measurement'],
                      'reasons': result['invalid_reasons'],
                      'trajectory': result['trajectory']}, sort_keys=True))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action')
    run = sub.add_parser('run')
    for key in ('source', 'variant', 'mode', 'build', 'run', 'switches'):
        run.add_argument('--' + key, required=True)
    run.add_argument('--build-dir', required=True, help='Binary directory configured from the canonical repository')
    run.add_argument('--vocabulary', help='Common, immutable vocabulary input; defaults to the repository ORBvoc.txt')
    for option in ('sequence','settings','timestamps','ground-truth'):
        run.add_argument('--'+option, help='Explicit immutable input; defaults retain the historical MH01 configuration')
    run.add_argument('--detail',action='store_true',help='Emit diagnostic BoW digests, scores and ordered candidates; extra overhead')
    run.add_argument('--cache-state',choices=('uncontrolled','warm','external-cold'),default='uncontrolled',help='Declared cache protocol; external-cold is not automatically established or verified')
    run.add_argument('--cache-evidence',default='unspecified',help='Describe external cache preparation and device; collector never drops caches')
    run.add_argument('--vocabulary-sha256',help='Expected SHA-256; external-cold skips pre-run vocabulary hashing and verifies after exit')
    run.add_argument('--interval', type=float, default=0.1)
    run.add_argument('--pss-interval', type=float, default=1.0)
    run.add_argument('--timeout', type=float, default=1200)
    summary = sub.add_parser('summarize')
    summary.add_argument('run')
    args = parser.parse_args()
    require_root()
    for key in ('interval','pss_interval','timeout'):
        if hasattr(args,key) and (not __import__('math').isfinite(getattr(args,key)) or getattr(args,key)<=0): parser.error(key+' must be finite and positive')
    if args.action == 'run':
        collect(args)
    elif args.action == 'summarize':
        print(json.dumps(summarize(STUDY / 'runs' / args.run), indent=2))
    else:
        parser.error('Choose run or summarize')

if __name__ == '__main__':
    main()
