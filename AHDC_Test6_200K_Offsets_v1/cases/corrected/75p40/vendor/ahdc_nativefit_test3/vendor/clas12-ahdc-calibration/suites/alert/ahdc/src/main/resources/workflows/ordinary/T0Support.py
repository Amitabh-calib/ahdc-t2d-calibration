#!/usr/bin/env python3
"""Strict keyed t0 input/merge checks; no reconstruction or fitting code.

Only the uploaded t0 field is applied. Other time-offset columns remain the
production values. Missing t0 keys can use a separately frozen fresh-clone
lookup only when that policy is explicitly recorded in T0_Config.json.
"""
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

TABLE = '/calibration/alert/ahdc/time_offsets'
COLS = ('sector', 'layer', 'component', 't0', 'dt0', 'extra1', 'extra2', 'chi2ndf')
INDEX_COLS = COLS[:3]
RUN22522_COUNTS = {11: 47, 21: 56, 22: 56, 31: 72, 32: 72, 41: 87, 42: 87, 51: 99}


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def number(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise RuntimeError('Non-numeric time-offset value: ' + repr(value))
    need(result.is_finite(), 'Nonfinite time-offset value: ' + repr(value))
    return result


def key(row):
    result = []
    for name in INDEX_COLS:
        value = number(row[name])
        need(value == value.to_integral_value(), 'Noninteger time-offset key: ' + name)
        result.append(int(value))
    return tuple(result)


def validate_rows(rows, *, expected_keys=None, run=None):
    rows = list(rows)
    need(rows, 'Empty time-offset table')
    found = {}
    for row in rows:
        need(set(row) == set(COLS), 'Time-offset columns differ from native eight-column schema')
        for name in COLS:
            number(row[name])
        row_key = key(row)
        need(row_key not in found, 'Duplicate time-offset key: ' + str(row_key))
        found[row_key] = {name: str(row[name]) for name in COLS}
    if expected_keys is not None:
        expected = set(tuple(k) for k in expected_keys)
        missing, extra = expected - set(found), set(found) - expected
        need(not missing and not extra,
             'Time-offset coverage differs from actual T2D keys; missing=' + str(sorted(missing))
             + ', extra=' + str(sorted(extra)))
    if run == 22522 and expected_keys is not None:
        # Independent run-specific check after deriving coverage from actual keys.
        actual_geometry = {(1, layer, wire) for layer, count in RUN22522_COUNTS.items()
                           for wire in range(1, count + 1)}
        need(set(found) == actual_geometry,
             'Run 22522 actual time-offset/T2D geometry differs from the verified 576-wire keys')
    return [found[k] for k in sorted(found)]


def parse_text(text, *, expected_keys=None, run=None):
    rows = []
    for lineno, line in enumerate(text.splitlines(), 1):
        fields = line.strip().split()
        if not fields:
            continue
        if fields[0].startswith('#'):
            header = line.lstrip().lstrip('#&').strip().split()
            if header and header[0] == 'sector':
                need(tuple(header) == COLS, 'Unexpected time-offset header at line ' + str(lineno))
            continue
        need(len(fields) == len(COLS),
             'Time-offset row must contain exactly eight fields at line ' + str(lineno))
        rows.append(dict(zip(COLS, fields)))
    return validate_rows(rows, expected_keys=expected_keys, run=run)


def read_tsv(path, *, expected_keys=None, run=None):
    with Path(path).open(newline='') as stream:
        reader = csv.DictReader(stream, delimiter='\t')
        need(tuple(reader.fieldnames or ()) == COLS, 'Unexpected time-offset TSV columns')
        return validate_rows(list(reader), expected_keys=expected_keys, run=run)


def write_tsv(path, rows):
    path = Path(path)
    need(not path.exists(), 'Refusing to overwrite time-offset table: ' + str(path))
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=COLS, delimiter='\t', lineterminator='\n')
        writer.writeheader()
        writer.writerows(validate_rows(rows))


def write_import(path, rows):
    path = Path(path)
    need(not path.exists(), 'Refusing to overwrite CCDB time-offset import: ' + str(path))
    with path.open('w') as stream:
        stream.write('# ' + ' '.join(COLS) + '\n')
        for row in validate_rows(rows):
            stream.write(' '.join(row[name] for name in COLS) + '\n')


def _config_keys(value, name):
    need(isinstance(value, list), name + ' must explicitly list detector keys')
    result = []
    for row in value:
        need(isinstance(row, list) and len(row) == 3
             and all(type(x) is int for x in row), 'Invalid key in ' + name)
        result.append(tuple(row))
    need(len(result) == len(set(result)), 'Duplicate configured key in ' + name)
    return set(result)


