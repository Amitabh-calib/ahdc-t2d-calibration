#!/usr/bin/env python3
"""Prepare and verify the unchanged Test6 400K correction overlay.

This module performs setup only. It does not read detector data, alter a HIPO,
modify a T0 table, clone CCDB, launch a recook, or change installed runtime files.
The 14 corrected Java sources and their 27 regression contracts are delegated
to the previously delivered correction pack, whose own manifest is verified.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import traceback


SCHEMA = 'AHDC_TEST6_CORRECTION_OVERLAY_V1'
READY_NAME = 'Overlay_Ready.json'


def _need(ok, message):
    if not ok:
        raise RuntimeError(message)


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _save(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp.' + str(os.getpid()))
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def _regular_within(root, relative):
    name = Path(relative)
    _need(not name.is_absolute() and '..' not in name.parts, 'Unsafe overlay evidence path: ' + str(relative))
    p = root / name
    _need(p.is_file() and not p.is_symlink() and root in p.resolve().parents,
          'Missing or redirected overlay evidence: ' + str(p))
    return p


def _module(pack):
    pack = Path(pack).resolve()
    path = pack / 'run.py'
    _need(path.is_file(), 'Correction runner missing: ' + str(path))
    spec = importlib.util.spec_from_file_location('test6_correction_overlay_source', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verify_pack()
    _need(module.NAME == 'AHDC_Test6_400K_Correction_Test_v1', 'Unexpected correction pack/version')
    return module


def validate_overlay_receipt(receipt_path, expected_sha256, expected_runtime=None, expected_java=None,
                             verify_runtime_files=False):
    """Read-only launch guard; a caller must supply the externally pinned receipt SHA.

    The normal per-stage path validates the full compiled class set and all
    origin/regression receipts. Optional runtime validation also hashes all
    installed JARs and the official model/map/schema assets. No files are made.
    """
    receipt_path = Path(receipt_path)
    _need(receipt_path.is_file() and not receipt_path.is_symlink(),
          'Verified correction receipt is missing or redirected: ' + str(receipt_path))
    _need(isinstance(expected_sha256, str) and len(expected_sha256) == 64
          and _sha(receipt_path) == expected_sha256, 'Correction receipt changed or unpinned')
    receipt_path = receipt_path.resolve()
    receipt = _read(receipt_path)
    _need(receipt.get('schema') == SCHEMA and receipt.get('status') == 'VERIFIED_CORRECTION_OVERLAY',
          'Correction overlay is not verified')
    root = receipt_path.parent
    _need(Path(receipt['overlay_directory']).resolve() == root,
          'Correction receipt belongs to another work directory')
    _need(receipt.get('source_files') == 14 and receipt.get('reproduced_defects') == 27,
          'Incorrect correction source/contract set')
    if expected_runtime is not None:
        _need(Path(receipt['runtime_directory']).resolve() == Path(expected_runtime).resolve(),
              'Correction overlay was compiled against another COATJAVA runtime')
    if expected_java is not None:
        _need(Path(receipt['java']).resolve() == Path(expected_java).resolve(),
              'Correction overlay was compiled using another Java executable')
    classes = Path(receipt['classes_directory'])
    _need(classes.is_dir() and not classes.is_symlink() and classes.resolve() == root / 'classes',
          'Incorrect correction class directory')
    entries = list(classes.rglob('*'))
    _need(not any(p.is_symlink() for p in entries), 'Symlink in correction class directory')
    _need(all(p.is_dir() or (p.is_file() and p.suffix == '.class') for p in entries),
          'Unexpected nonclass resource in correction class directory')
    declared = receipt.get('compiled_classes')
    _need(isinstance(declared, dict) and declared, 'Correction class inventory is empty')
    actual = {str(p.relative_to(classes)): _sha(p) for p in sorted(classes.rglob('*.class'))}
    _need(actual == declared, 'Compiled correction class set changed')
    evidence = receipt.get('evidence_sha256')
    _need(isinstance(evidence, dict) and evidence, 'Correction origin/regression evidence is missing')
    for relative, expected in evidence.items():
        _need(_sha(_regular_within(root, relative)) == expected,
              'Correction evidence changed: ' + relative)
    for pathkey, relative in [
            ('native_class_spec', 'Native_Class_Spec.json'),
            ('corrected_class_spec', 'Corrected_Class_Spec.json'),
            ('regression_summary', 'checks/Regression_Summary.json')]:
        _need(Path(receipt[pathkey]).resolve() == root / relative and relative in evidence,
              'Incorrect correction evidence binding: ' + pathkey)
    summary = _read(root / 'checks/Regression_Summary.json')
    _need(summary.get('all_passed') is True and summary.get('native_defects_reproduced') == 27
          and summary.get('corrected_contracts_passed') == 27,
          'Correction regression contracts did not pass')
    if verify_runtime_files:
        runtime = _read(root / 'Runtime.json')
        _need(Path(runtime['coatjava']).resolve() == Path(receipt['runtime_directory']).resolve()
              and Path(runtime['java']).resolve() == Path(receipt['java']).resolve(),
              'Correction runtime evidence binding differs')
        for name, info in runtime['jars'].items():
            path = Path(name)
            _need(path.is_file() and path.stat().st_size == info['bytes'] and _sha(path) == info['sha256'],
                  'Installed runtime JAR changed: ' + name)
        for name, info in _read(root / 'Runtime_Data.json').items():
            path = Path(name)
            _need(path.is_file() and path.stat().st_size == info['bytes'] and _sha(path) == info['sha256'],
                  'Official runtime model/map/schema changed: ' + name)
    return receipt


def prepare_overlay(correction_pack, overlay_directory, run_directory, *, runtime=None,
                    java=None, groovy_lib=None):
    """Prepare once under the caller's setup lock, or verify a completed setup.

    A partial/failed overlay directory is deliberately not resumed or replaced.
    Its logs are retained. A new setup directory is required for another attempt.
    Returns (absolute receipt path, receipt SHA256, parsed receipt).
    """
    correction_pack = Path(correction_pack).resolve()
    overlay_directory = Path(overlay_directory).resolve()
    run_directory = Path(run_directory).resolve()
    _need(run_directory.is_dir(), 'Farm run directory does not exist')
    module = _module(correction_pack)
    receipt_path = overlay_directory / READY_NAME
    if overlay_directory.exists():
        _need(receipt_path.is_file(),
              'Overlay setup is incomplete; keep its evidence and use a new setup directory: ' + str(overlay_directory))
        digest = _sha(receipt_path)
        receipt = validate_overlay_receipt(receipt_path, digest, runtime, java, verify_runtime_files=True)
        _need(Path(receipt['correction_pack']).resolve() == correction_pack
              and receipt['correction_manifest_sha256'] == _sha(correction_pack / 'SHA256.json'),
              'Ready overlay belongs to another correction source pack')
        return receipt_path, digest, receipt
    overlay_directory.mkdir(parents=False)
    config = {'work': str(overlay_directory), 'run_directory': str(run_directory),
              'runtime': str(runtime) if runtime else None, 'java': str(java) if java else None,
              'groovy_lib': str(groovy_lib) if groovy_lib else None, 'checks_only': True}
    _save(overlay_directory / 'Setup_Request.json', config)
    work = module.Work(config)
    # Match the iterative runner's explicit-runtime environment. Preserve farm
    # temp-directory variables themselves; JVM option strings cannot inject code.
    for key in ('CLASSPATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS'):
        work.env.pop(key, None)
    try:
        work.preflight()
        work.checks()
        _need(module.verify_pack() == _sha(correction_pack / 'SHA256.json'), 'Correction source changed during setup')
        evidence_names = ['Runtime.json', 'Runtime_Data.json', 'Compiled_Classes.json',
                          'Native_Class_Spec.json', 'Corrected_Class_Spec.json',
                          'checks/Regression_Summary.json', 'checks/native_class_origins.json',
                          'checks/corrected_class_origins.json', 'checks/native_reconstruction.json',
                          'checks/corrected_reconstruction.json', 'checks/native_fitting.json',
                          'checks/corrected_fitting.json', 'checks/native_pipeline.json',
                          'checks/corrected_pipeline.json', 'checks/Combined_Edge_Checks.json',
                          'checks/Calibration_Helper.json', 'checks/io/IO_Checks.json',
                          'checks/prefix_4/Source_Identity.json', 'checks/prefix_5/Source_Identity.json',
                          'checks/comparison_fixture/QA.json',
                          'checks/driver_fixture/Driver_Contract_Results.json']
        receipt = {
            'schema': SCHEMA, 'status': 'VERIFIED_CORRECTION_OVERLAY', 'created_utc': module.utc(),
            'host': socket.getfqdn(), 'overlay_directory': str(overlay_directory),
            'correction_pack': str(correction_pack),
            'correction_manifest_sha256': _sha(correction_pack / 'SHA256.json'),
            'source_files': 14, 'reproduced_defects': 27,
            'scope': 'Same 27 corrected contracts as the 400K correction test; no claim of all possible bugs removed.',
            'runtime_directory': str(work.rt['root']), 'java': str(work.rt['java']),
            'groovy_lib': str(work.rt['groovy_lib']),
            'original_classpath': list(map(str, work.rt['jars'])),
            'classes_directory': str(overlay_directory / 'classes'),
            'compiled_classes': _read(overlay_directory / 'Compiled_Classes.json'),
            'native_class_spec': str(overlay_directory / 'Native_Class_Spec.json'),
            'corrected_class_spec': str(overlay_directory / 'Corrected_Class_Spec.json'),
            'regression_summary': str(overlay_directory / 'checks/Regression_Summary.json'),
            'evidence_sha256': {name: _sha(_regular_within(overlay_directory, name)) for name in evidence_names},
            'installed_runtime_modified': False, 'input_events_read': 0,
            't0_tables_modified': False, 'detector_reconstruction_performed': False,
        }
        _save(receipt_path, receipt)
        digest = _sha(receipt_path)
        validate_overlay_receipt(receipt_path, digest, work.rt['root'], work.rt['java'], verify_runtime_files=True)
        work.update('overlay_ready', status='CHECKS_COMPLETE', receipt=str(receipt_path), receipt_sha256=digest)
        return receipt_path, digest, receipt
    except BaseException as exc:
        work.update('overlay_setup_failed', status='FAILED', error=str(exc))
        _save(overlay_directory / 'Setup_Failure.json', {'error': str(exc), 'traceback': traceback.format_exc()})
        # A receipt is only published for a fully validated setup. If a final
        # validation failed, retain it explicitly as failed evidence.
        if receipt_path.exists():
            os.replace(receipt_path, overlay_directory / 'Overlay_Failed.json')
        raise


# Short alias for a coordinator; the explicit function is preferred in reports.
prepare = prepare_overlay
