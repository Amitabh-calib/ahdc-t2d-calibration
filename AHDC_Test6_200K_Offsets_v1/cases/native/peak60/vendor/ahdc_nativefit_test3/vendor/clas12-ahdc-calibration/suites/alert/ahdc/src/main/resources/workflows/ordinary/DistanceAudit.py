#!/usr/bin/env python3
"""Validate ordinary residuals after the ordinary-residual selection.

Selection is performed by counts.py. This audit never selects, removes,
reorders, or rewrites hit/track rows. A selected row that violates the ordinary
residual contract stops the complete stage and is preserved in issue evidence.
"""
import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

DISTANCE = 'doca - residual'
SELECTION_DISTANCE = DISTANCE
RESIDUAL_FIELD = 'AHDC::hits.residual'
COUNTS_SHA256 = '6ad33256ad2df05d10d5fd2f8a27e07ab6d7cc51db1d4c470c678f94b3d89f3e'


def sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp.' + str(os.getpid()))
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def rows(path):
    with gzip.open(path, 'rt', newline='') as stream:
        yield from csv.DictReader(stream, delimiter='\t')


def audit_selected(analysis_dir):
    actual_selection_hash = sha(Path(__file__).resolve().parent / 'counts.py')
    if actual_selection_hash != COUNTS_SHA256:
        raise ValueError('The selection program differs from the verified ordinary-residual selector')
    directory = Path(analysis_dir)
    hits = directory / 'selected_hits.tsv.gz'
    tracks = directory / 'selected_tracks.tsv.gz'
    selection_path = directory / 'Selection.json'
    counts_path = directory / 'Counts.json'
    report_path = directory / 'DistanceAudit.json'
    issues_path = directory / 'OrdinaryResidualIssues.tsv'
    selection = read_json(selection_path)
    counts = read_json(counts_path)
    if counts.get('complete') is not True or counts.get('accounting_pass') is not True:
        raise ValueError('The ordinary-residual selection/accounting audit must pass first')
    if selection.get('distance') != DISTANCE or selection.get('residual_exact_zero_excluded') is not True:
        raise ValueError('The ordinary-residual selection definition is missing or different')
    if selection.get('selection_validation_distance', DISTANCE) != DISTANCE:
        raise ValueError('Selection and fit-distance definitions differ')
    if selection.get('fit_residual_field', RESIDUAL_FIELD) != RESIDUAL_FIELD:
        raise ValueError('Selection names a different native residual field')
    if counts.get('selection') != selection:
        raise ValueError('Counts.json and Selection.json disagree')

    before_hits, before_tracks = sha(hits), sha(tracks)
    number_rows = number_tracks = failed_rows = issue_count = 0
    zeros = negative_distances = 0
    minimum = maximum = None
    required = {'source_record', 'hitrow', 'hit_id', 'trackid', 'doca', 'residual', 'distance'}
    issue_fields = ['source_record', 'hitrow', 'hit_id', 'trackid', 'reason', 'doca', 'residual', 'distance']
    with issues_path.open('w', newline='') as issue_stream:
        issue_writer = csv.DictWriter(issue_stream, fieldnames=issue_fields, delimiter='\t',
                                      lineterminator='\n', extrasaction='ignore')
        issue_writer.writeheader()
        with gzip.open(hits, 'rt', newline='') as hit_stream:
            reader = csv.DictReader(hit_stream, delimiter='\t')
            missing = sorted(required - set(reader.fieldnames or []))
            if missing:
                issue_writer.writerow({'reason': 'MISSING_COLUMNS:' + ','.join(missing)})
                issue_count += 1
            for row in reader:
                number_rows += 1
                reasons = []
                values = {}
                for field in ('doca', 'residual', 'distance'):
                    try:
                        value = float(row[field])
                        values[field] = value
                        if not math.isfinite(value):
                            reasons.append('NONFINITE_' + field)
                    except (ValueError, TypeError, KeyError):
                        reasons.append('MISSING_OR_UNPARSEABLE_' + field)
                if not reasons:
                    if values['residual'] == 0.0:
                        zeros += 1
                        reasons.append('EXACT_ZERO_RESIDUAL_REACHED_SELECTED_INPUT')
                    actual = values['doca'] - values['residual']
                    if not math.isfinite(actual):
                        reasons.append('NONFINITE_DOCA_MINUS_RESIDUAL')
                    elif not math.isclose(actual, values['distance'], rel_tol=1e-12, abs_tol=1e-12):
                        reasons.append('EXPORTED_DISTANCE_MISMATCH')
                    if not reasons:
                        negative_distances += actual < 0.0
                        minimum = actual if minimum is None else min(minimum, actual)
                        maximum = actual if maximum is None else max(maximum, actual)
                if reasons:
                    failed_rows += 1
                    issue_count += 1
                    issue_writer.writerow(dict(row, reason=';'.join(reasons)))
        number_tracks = sum(1 for _ in rows(tracks))

    windows = counts.get('windows', [])
    expected_rows = windows[0].get('selected_hits') if len(windows) == 1 else None
    expected_tracks = windows[0].get('selected_tracks') if len(windows) == 1 else None
    count_match = number_rows == expected_rows and number_tracks == expected_tracks
    unchanged = before_hits == sha(hits) and before_tracks == sha(tracks)
    passed = issue_count == 0 and count_match and unchanged
    report = {
        'status': 'DISTANCE_AUDIT_PASS' if passed else 'DISTANCE_AUDIT_FAILED',
        'distance': DISTANCE,
        'ordinary_residual_field': RESIDUAL_FIELD,
        'fit_residual_field': RESIDUAL_FIELD,
        'residual_exact_zero_excluded': True,
        'selection_validation_distance': DISTANCE,
        'selection_program_sha256': actual_selection_hash,
        'selection_completed_before_this_audit': True,
        'selected_rows': number_rows,
        'selected_tracks': number_tracks,
        'expected_selected_rows': expected_rows,
        'expected_selected_tracks': expected_tracks,
        'selected_counts_match': count_match,
        'selected_data_files_unchanged': unchanged,
        'selected_hits_sha256': before_hits,
        'selected_tracks_sha256': before_tracks,
        'invalid_selected_rows': failed_rows,
        'issue_count': issue_count,
        'issues_file': issues_path.name,
        'ordinary_residual_exact_zeros_in_selected_input': zeros,
        'negative_fit_distances_retained': negative_distances,
        'minimum_distance_mm': minimum,
        'maximum_distance_mm': maximum,
        'additional_selection_in_audit': False,
        'rows_removed': 0,
        'nonfinite_replacements': 0,
        'failure_behavior': 'Stop the entire stage, retain every selected row and issue evidence.'
    }
    if not passed:
        write_json(report_path, report)
        raise ValueError('Ordinary residual input audit failed; no selected rows were removed. See ' + str(report_path))

    # Add descriptive metadata only. Selection has already used this same
    # ordinary residual for its exact-zero, finite-value and distance checks.
    try:
        enriched = dict(selection)
        enriched.update(selection_validation_distance=DISTANCE,
                        fit_residual_field=RESIDUAL_FIELD,
                        fit_distance_validation='DistanceAudit.json; stop the stage on invalid selected input')
        counts['selection'] = enriched
        counts['fit_distance_audit'] = report_path.name
        write_json(selection_path, enriched)
        write_json(counts_path, counts)
    except Exception as error:
        report.update(status='DISTANCE_AUDIT_FAILED', metadata_error=str(error))
        write_json(report_path, report)
        raise
    # The PASS receipt is the final write, after descriptive metadata is ready.
    # Seal all exported analysis evidence, including unplotted associated hits.
    report['completed_analysis_files_sha256'] = {
        str(path.relative_to(directory)): sha(path) for path in sorted(directory.rglob('*'))
        if path.is_file() and path != report_path and '__pycache__' not in path.parts}
    write_json(report_path, report)
    return report