def load_bundle(directory, expected_run):
    directory = Path(directory).resolve()
    config_path = directory / 'T0_Config.json'
    need(config_path.is_file(), 'Missing frozen T0_Config.json')
    config = json.loads(config_path.read_text())
    required = {'schema_version', 'run', 'table', 'input_file', 'input_sha256',
                'expected_input_rows', 'expected_input_keys', 'expected_missing_keys',
                'missing_policy'}
    need(required <= set(config), 'Incomplete frozen T0 configuration')
    need(config['schema_version'] == 1 and config['run'] == expected_run,
         'T0 configuration run/schema mismatch')
    need(config['table'] == TABLE, 'T0 configuration targets another CCDB table')
    need(config['input_file'] == 'T0_Input.txt', 'T0 input must be adjacent T0_Input.txt')
    need(config['missing_policy'] in ('error', 'retain_fresh_clone'),
         'Unapproved missing-t0 policy; expected error or retain_fresh_clone')
    path = directory / config['input_file']
    need(path.is_file() and not path.is_symlink(), 'Missing or linked frozen T0 input')
    need(isinstance(config['input_sha256'], str) and len(config['input_sha256']) == 64,
         'Invalid required T0 input SHA-256')
    need(sha256(path) == config['input_sha256'], 'Uploaded T0 input bytes changed')
    rows = parse_text(path.read_text())
    supplied_keys = {key(row) for row in rows}
    need(type(config['expected_input_rows']) is int
         and len(rows) == config['expected_input_rows'], 'Uploaded T0 row count changed')
    need(supplied_keys == _config_keys(config['expected_input_keys'], 'expected_input_keys'),
         'Uploaded T0 detector keys differ from frozen configuration')
    missing = _config_keys(config['expected_missing_keys'], 'expected_missing_keys')
    need(not supplied_keys.intersection(missing), 'Configured missing key is supplied')
    return {'config': config, 'config_sha256': sha256(config_path),
            'input_path': str(path), 'input_sha256': sha256(path), 'rows': rows}


def context(bundle):
    return {'t0_input_sha256': bundle['input_sha256'],
            't0_config_sha256': bundle['config_sha256']}


def close(left, right):
    left, right = number(left), number(right)
    return abs(left - right) <= Decimal('1e-11') * (Decimal(1) + max(abs(left), abs(right)))


def compare(expected, actual, label='Time-offset readback'):
    a = {key(row): row for row in validate_rows(expected)}
    b = {key(row): row for row in validate_rows(actual, expected_keys=a)}
    for row_key in a:
        for name in COLS:
            need(close(a[row_key][name], b[row_key][name]),
                 f'{label} differs at {row_key}, {name}: '
                 f'{a[row_key][name]} vs {b[row_key][name]}')


def merge_t0(production_rows, supplied_rows, fallback_rows, config, t2d_keys):
    """Return expected complete payload and provenance; never infer a t0 value."""
    production_rows = validate_rows(production_rows, expected_keys=t2d_keys, run=config['run'])
    production = {key(row): row for row in production_rows}
    supplied = {key(row): row for row in validate_rows(supplied_rows)}
    missing, extra = set(production) - set(supplied), set(supplied) - set(production)
    need(not extra, 'Uploaded T0 has keys absent from current native tables: ' + str(sorted(extra)))
    need(missing == _config_keys(config['expected_missing_keys'], 'expected_missing_keys'),
         'Actual missing T0 keys differ from the explicitly frozen list')
    need(not missing or config['missing_policy'] == 'retain_fresh_clone',
         'Missing t0 values need explicit retain_fresh_clone authorization: ' + str(sorted(missing)))
    fallback = {}
    if missing:
        fallback = {key(row): row for row in validate_rows(
            fallback_rows, expected_keys=production, run=config['run'])}
    expected, provenance = [], []
    changed = 0
    for row_key in sorted(production):
        old = production[row_key]
        row = dict(old)
        use = supplied.get(row_key) if row_key in supplied else fallback[row_key]
        # Ignore uploaded dt0/extra/score columns intentionally. They are not authorized changes.
        row['t0'] = use['t0']
        for name in COLS:
            if name != 't0':
                need(row[name] == old[name], 'Unapproved time-offset column change: ' + name)
        if number(row['t0']) != number(old['t0']):
            changed += 1
        expected.append(row)
        provenance.append({'sector': row_key[0], 'layer': row_key[1], 'component': row_key[2],
                           'production_t0': old['t0'], 'applied_t0': row['t0'],
                           'source': 'uploaded' if row_key in supplied else 'frozen_fresh_clone'})
    return expected, {'rows': len(expected), 'supplied_rows': len(supplied),
                      'missing_rows': len(missing), 'missing_policy': config['missing_policy'],
                      'changed_t0_rows_vs_production': changed,
                      'non_t0_columns_preserved': True,
                      'missing_keys': [list(k) for k in sorted(missing)],
                      'row_provenance': provenance}
