"""Copy compact, verified shared evidence into a final case results archive."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path


def need(ok, message):
    if not ok:
        raise RuntimeError('Shared study evidence: ' + message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def collect(workflow_dir, destination):
    """No reconstruction/fit/CCDB changes; a completed comparison is required."""
    code, destination = Path(workflow_dir).resolve(), Path(destination)
    runtime_policy = module(code/'RuntimePolicy.py', 'test6_export_runtime_policy')
    policy, setup = runtime_policy.verified_setup(code)
    setup_path = Path(policy['setup_receipt'])
    comparison = setup_path.parent/'Baseline_Comparison.json'
    need(comparison.is_file(), 'six-baseline comparison is not complete')
    pairing = module(code/'BaselinePairing.py', 'test6_export_baseline_pairing')
    verified_comparison = pairing.wait_for_baseline_comparison(code, poll_seconds=10)
    need(json.loads(comparison.read_bytes()) == verified_comparison,
         'baseline comparison changed during export verification')
    overlay_path = Path(setup['overlay_receipt'])
    helper = module(code/'correction_overlay.py', 'test6_export_overlay_guard')
    overlay = helper.validate_overlay_receipt(overlay_path, setup['overlay_receipt_sha256'])
    audit = Path(setup['input_audit'])
    requested = {
        'Setup_Ready.json': (setup_path, policy['setup_receipt_sha256'], True),
        'InputAudit/Source_Identity.json': (audit, setup['input_audit_sha256'], True),
        'InputAudit/Audit.log': (audit.parent/'Audit.log', None, False),
        'Correction/Overlay_Ready.json': (overlay_path, setup['overlay_receipt_sha256'], True),
        'Baseline_Comparison.json': (comparison, sha(comparison), True),
    }
    overlay_root = overlay_path.resolve().parent
    for output_name, source in (
        ('Compiled_Classes.json', overlay_root/'Compiled_Classes.json'),
        ('Native_Class_Spec.json', Path(overlay['native_class_spec'])),
        ('Corrected_Class_Spec.json', Path(overlay['corrected_class_spec'])),
        ('Regression_Summary.json', Path(overlay['regression_summary'])),
    ):
        relative = str(source.resolve().relative_to(overlay_root))
        requested['Correction/'+output_name] = (source, overlay['evidence_sha256'][relative], True)
    need(not destination.is_symlink(), 'destination is linked')
    destination.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, (source, expected, bound) in sorted(requested.items()):
        need(source.is_file() and not source.is_symlink(), 'source missing or linked: ' + str(source))
        before = source.read_bytes()
        digest = hashlib.sha256(before).hexdigest()
        need(expected is None or digest == expected, 'source differs from verified receipt: ' + str(source))
        target = destination/name
        for item in (target, *target.parents):
            if item == destination.parent:
                break
            need(not item.is_symlink(), 'linked copied-evidence path: ' + str(item))
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            need(target.is_file() and sha(target) == digest, 'existing copied evidence changed: ' + name)
        else:
            temporary = target.with_name(target.name+'.tmp.'+str(os.getpid()))
            need(not temporary.exists(), 'unfinished evidence copy requires review: ' + str(temporary))
            with temporary.open('xb') as handle:
                handle.write(before)
            temporary.replace(target)
        need(source.read_bytes() == before and sha(target) == digest, 'source/copy changed during export: ' + name)
        files[name] = {'sha256':digest, 'bytes':len(before), 'source':str(source),
                       'bound_by_verification_receipt':bound}
    manifest = {'schema':'AHDC_TEST6_PORTABLE_SHARED_EVIDENCE_V1', 'status':'VERIFIED_COPIES',
                'arm':policy['arm'], 'case_version':policy['case_version'],
                'setup_receipt_sha256':policy['setup_receipt_sha256'], 'files':files,
                'notes':['InputAudit/Audit.log is a diagnostic log copied with a checksum; the authoritative uniqueness result is its receipt-bound Source_Identity.json.',
                         'No HIPO, SQLite database, JAR or compiled class is included.']}
    manifest_file = destination/'MANIFEST.json'
    encoded = (json.dumps(manifest, indent=2, sort_keys=True)+'\n').encode()
    if manifest_file.exists():
        need(not manifest_file.is_symlink() and manifest_file.read_bytes() == encoded,
             'previous shared evidence manifest differs')
    else:
        manifest_file.write_bytes(encoded)
    return manifest