def self_test():
    with tempfile.TemporaryDirectory(prefix='ahdc_ordinary_distance_') as temporary:
        directory = Path(temporary)
        header = ['source_record', 'hitrow', 'hit_id', 'trackid', 'doca', 'residual', 'distance']
        source = [dict(zip(header, [0, index, 20 + index, 3, 1.0, residual, 1.0 - residual]))
                  for index, residual in enumerate((-0.5, 0.5, 1e-15, 2.0))]

        def write_hits(data):
            with gzip.open(directory / 'selected_hits.tsv.gz', 'wt', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=header, delimiter='\t', lineterminator='\n')
                writer.writeheader()
                writer.writerows(data)

        write_hits(source)
        with gzip.open(directory / 'selected_tracks.tsv.gz', 'wt', newline='') as stream:
            stream.write('source_record\tid\n0\t3\n')
        selection = {'distance': DISTANCE, 'residual_exact_zero_excluded': True}
        write_json(directory / 'Selection.json', selection)
        write_json(directory / 'Counts.json', {'complete': True, 'accounting_pass': True,
                   'selection': selection, 'windows': [{'selected_hits': 4, 'selected_tracks': 1}]})
        before = sha(directory / 'selected_hits.tsv.gz')
        report = audit_selected(directory)
        assert report['ordinary_residual_exact_zeros_in_selected_input'] == 0
        assert report['negative_fit_distances_retained'] == 1
        assert before == sha(directory / 'selected_hits.tsv.gz')
        assert audit_selected(directory)['status'] == 'DISTANCE_AUDIT_PASS'
        for value in (0.0, -0.0, float('nan'), float('inf'), -float('inf')):
            damaged = [dict(row) for row in source]
            damaged[0]['residual'] = value
            damaged[0]['distance'] = 1.0 - value
            write_hits(damaged)
            before = sha(directory / 'selected_hits.tsv.gz')
            try:
                audit_selected(directory)
            except ValueError:
                report = read_json(directory / 'DistanceAudit.json')
                assert report['status'] == 'DISTANCE_AUDIT_FAILED' and report['invalid_selected_rows'] == 1
                assert report['rows_removed'] == 0 and report['selected_rows'] == 4
                assert before == sha(directory / 'selected_hits.tsv.gz')
            else:
                raise AssertionError('Corrupted selected ordinary residual must stop the entire stage')
    print('DISTANCE SELF TEST PASS: ordinary subtraction, finite nonzero residuals, negative-distance retention, '
          'unchanged selected rows, and whole-stage failure on corrupted selected input.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('analysis_dir', nargs='?')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    elif args.analysis_dir:
        print(json.dumps(audit_selected(args.analysis_dir), indent=2))
    else:
        parser.error('Use --self-test or provide analysis_dir')


if __name__ == '__main__':
    main()
