"""Require six completed baselines with matching native calibration payloads.

This module never launches/resumes a job, edits a calibration, or compares
physics hit/track yields. Both top-level arms must be started. It reads only
new Test6 baseline evidence and writes a separate comparison receipt beside
Setup_Ready.json; the bound setup receipt itself is never modified.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
import time

SCHEMA = 'AHDC_TEST6_SIX_BASELINE_CALIBRATION_V1'
CASE_RE = re.compile(r'^AHDC_Test6_200K_(Native|Corrected)_T0_(Default|Peak60|75P40)_v1$')
ROLES = {(arm, case) for arm in ('Native', 'Corrected') for case in ('Default', 'Peak60', '75P40')}
T0 = 'AHDC:/calibration/alert/ahdc/time_offsets'
T2D = 'AHDC:/calibration/alert/ahdc/time_to_distance_wire'
TABLE_INDICES = {
    'MAGFIELDS:/geometry/shifts/solenoid': 3,
    'ATOF:/calibration/alert/atof/effective_velocity': 3,
    'ATOF:/calibration/alert/atof/time_walk': 4,
    'ATOF:/calibration/alert/atof/attenuation': 3,
    'ATOF:/calibration/alert/atof/time_offsets': 4,
    T0: 3, T2D: 3,
    'AHDC:/calibration/alert/ahdc/raw_hit_cuts': 3,
    'AHDC:/calibration/alert/ahdc/gains': 3,
    'AHDC:/calibration/alert/ahdc/time_over_threshold': 3,
    'ALERT:/calibration/alert/ahdc/gains': 3,
    'GEOMETRY:/geometry/alert/ahdc/layer_alignment': 2,
    'GEOMETRY:/geometry/alert/ahdc/wire_alignment': 3,
}
T0_COLS = ('sector', 'layer', 'component', 't0', 'dt0', 'extra1', 'extra2', 'chi2ndf')
GEOMETRY = {(1, layer, wire) for layer, count in
            {11:47, 21:56, 22:56, 31:72, 32:72, 41:87, 42:87, 51:99}.items()
            for wire in range(1, count + 1)}
MISSING = {(1,11,46), (1,21,55), (1,22,56), (1,32,5), (1,41,61)}


class PeerUnavailable(RuntimeError):
    """A peer stopped; an explicit later resume can retry valid checkpoints."""


def _need(ok, message):
    if not ok:
        raise RuntimeError('Baseline calibration comparison: ' + message)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _inside(path, parent):
    path, parent = Path(path), Path(parent).resolve()
    _need(not path.is_symlink(), 'linked evidence is not accepted: ' + str(path))
    resolved = path.resolve()
    _need(parent in resolved.parents, 'evidence outside its new Test6 directory: ' + str(path))
    cursor = path
    while cursor != cursor.parent and cursor.resolve() != parent:
        _need(not cursor.is_symlink(), 'linked evidence directory: ' + str(cursor))
        cursor = cursor.parent
    return resolved


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp.' + str(os.getpid()))
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


class Evidence:
    def __init__(self, run):
        self.run = Path(run).resolve()
        self.files = {}

    def file(self, path, expected=None):
        path = _inside(path, self.run)
        _need(path.is_file(), 'missing completed evidence: ' + str(path))
        digest = _sha(path)
        if expected is not None:
            _need(digest == expected, 'evidence SHA-256 differs: ' + str(path))
        relative = str(path.relative_to(self.run))
        _need(relative not in self.files or self.files[relative] == digest,
              'evidence changed during comparison: ' + relative)
        self.files[relative] = digest
        return path

    def read(self, path, expected=None):
        return _read(self.file(path, expected))


def read_numeric_table(path, indices, *, input_text=False):
    """Parse all fields as exact finite decimals, keyed by integer indices."""
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    columns, rows = None, {}
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        if input_text and line.lstrip().startswith('#'):
            header = line.lstrip().lstrip('#&').strip().split()
            if header and header[0] == 'sector':
                _need(tuple(header) == T0_COLS, 'invalid supplied T0 header')
                columns = tuple(header)
            continue
        fields = line.split() if input_text else line.split('\t')
        if columns is None:
            columns = tuple(fields)
            _need(len(columns) > indices and len(set(columns)) == len(columns),
                  'invalid table column contract: ' + str(path))
            continue
        _need(len(fields) == len(columns), 'wrong column count at ' + str(path) + ':' + str(number))
        try:
            values = tuple(Decimal(value) for value in fields)
        except (InvalidOperation, ValueError) as error:
            raise RuntimeError('Nonnumeric calibration value at ' + str(path) + ':' + str(number)) from error
        _need(all(value.is_finite() for value in values), 'nonfinite calibration value: ' + str(path))
        _need(all(value == value.to_integral_value() for value in values[:indices]),
              'noninteger calibration key: ' + str(path))
        key = tuple(int(value) for value in values[:indices])
        _need(key not in rows, 'duplicate calibration key: ' + str(path) + ' ' + str(key))
        rows[key] = values
    _need(columns is not None and rows, 'empty calibration table: ' + str(path))
    return {'columns': columns, 'indices': indices, 'rows': rows}


def compare_tables(left, right, label, *, exclude_columns=(), binary64=False):
    _need(left['indices'] == right['indices'] and left['columns'] == right['columns'],
          label + ': column/index contract differs')
    _need(left['rows'].keys() == right['rows'].keys(), label + ': keyed coverage differs')
    excluded = set(exclude_columns)
    for key in sorted(left['rows']):
        for column, old, new in zip(left['columns'], left['rows'][key], right['rows'][key]):
            if column not in excluded:
                equal = old == new
                if binary64 and not equal:
                    a, b = float(old), float(new)
                    equal = math.isfinite(a) and math.isfinite(b) and a == b
                _need(equal, label + ': ' + str(key) + ' ' + column + ' ' + str(old) + ' != ' + str(new))


def _context(directory):
    directory = Path(directory).resolve()
    spec = importlib.util.spec_from_file_location('test6_baseline_pairing_policy', directory / 'RuntimePolicy.py')
    policy_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy_module)
    policy, setup = policy_module.verified_setup(directory)
    setup_path = Path(policy['setup_receipt']).resolve()
    run = setup_path.parent.parent
    _need(setup['records'] == 200000 and setup['duplicates_in_prefix'] == 0,
          'wrong input scope or uniqueness result')
    _need(setup.get('fallback_timezone') == 'America/New_York', 'wrong common fallback timezone')
    roles = {}
    for version, digest in setup['case_manifests'].items():
        matched = CASE_RE.fullmatch(version)
        _need(matched is not None and isinstance(digest, str) and len(digest) == 64,
              'unexpected case in shared setup: ' + str(version))
        role = matched.groups()
        _need(role not in roles, 'duplicate case role: ' + str(role))
        roles[role] = version
    _need(set(roles) == ROLES, 'both arms and all three T0 cases are required')
    return policy, setup, setup_path, run, roles


def _lock_busy(path):
    """Inspect only an existing shared lock; create no file or process."""
    path = Path(path)
    if not path.is_file():
        return False
    _need(not path.is_symlink(), 'linked worker lock: ' + str(path))
    with path.open('rb') as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(held, fcntl.LOCK_UN)
        return False


def _failures(run, roles):
    """Stop on peer failure without preventing a later explicit resume.

    A new worker owns its lock before replacing an old FAILED state. Ignore
    those old markers while the lock is held, as the outer case monitor does.
    Its existing 60-second idle guard detects a silently exited coordinator.
    Unstarted arms have no RUNNING state and remain pending.
    """
    for arm in ('Native', 'Corrected'):
        root = run / ('AHDC_Test6_200K_Offsets_v1_' + arm + '_job')
        active = _lock_busy(root / 'Worker.lock')
        for name in ('Status.json', 'Failure.json'):
            path = root / name
            if path.is_file():
                state = _read(_inside(path, run))
                if not active and (name == 'Failure.json' or str(state.get('status', '')).startswith('FAILED')):
                    raise PeerUnavailable(arm + ' arm failed: ' + str(state.get('error', state)))
                if not active and state.get('status') == 'RUNNING' and (root / 'Worker.lock').is_file():
                    raise PeerUnavailable(arm + ' arm stopped while its state was RUNNING')
    for version in roles.values():
        work = run / (version + '_work')
        active = _lock_busy(work / 'Worker.lock')
        state_file = work / 'Worker_State.json'
        if state_file.is_file():
            state = _read(_inside(state_file, run))
            if not active and str(state.get('status', '')).startswith('FAILED'):
                raise PeerUnavailable(version + ' worker failed: ' + str(state.get('error', state)))
            if not active and state.get('status') == 'RUNNING' and (work / 'Worker.lock').is_file():
                raise PeerUnavailable(version + ' worker stopped while its state was RUNNING')
        link = work / 'Suite_Link.json'
        if link.is_file():
            suite = _inside(_read(_inside(link, run))['suite'], work)
            failure = suite / 'COORDINATOR_FAILED.json'
            if failure.is_file() and not _lock_busy(suite / 'Coordinator.lock'):
                state = _read(failure)
                raise PeerUnavailable(version + ' baseline failed: ' + str(state.get('error', state)))


def _pending(run, roles):
    pending = []
    for role, version in sorted(roles.items()):
        work = run / (version + '_work')
        link = work / 'Suite_Link.json'
        if not link.is_file():
            pending.append(version + ': not prepared')
            continue
        suite = _inside(_read(_inside(link, run))['suite'], work)
        if not (suite / 'CommonBaseline/COMPLETE.json').is_file():
            pending.append(version + ': baseline running or pending')
    return pending


def _completed_file(path, attempt, complete, evidence):
    path = _inside(path, attempt)
    relative = str(path.relative_to(attempt.resolve()))
    hashes = complete.get('compact_evidence_sha256', {})
    _need(relative in hashes, 'file is not sealed in completed-stage evidence: ' + str(path))
    return evidence.file(path, hashes[relative])


def _case(run, role, version, setup, setup_sha, evidence):
    work = run / (version + '_work')
    link = evidence.read(work / 'Suite_Link.json')
    suite = _inside(link['suite'], work)
    code = suite / 'Code'
    case_manifest = evidence.file(work / 'Package_Snapshot/CHECKSUMS.json', setup['case_manifests'][version])
    manifest = _read(case_manifest)
    config = evidence.read(work / 'Package_Snapshot/configuration.json', manifest['files']['configuration.json'])
    _need(config['name'] == version and config['execution_arm'] == role[0]
          and config['records'] == 200000 and config['iterations_per_branch'] == 5,
          'case identity differs: ' + version)
    code_manifest = evidence.read(code / 'SHA256.json', link['code_manifest_sha256'])
    study = evidence.read(code / 'Study.json', code_manifest['Study.json'])
    study_sha = hashlib.sha256(json.dumps(study, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    _need(study_sha == link['study_sha256'], 'study digest differs: ' + version)
    context = {'study_sha256': study_sha, 'run':22522, 'variation':'rgl_spring2025',
               'production_time_literal':'09/11/2026-10:00:00', 'calibration_timezone':'America/New_York',
               't0_input_sha256':code_manifest['T0_Input.txt'], 't0_config_sha256':code_manifest['T0_Config.json']}
    _need(study['source_records'] == 200000 and study['iterations_per_branch'] == 5
          and study['fit_profile'] == 'native-three-model-width10-v1', 'wrong study policy: ' + version)
    policy = evidence.read(code / 'Execution_Policy.json', code_manifest['Execution_Policy.json'])
    _need(policy['case_version'] == version and policy['arm'] == role[0]
          and policy['setup_receipt_sha256'] == setup_sha,
          'baseline does not bind the shared setup: ' + version)
    evidence.file(code / 'Bound_Setup.json', setup_sha)
    source = evidence.read(work / 'Source_Identity.json')
    _need(source['sha256'] == setup['input_sha256'] and source['prefix_sha256'] == setup['prefix_sha256']
          and source['used_records'] == 200000 and Path(source['path']).resolve() == Path(setup['input_path']).resolve(),
          'baseline uses another source prefix: ' + version)
    fresh = evidence.read(suite / 'FreshClone/COMPLETE.json')
    start = evidence.read(suite / 'StartingCalibration/COMPLETE.json')
    baseline = evidence.read(suite / 'CommonBaseline/COMPLETE.json')
    for name, item in (('fresh clone',fresh),('starting calibration',start),('baseline',baseline)):
        _need(item.get('status') == 'COMPLETE' and all(item.get(k) == v for k,v in context.items()),
              name + ' has a different immutable context: ' + version)
    _need(start['fresh_clone_sha256'] == fresh['sqlite_sha256'], 'starting calibration used another clone')
    attempt = _inside(baseline['attempt'], suite / 'CommonBaseline')
    start_attempt = _inside(start['attempt'], suite / 'StartingCalibration')
    actual = evidence.read(_completed_file(attempt / 'Native_Engines.json', attempt, baseline, evidence))
    request = evidence.read(_completed_file(attempt / 'Reconstruct_Request.json', attempt, baseline, evidence))
    recook = evidence.read(_completed_file(attempt / 'Recook.json', attempt, baseline, evidence))
    initial = evidence.read(_completed_file(start_attempt / 'INITIAL10_COMPLETE.json', start_attempt, start, evidence))
    for item in (request, recook, initial):
        _need(all(item.get(k) == v for k,v in context.items()), 'completed native/calibration context mismatch')
    _need(recook.get('status') == 'RECOOK_NATIVE_READBACK_PASS'
          and recook.get('expected_t0_verified') is True
          and all(recook.get(k) == 200000 for k in ('input_events','output_events','readback_events')),
          'baseline full-prefix native readback did not pass')
    _need(initial.get('status') == 'SQLITE_APPLY_PASS' and initial.get('t0_payload_verified') is True
          and initial.get('t2_width_10ns') is True and initial.get('t2d_table_only_t2_width_modified') is True,
          'starting calibration did not pass')
    _need(initial['source_sha256'] == fresh['sqlite_sha256'] and request['ahdc_timestamp'] == start['active_cutoff']
          and request['other_timestamp'] == context['production_time_literal'], 'candidate cutoff/source mismatch')
    _need(Path(request['database']).resolve() == Path(start['sqlite']).resolve()
          and Path(request['expected_t2d_table']).resolve() == Path(start['table']).resolve()
          and Path(request['expected_t0_table']).resolve() == Path(start['expected_t0_table']).resolve(),
          'baseline request names another calibration')
    for label, engine in actual['engines'].items():
        cfg = engine['configuration']
        stamp = start['active_cutoff'] if label == 'AHDC' else context['production_time_literal']
        _need(cfg.get('variation') == 'rgl_spring2025' and cfg.get('timestamp') == stamp and engine.get('init_pass') is True,
              'actual engine configuration differs: ' + label)
    _need(set(actual['engines']) == {'MAGFIELDS','ATOF','AHDC','ALERT'}, 'native engine set differs')
    descriptors = actual['tables']
    _need(set(descriptors) == set(TABLE_INDICES), 'missing/additional native calibration tables')
    tables = {}
    for name, indices in TABLE_INDICES.items():
        descriptor = descriptors[name]
        _need(descriptor['indices'] == indices and Path(descriptor['file']).name == descriptor['file'],
              'native descriptor has wrong index count or filename: ' + name)
        path = _completed_file(attempt / 'Native_Tables' / descriptor['file'], attempt, baseline, evidence)
        evidence.file(path, descriptor['sha256'])
        table = read_numeric_table(path, indices)
        _need(table['columns'] == tuple(descriptor['columns']) and len(table['rows']) == descriptor['rows'],
              'native table descriptor differs: ' + name)
        tables[name] = table
    _need(tables[T0]['columns'] == T0_COLS and set(tables[T0]['rows']) == GEOMETRY
          and set(tables[T2D]['rows']) == GEOMETRY, 'native AHDC wire coverage differs')
    width = tables[T2D]['columns'].index('t2_width')
    _need(all(row[width] == Decimal(10) for row in tables[T2D]['rows'].values()), 'native baseline t2-width is not 10 ns')
    expected_t0 = read_numeric_table(evidence.file(start['expected_t0_table'], start['expected_t0_sha256']),3)
    _need(request['expected_t0_sha256'] == start['expected_t0_sha256'], 'request expected T0 hash differs')
    compare_tables(expected_t0, tables[T0], version + ' expected versus actual T0')
    official_actual = read_numeric_table(evidence.file(start['actual_t0_table'],start['actual_t0_sha256']),3)
    compare_tables(expected_t0, official_actual, version + ' official T0 readback')
    plan = read_numeric_table(evidence.file(start['table'],start['table_sha256']),3)
    # The official CCDB text may carry more decimal digits than Java's
    # Double.toString. Require identical binary64 values, with zero tolerance.
    # Cross-case native exports below still use exact Decimal comparison.
    compare_tables(plan, tables[T2D], version + ' expected versus actual baseline T2D', binary64=True)
    evidence.file(start['t0_provenance'], start['t0_provenance_sha256'])
    supplied = read_numeric_table(evidence.file(code / 'T0_Input.txt',code_manifest['T0_Input.txt']),3,
                                  input_text=role[1] != 'Default')
    t0_config = evidence.read(code / 'T0_Config.json',code_manifest['T0_Config.json'])
    _need(t0_config['input_sha256'] == code_manifest['T0_Input.txt'] == config['t0_sha256'], 'supplied table identity differs')
    fallback = None
    if role[1] == 'Default':
        _need(start['t0_missing_policy'] == 'production_ccdb' and start['t0_supplied_rows'] == 0
              and start['t0_missing_rows'] == 0 and not start['t0_missing_keys'], 'default T0 policy differs')
        compare_tables(supplied, tables[T0], version + ' unchanged default T0')
    else:
        _need(start['t0_missing_policy'] == 'retain_fresh_clone' and start['t0_supplied_rows'] == 571
              and start['t0_missing_rows'] == 5 and {tuple(k) for k in start['t0_missing_keys']} == MISSING,
              'supplied T0 coverage/fallback policy differs')
        _need(supplied['columns'] == T0_COLS and set(supplied['rows']) == GEOMETRY - MISSING,
              'uploaded T0 wire coverage differs')
        _need(start['frozen_t0_fallback_cutoff'] == setup['fixed_fallback_cutoff']
              and start['frozen_t0_fallback_source_db_sha256'] == fresh['sqlite_sha256'],
              'T0 fallback lookup is not from the shared frozen context')
        fallback = read_numeric_table(evidence.file(start['frozen_t0_fallback_table'],start['frozen_t0_fallback_sha256']),3)
        _need(fallback['columns'] == T0_COLS and set(fallback['rows']) == GEOMETRY, 'fallback coverage differs')
        for key, row in tables[T0]['rows'].items():
            intended = fallback['rows'][key][3] if key in MISSING else supplied['rows'][key][3]
            _need(row[3] == intended, 'literal supplied/fallback T0 differs: ' + version + ' ' + str(key))
    return {'version':version, 'role':role, 'tables':tables, 'fallback':fallback,
            'fresh_clone_sha256':fresh['sqlite_sha256'], 'fresh_clone_path':str(Path(fresh['sqlite']).resolve()),
            'wire_skim_sha256':study['input_sha256'], 'wire_skim_bytes':study['input_bytes'],
            'summary':{'version':version,'suite':str(suite),'baseline_attempt':str(attempt),
                       'native_table_count':len(tables),'expected_T0_policy_verified':True,
                       'native_T2D_width_ns':10,'fresh_clone_sha256':fresh['sqlite_sha256'],
                       'native_table_files':{k:v['sha256'] for k,v in descriptors.items()}}}


def compare_completed_baselines(run, roles, setup, setup_path):
    """Read and compare every completed case; useful separately in fixtures."""
    evidence = Evidence(run)
    setup_sha = _sha(evidence.file(setup_path))
    items = {role:_case(run,role,version,setup,setup_sha,evidence) for role,version in sorted(roles.items())}
    _need(len({(v['fresh_clone_path'],v['fresh_clone_sha256']) for v in items.values()}) == 1,
          'the six baselines did not use one unmodified reference clone')
    _need(len({(v['wire_skim_sha256'],v['wire_skim_bytes']) for v in items.values()}) == 1,
          'the six baselines did not use one shared wire input')
    for case in ('Default','Peak60','75P40'):
        left,right = items[('Native',case)],items[('Corrected',case)]
        for table in TABLE_INDICES:
            compare_tables(left['tables'][table],right['tables'][table],case + ' Native/Corrected ' + table)
    anchor = items[('Native','Default')]
    for role,item in items.items():
        for table in TABLE_INDICES:
            if table != T0:
                compare_tables(anchor['tables'][table],item['tables'][table],str(role) + ' common baseline ' + table)
        # T0 may differ, but every auxiliary time-offset column must be production.
        compare_tables(anchor['tables'][T0],item['tables'][T0],str(role) + ' production non-T0 columns',exclude_columns=('t0',))
    fallbacks = [item['fallback'] for item in items.values() if item['fallback'] is not None]
    for table in fallbacks[1:]:
        compare_tables(fallbacks[0],table,'common frozen fallback table')
    # Rehash the small calibration evidence once to detect concurrent changes.
    for relative,digest in evidence.files.items():
        _need(_sha(Path(run) / relative) == digest,'evidence changed while being compared: ' + relative)
    return {'schema':SCHEMA,'status':'BASELINE_CALIBRATION_COMPARISON_PASS',
            'setup_receipt':str(setup_path),'setup_receipt_sha256':setup_sha,
            'input_path':setup['input_path'],'input_sha256':setup['input_sha256'],
            'records':200000,'duplicates_in_prefix':0,
            'prefix_sha256':setup['prefix_sha256'],'prefix_payload_sha256':setup['prefix_payload_sha256'],
            'fixed_fallback_cutoff':setup['fixed_fallback_cutoff'],'fallback_timezone':'America/New_York',
            'case_manifests':setup['case_manifests'],'cases':[item['summary'] for item in items.values()],
            'comparison':'All columns, exact finite Decimal equality by native integer key; row order ignored.',
            'same_T0_native_corrected_all_tables_equal':True,
            'across_T0_all_tables_except_time_offsets_equal':True,
            'non_T0_time_offset_columns_equal':True,'all_four_missing_wire_fallbacks_equal':True,
            'shared_reference_clone_sha256':anchor['fresh_clone_sha256'],
            'shared_wire_skim_sha256':anchor['wire_skim_sha256'],
            'hit_track_yields_compared':False,'jobs_started_or_resumed':False,
            'source_evidence_sha256':evidence.files,'completed_utc':_now()}


def _verify_receipt(path, setup, setup_path, run):
    receipt = _read(_inside(path, run))
    _need(receipt.get('schema') == SCHEMA and receipt.get('status') == 'BASELINE_CALIBRATION_COMPARISON_PASS'
          and receipt.get('setup_receipt_sha256') == _sha(setup_path)
          and receipt.get('case_manifests') == setup['case_manifests'], 'existing comparison receipt belongs to another setup')
    _need(receipt.get('records') == 200000 and receipt.get('input_sha256') == setup['input_sha256']
          and receipt.get('prefix_sha256') == setup['prefix_sha256']
          and receipt.get('prefix_payload_sha256') == setup['prefix_payload_sha256'], 'existing comparison uses another source prefix')
    files = receipt.get('source_evidence_sha256',{})
    _need(isinstance(files,dict) and len(files) >= 6 * len(TABLE_INDICES), 'comparison receipt lacks complete source evidence')
    for relative,digest in files.items():
        _need(not Path(relative).is_absolute() and '..' not in Path(relative).parts,'unsafe comparison evidence path')
        path = _inside(run / relative,run)
        _need(path.is_file() and _sha(path) == digest, 'sealed baseline calibration evidence changed: ' + relative)
    return receipt


def wait_for_baseline_comparison(workflow_dir, poll_seconds=10):
    """Block before branch launch until all six baseline calibrations agree.

    Sleeps are at most 20 seconds and each wait prints a heartbeat. Explicit
    case/arm failures stop all waiting callers promptly. Existing PASS receipts
    are revalidated without rerunning either reconstruction or fitting.
    """
    _need(isinstance(poll_seconds,(int,float)) and 0 < poll_seconds <= 20,'poll_seconds must be in (0,20]')
    _,setup,setup_path,run,roles = _context(workflow_dir)
    output = setup_path.parent / 'Baseline_Comparison.json'
    failure = setup_path.parent / 'Baseline_Comparison_FAILED.json'
    lock = setup_path.parent / 'Baseline_Comparison.lock'
    _need(not output.is_symlink() and not failure.is_symlink() and not lock.is_symlink(), 'linked comparison path')
    while True:
        if output.is_file():
            return _verify_receipt(output,setup,setup_path,run)
        if failure.is_file():
            raise RuntimeError('Baseline calibration comparison previously failed: ' + str(_read(failure).get('error')))
        comparison_started = False
        try:
            _failures(run,roles)
            pending = _pending(run,roles)
            if pending:
                print(_now() + '  WAITING FOR SIX BASELINES | ' + ' | '.join(pending)
                      + ' | Both Native and Corrected jobs must be started.',flush=True)
                time.sleep(poll_seconds)
                continue
            with lock.open('a+') as held:
                try:
                    fcntl.flock(held,fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print(_now() + '  WAITING FOR SIX BASELINES | comparison is being checked by another case',flush=True)
                    time.sleep(poll_seconds)
                    continue
                if output.is_file():
                    return _verify_receipt(output,setup,setup_path,run)
                _need(not failure.is_file(),'another case recorded a baseline comparison failure')
                _failures(run,roles)
                comparison_started = True
                result = compare_completed_baselines(run,roles,setup,setup_path)
                _write(output,result)
                print(_now() + '  SIX BASELINE CALIBRATIONS VERIFIED | 13 native tables checked by key; supplied/default T0 policies verified',flush=True)
                return result
        except Exception as error:
            if not comparison_started or isinstance(error, PeerUnavailable):
                raise
            # A separate failure receipt never mutates bound Setup_Ready.json.
            with lock.open('a+') as held:
                fcntl.flock(held,fcntl.LOCK_EX)
                if output.is_file():
                    return _verify_receipt(output,setup,setup_path,run)
                if not failure.is_file():
                    _write(failure,{'schema':SCHEMA,'status':'FAILED_EVIDENCE_RETAINED',
                                    'setup_receipt_sha256':_sha(setup_path),'error':str(error),'failed_utc':_now()})
            raise
