"""Read actual run provenance; reject grouping incompatible repeats."""
import json,hashlib
def context(root,audits):
    groups={};builds=set()
    for a in audits:
        meta=json.loads((root/'runs'/a['run']/'metadata.json').read_text())
        build=meta['build'];builds.add(build)
        commit=meta.get('source_commit')
        identity=(commit or json.dumps(meta.get('source_sha256',{}),sort_keys=True),
            build,json.dumps(meta.get('switches',{}),sort_keys=True),
            tuple(sorted(h for p,h in meta['input_sha256'].items() if p.endswith(('/stereo_inertial_euroc','/libORB_SLAM3.so'))))
        )
        group=groups.setdefault(a['group'],{'identities':set(),'commits':set(),'n':0})
        group['identities'].add(identity);group['commits'].add('git:'+commit if commit else 'manifest-sha256:'+hashlib.sha256(json.dumps(meta.get('source_sha256',{}),sort_keys=True).encode()).hexdigest());group['n']+=1
    if len(builds)>1:raise ValueError('Separate build types before aggregating or reporting')
    if any(len(g['identities'])>1 for g in groups.values()):raise ValueError('A group mixes source/build/switch/binary identities')
    plan=json.loads((root/'plan.json').read_text())
    return dict(groups=groups,build='/'.join(sorted(builds)) or 'unavailable',
        sequence=plan.get('sequence','recorded input'),total=len(audits),
        versions='; '.join({'baseline':'baseline','A_grid_desc_bow':'A','B_grid_desc':'B','C_grid_bow':'C'}.get(k,k)+' '+','.join(c.split(':')[0]+':'+c.split(':')[-1][:8] for c in sorted(g['commits'])) for k,g in sorted(groups.items())),
        counts=', '.join({'baseline':'baseline','A_grid_desc_bow':'A','B_grid_desc':'B','C_grid_bow':'C'}.get(k,k)+': n='+str(g['n']) for k,g in sorted(groups.items())))
