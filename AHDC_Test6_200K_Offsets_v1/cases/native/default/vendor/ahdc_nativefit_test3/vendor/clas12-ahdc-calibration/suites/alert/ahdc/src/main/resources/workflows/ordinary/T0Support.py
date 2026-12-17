#!/usr/bin/env python3
"""Validate default AHDC offsets against a read-only, keyed reference.

Production CCDB supplies every column on every wire. A mismatch stops the
study before any candidate calibration is written.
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
    if run == 22522:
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


def _config_keys(value, name):
    need(isinstance(value, list), name + ' must explicitly list detector keys')
    result = []
    for row in value:
        need(isinstance(row, list) and len(row) == 3
             and all(type(x) is int for x in row), 'Invalid key in ' + name)
        result.append(tuple(row))
    need(len(result) == len(set(result)), 'Duplicate configured key in ' + name)
    return set(result)


def _validate_config(config, expected_run):
    required = {'schema_version', 'run', 'table', 'input_file', 'input_sha256',
                'expected_input_rows', 'expected_input_keys', 'expected_missing_keys',
                'missing_policy'}
    need(isinstance(config, dict) and set(config) == required,
         'Unexpected default T0 configuration fields')
    need(type(config['schema_version']) is int and config['schema_version'] == 1
         and type(config['run']) is int and config['run'] == expected_run == 22522,
         'Default T0 configuration run/schema mismatch')
    need(config['table'] == TABLE, 'Default T0 reference targets another CCDB table')
    need(config['input_file'] == 'T0_Input.txt', 'Unexpected default T0 reference filename')
    need(config['missing_policy'] == 'production_ccdb' and config['expected_missing_keys'] == [],
         'The entire production_ccdb payload is required')
    need(type(config['expected_input_rows']) is int and config['expected_input_rows'] == 576,
         'Expected exactly 576 reference rows')
    keys = _config_keys(config['expected_input_keys'], 'expected_input_keys')
    need(keys == {(1, layer, wire) for layer, count in RUN22522_COUNTS.items()
                  for wire in range(1, count + 1)}, 'Incorrect 576-wire keys in default T0 configuration')
    return keys


def load_bundle(directory, expected_run):
    directory = Path(directory).resolve()
    config_path = directory / 'T0_Config.json'
    need(config_path.is_file() and not config_path.is_symlink(), 'Missing or linked T0_Config.json')
    config = json.loads(config_path.read_text())
    keys = _validate_config(config, expected_run)
    path = directory / config['input_file']
    need(path.is_file() and not path.is_symlink(), 'Missing or linked default T0 reference')
    digest = sha256(path)
    need(digest == config['input_sha256'], 'Default T0 reference bytes changed')
    rows = read_tsv(path, expected_keys=keys, run=expected_run)
    return {'config': config, 'config_sha256': sha256(config_path),
            'input_path': str(path), 'input_sha256': digest, 'rows': rows}


def context(bundle):
    return {'t0_input_sha256': bundle['input_sha256'],
            't0_config_sha256': bundle['config_sha256']}


def compare(expected, actual, label='Time-offset readback'):
    a = {key(row): row for row in validate_rows(expected)}
    b = {key(row): row for row in validate_rows(actual, expected_keys=a)}
    for row_key in a:
        for name in COLS:
            need(number(a[row_key][name]) == number(b[row_key][name]),
                 f'{label} differs at {row_key}, {name}: '
                 f'{a[row_key][name]} vs {b[row_key][name]}')


def production_payload(production_rows, reference_rows, config, t2d_keys):
    """Check all 576 keyed rows and return the CCDB values, including their formatting."""
    keys = _validate_config(config, 22522)
    need(set(t2d_keys) == keys, 'The T2D table differs from the 576-wire keys')
    production = validate_rows(production_rows, expected_keys=keys, run=22522)
    reference = validate_rows(reference_rows, expected_keys=keys, run=22522)
    compare(reference, production, 'Production CCDB vs default time-offset reference')
    provenance = []
    for row in production:
        sector, layer, component = key(row)
        provenance.append({'sector': sector, 'layer': layer, 'component': component,
                           'production_t0': row['t0'], 'applied_t0': row['t0'],
                           'source': 'production_ccdb'})
    return production, {'rows': len(production), 'supplied_rows': 0,
                        'missing_rows': 0, 'missing_policy': 'production_ccdb',
                        'changed_t0_rows_vs_production': 0, 'missing_keys': [],
                        'non_t0_columns_preserved': True, 'reference_rows': len(reference),
                        'reference_verified': True, 'row_provenance': provenance}
