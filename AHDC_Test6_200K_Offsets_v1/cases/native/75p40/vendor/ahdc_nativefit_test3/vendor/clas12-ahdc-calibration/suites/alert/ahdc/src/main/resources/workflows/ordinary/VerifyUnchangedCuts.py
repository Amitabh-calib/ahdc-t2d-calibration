#!/usr/bin/env python3
"""Verify ordinary-residual symmetry and preservation of every other cut.

Only the residual field and its derived distance are substituted in counts.py.
The run-context changes and six residual substitutions can be reversed to reconstruct the
archived selector exactly, as verified by its recorded SHA256. That reference
is executed only in a temporary verification fixture, never on production data.
Independent expected boundary outcomes and irrelevant-column mutations then
check the ordinary selector. No reconstruction, native fit, or database is used.
"""
import argparse
import csv
import gzip
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
COUNTS_SHA256 = '6ad33256ad2df05d10d5fd2f8a27e07ab6d7cc51db1d4c470c678f94b3d89f3e'
ARCHIVED_SELECTOR_SHA256 = '6dfe20aba1433d37870eaa3f438687123ab0c678ab369020fab47c30d7717ec0'
SOURCE_SUBSTITUTIONS = (
    ('"residualLR"', '"residual"'),
    ('"DLR"', '"distance"'),
    ('"doca - residualLR"', '"doca - residual"'),
    ('residual_LR_exact_zero_excluded=True', 'residual_exact_zero_excluded=True'),
    ('"EXACT_ZERO_RESIDUAL_LR"', '"EXACT_ZERO_RESIDUAL"'),
    ('"EXPORTED_DLR_MISMATCH"', '"EXPORTED_DISTANCE_MISMATCH"'),
)
GROUPS = ((1, 1), (2, 1), (2, 2), (3, 1), (3, 2), (4, 1), (4, 2), (5, 1))
HIT_FIELDS = [
    'source_record', 'run', 'event', 'timestamp', 'hitrow', 'hit_id', 'trackid',
    'superlayer', 'layer', 'wire', 'adc', 'time', 'doca', 'residual', 'distance',
]
TRACK_FIELDS = ['source_record', 'run', 'event', 'timestamp', 'kfrow', 'id', 'n_hits',
                'sum_adc', 'chi2', 'sum_residuals']
EVENT_FIELDS = ['source_record', 'run', 'event', 'timestamp', 'RUN_rows', 'hit_rows',
                'kftrack_rows', 'adc_rows', 'wf_rows']
EXPECTED_SELECTION = {
    'total_track_adc_min': 12500,
    'total_track_adc_comparison': '>=',
    'total_track_adc_field': 'AHDC::kftrack.sum_adc',
    'every_associated_hit_adc_threshold': 500,
    'every_associated_hit_adc_comparison': '>',
    'hit_adc_field': 'AHDC::hits.adc (calibrated)',
    'check_all_associated_hits_before_plotted_hit_cuts': True,
    'all_eight_distinct_layers_after_hit_cuts': True,
    'time_low_ns': 0,
    'time_high_exclusive_ns': 340,
    'residual_exact_zero_excluded': True,
    'distance': 'doca - residual',
    'require_exactly_one_hit_per_layer': False,
    'new_chi2_or_dEdx_cut': False,
    'invalid_and_nonfinite_rows_retained': True,
    'nonfinite_replacements': 0,
    'old_reference_used_hit_adc_comparison': '>=500 (references only)',
    'raw_ADC_threshold_adopted': False,
}


def require(ok, message):
    if not ok:
        raise AssertionError(message)


# Only metadata context/default interface changes are allowed for generalized studies.
# Reversing these exact substitutions recovers the archived selector byte for byte.
RUN_CONTEXT_SUBSTITUTIONS = (('*, verify_reference=True, windows=None, progress=None):', '*, verify_reference=True, windows=None, progress=None, expected_run=RUN):'), ('    Production uses the default six prefix windows. Smaller source counts and\n    custom windows support explicit local fixtures/replay checks only. Missing\n', '    Historical standalone defaults retain the completed-study prefix windows.\n    Controllers pass the immutable study run, source count and one full window. Missing\n'), ('    if source_records <= 0:\n', '    if type(expected_run) is not int or not 1 <= expected_run <= 2147483647:\n        raise CountAuditError("Expected run must be a positive signed 32-bit integer")\n    if source_records <= 0:\n'), ('"OTHER_RUN" if int(run_value) != RUN else "")', '"OTHER_RUN" if int(run_value) != expected_run else "")'), ('source_records=seen, windows=counts, selection=selection,', 'source_records=seen, expected_run=expected_run, windows=counts, selection=selection,'), ('metadata_rule="Only an unambiguous RUN row for run22522 permits', 'metadata_rule=f"Only an unambiguous RUN row for run{expected_run} permits'))

def restore_reference_run_context(source):
    for old,new in reversed(RUN_CONTEXT_SUBSTITUTIONS):
        require(source.count(new)==1, 'Unexpected run-context source change: '+new)
        source=source.replace(new,old)
    return source


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    require(spec is not None and spec.loader is not None, 'Cannot import ' + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_tsv(path):
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream, delimiter='\t'))


def write_tsv(path, fields, rows):
    with gzip.open(path, 'wt', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fields, delimiter='\t', extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def identity(row):
    return tuple(int(row[key]) for key in
                 ('source_record', 'hitrow', 'hit_id', 'trackid', 'superlayer', 'layer'))


def hit(group, *, adc=1600.0, time=100.0, residual=0.2, doca=2.0, trackid=1):
    return dict(superlayer=group[0], layer=group[1], wire=31, adc=adc, time=time,
                doca=doca, residual=residual, distance=doca-residual, trackid=trackid)


def track_hits(**kwargs):
    return [hit(group, **kwargs) for group in GROUPS]


def boundary_cases():
    """Expected row positions are explicit, not a second implementation of cuts."""
    cases = []

    def add(name, rows=None, accepted=tuple(range(8)), *, track_ids=(1,),
            run=22522, run_rows=1, expected_tracks=None):
        rows = track_hits() if rows is None else rows
        if expected_tracks is None:
            expected_tracks = tuple(sorted({rows[index]['trackid'] for index in accepted}))
        cases.append(dict(name=name, rows=rows, accepted=tuple(accepted),
                          track_ids=track_ids, run=run, run_rows=run_rows,
                          expected_tracks=expected_tracks))

    add('eight_layers_pass')
    rows = track_hits(); rows[0]['adc'] = 500.0
    add('calibrated_hit_adc_exactly_500_rejects_track', rows, ())
    rows = track_hits(adc=1800.0); rows[0]['adc'] = math.nextafter(500.0, math.inf)
    add('calibrated_hit_adc_immediately_above_500_passes', rows)
    add('stored_sum_adc_exactly_12500_passes', track_hits(adc=1562.5))
    rows = track_hits(adc=1562.5); rows[-1]['adc'] -= 0.001
    add('stored_sum_adc_below_12500_rejects_track', rows, ())
    for value, label in ((0.0, 'positive_zero'), (-0.0, 'negative_zero')):
        rows = track_hits(); rows[0] = hit(GROUPS[0], residual=value)
        add('ordinary_' + label + '_loses_required_layer', rows, ())
        rows = track_hits() + [hit(GROUPS[0], residual=value)]
        add('ordinary_' + label + '_extra_hit_excluded_but_track_passes', rows)
    for value, label in ((1e-15, 'tiny_positive'), (-1e-15, 'tiny_negative'),
                         (math.nextafter(0.0, math.inf), 'smallest_positive_subnormal'),
                         (math.nextafter(0.0, -math.inf), 'smallest_negative_subnormal')):
        rows = track_hits(); rows[0] = hit(GROUPS[0], residual=value)
        add('ordinary_' + label + '_nonzero_passes', rows)
    for value, label in ((float('nan'), 'nan'), (math.inf, 'positive_infinity'),
                         (-math.inf, 'negative_infinity')):
        rows = track_hits(); rows[0] = hit(GROUPS[0], residual=value)
        add('ordinary_' + label + '_loses_required_layer', rows, ())
        rows = track_hits() + [hit(GROUPS[0], residual=value)]
        add('ordinary_' + label + '_extra_hit_excluded_but_track_passes', rows)
    rows = track_hits(); rows[0]['residual'] = 'not-a-number'; rows[0]['distance'] = 'not-a-number'
    add('unparseable_ordinary_residual_loses_required_layer', rows, ())
    rows = track_hits(); rows[0]['time'] = 0.0
    add('time_zero_passes', rows)
    rows = track_hits(); rows[0]['time'] = math.nextafter(340.0, -math.inf)
    add('time_immediately_below_340_passes', rows)
    rows = track_hits(); rows[0]['time'] = 340.0
    add('time_exactly_340_loses_required_layer', rows, ())
    rows = track_hits(); rows[0]['time'] = -0.001
    add('negative_time_loses_required_layer', rows, ())
    for adc in (500.0, 499.0):
        rows = track_hits() + [hit(GROUPS[0], adc=adc, time=350.0)]
        add('extra_outside_time_hit_adc_' + str(int(adc)) + '_rejects_track', rows, ())
        rows = track_hits() + [hit(GROUPS[0], adc=adc, residual=0.0)]
        add('extra_zero_residual_hit_adc_' + str(int(adc)) + '_rejects_track', rows, ())
    rows = track_hits() + [hit(GROUPS[0], adc=501.0, time=350.0)]
    add('extra_unplotted_hit_adc_above_500_allowed', rows)
    rows = track_hits(); rows[-1] = hit(GROUPS[0])
    add('eight_hits_in_seven_distinct_layers_rejected', rows, ())
    add('extra_eligible_hit_allowed', track_hits() + [hit(GROUPS[0])], tuple(range(9)))
    rows = track_hits(); rows[0] = hit(GROUPS[0], residual=3.0)
    add('negative_ordinary_distance_allowed', rows)
    rows = track_hits(); rows[0] = hit(GROUPS[0], residual=2.0)
    add('zero_ordinary_distance_allowed_with_nonzero_residual', rows)
    add('unmatched_positive_track_id_excluded_without_affecting_other_track',
        track_hits() + [hit(GROUPS[0], trackid=999, adc=1.0)])
    add('unassociated_hit_excluded_without_affecting_other_track',
        track_hits() + [hit(GROUPS[0], trackid=-1, adc=1.0)])
    rows = track_hits(trackid=7) + track_hits(trackid=3)
    rows[8]['adc'] = 500.0
    add('track_join_uses_id_not_bank_row_or_hit_id', rows,
        track_ids=(3, 7), expected_tracks=(7,))
    add('reused_ids_in_prior_source_record_pass')
    rows = track_hits(); rows[0]['adc'] = 500.0
    add('reused_ids_in_next_source_record_fail_independently', rows, ())
    add('other_run_excluded', accepted=(), run=22523)
    add('missing_run_row_excluded', accepted=(), run='', run_rows=0)
    add('repeated_run_rows_excluded', accepted=(), run='', run_rows=2)
    rows = track_hits(); rows[0]['time'] = float('nan')
    add('nonfinite_time_loses_required_layer', rows, ())
    rows = track_hits(); rows[0] = hit(GROUPS[0], doca=float('nan'))
    add('nonfinite_doca_loses_required_layer', rows, ())
    rows = track_hits(); rows[0]['adc'] = float('nan')
    add('nonfinite_associated_adc_rejects_track', rows, ())
    rows = track_hits() + [hit((5, 2))]
    add('unknown_extra_layer_not_plotted', rows)
    return cases


def create_exports(directory, cases, *, reference=False, supplementary=None):
    directory.mkdir(parents=True)
    hits, tracks, events = [], [], []
    expected_hits, expected_tracks, case_counts = [], [], []
    for source, case in enumerate(cases):
        prefix = dict(source_record=source, run=case['run'], event=700,
                      timestamp=1700000000000)
        rows = []
        for hitrow, values in enumerate(case['rows']):
            row = dict(values, **prefix, hitrow=hitrow, hit_id=101+7*hitrow)
            if supplementary:
                row.update(supplementary)
            if reference:
                row['residualLR'] = row.pop('residual')
                row['DLR'] = row.pop('distance')
            rows.append(row)
            hits.append(row)
        for kfrow, trackid in enumerate(case['track_ids']):
            associated = [row for row in rows if row['trackid'] == trackid]
            tracks.append(dict(prefix, kfrow=kfrow, id=trackid,
                               n_hits=len(associated),
                               sum_adc=sum(row['adc'] for row in associated),
                               chi2=1.0, sum_residuals=0.25))
        events.append(dict(prefix, RUN_rows=case['run_rows'], hit_rows=len(rows),
                           kftrack_rows=len(case['track_ids']), adc_rows=0, wf_rows=0))
        expected_hits.extend(identity(rows[index]) for index in case['accepted'])
        expected_tracks.extend((source, trackid) for trackid in case['expected_tracks'])
        case_counts.append(dict(name=case['name'], source_record=source,
                                expected_selected_hits=len(case['accepted']),
                                expected_selected_tracks=len(case['expected_tracks'])))
    field_map = {'residual': 'residualLR', 'distance': 'DLR'} if reference else {}
    fields = [field_map.get(name, name) for name in HIT_FIELDS]
    fields.extend(list(supplementary or {}))
    write_tsv(directory / 'Hits.tsv.gz', fields, hits)
    write_tsv(directory / 'Tracks.tsv.gz', TRACK_FIELDS, tracks)
    write_tsv(directory / 'Events.tsv.gz', EVENT_FIELDS, events)
    return expected_hits, expected_tracks, case_counts


def run_selection(selector, directory, cases, *, reference=False, supplementary=None):
    export = directory / 'Export'
    expected_hits, expected_tracks, case_counts = create_exports(
        export, cases, reference=reference, supplementary=supplementary)
    analysis = directory / 'Analysis'
    report = selector.audit(export / 'Hits.tsv.gz', export / 'Tracks.tsv.gz',
                            export / 'Events.tsv.gz', analysis,
                            source_records=len(cases), verify_reference=False,
                            windows=(len(cases),), progress=lambda message: None)
    require(report['accounting_pass'] is True, 'Synthetic row accounting failed')
    selected_hits = read_tsv(analysis / 'selected_hits.tsv.gz')
    selected_tracks = read_tsv(analysis / 'selected_tracks.tsv.gz')
    observed_hits = [identity(row) for row in selected_hits]
    observed_tracks = [(int(row['source_record']), int(row['id'])) for row in selected_tracks]
    require(sorted(observed_hits) == sorted(expected_hits),
            'Selected hit identities differ from explicit boundary expectations: ' + str(directory))
    require(sorted(observed_tracks) == sorted(expected_tracks),
            'Selected track identities differ from explicit boundary expectations: ' + str(directory))
    selection = json.loads((analysis / 'Selection.json').read_text())
    expected_selection = dict(EXPECTED_SELECTION)
    if reference:
        expected_selection['residual_LR_exact_zero_excluded'] = expected_selection.pop('residual_exact_zero_excluded')
        expected_selection['distance'] = 'doca - residualLR'
    require(selection == expected_selection, 'Selection metadata differs from explicit contract')
    return dict(analysis=analysis, export=export, selected_hits=selected_hits,
                selected_tracks=selected_tracks, cases=case_counts, report=report)


def selected_hashes(analysis):
    return {name: sha256(analysis / name) for name in
            ('selected_hits.tsv.gz', 'selected_tracks.tsv.gz',
             'selected_hit_indices.tsv.gz', 'selected_track_associated_hits.tsv.gz')}


def verify_distance_audit(module, selection, directory, selector):
    analysis = selection['analysis']
    before = selected_hashes(analysis)
    before_counts = json.loads((analysis / 'Counts.json').read_text())
    receipt = module.audit_selected(analysis)
    require(before == selected_hashes(analysis), 'Distance audit changed selected-row bytes')
    require(receipt['status'] == 'DISTANCE_AUDIT_PASS', 'Distance audit failed on valid ordinary-selected rows')
    require(receipt['ordinary_residual_exact_zeros_in_selected_input'] == 0,
            'An ordinary zero reached selected input')
    updated = json.loads((analysis / 'Selection.json').read_text())
    require(updated['selection_validation_distance'] == 'doca - residual', 'Distance descriptions disagree')
    require(updated['fit_residual_field'] == 'AHDC::hits.residual', 'Wrong native residual field')
    for key, expected in EXPECTED_SELECTION.items():
        require(updated.get(key) == expected, 'Distance audit changed cut metadata: ' + key)
    after_counts = json.loads((analysis / 'Counts.json').read_text())
    for key, expected in before_counts.items():
        if key != 'selection':
            require(after_counts.get(key) == expected, 'Distance audit changed count/accounting data: ' + key)
    require(after_counts['selection'] == updated, 'Counts and selection metadata disagree')
    require(module.audit_selected(analysis)['status'] == 'DISTANCE_AUDIT_PASS', 'Audit is not repeatable')

    # Ordinary NaNs and zeros are excluded in counts.py, as in the corresponding
    # archived-field cases. Deliberate damage AFTER selection must stop, not filter.
    faults = []
    for name, value in (('zero', 0.0), ('negative_zero', -0.0), ('nan', float('nan')),
                        ('positive_infinity', math.inf), ('negative_infinity', -math.inf)):
        cases = [dict(name='initially_valid', rows=track_hits(), accepted=tuple(range(8)),
                      track_ids=(1,), run=22522, run_rows=1, expected_tracks=(1,))]
        fixture = run_selection(selector, directory / ('post_selection_' + name), cases)
        bad_analysis = fixture['analysis']
        damaged = fixture['selected_hits']
        damaged[0]['residual'] = value
        damaged[0]['distance'] = 2.0-value
        write_tsv(bad_analysis / 'selected_hits.tsv.gz', HIT_FIELDS, damaged)
        before = selected_hashes(bad_analysis)
        try:
            module.audit_selected(bad_analysis)
        except ValueError:
            pass
        else:
            raise AssertionError('Post-selection corruption did not stop the stage: ' + name)
        require(before == selected_hashes(bad_analysis), 'Failed audit changed selected-row bytes')
        failed = json.loads((bad_analysis / 'DistanceAudit.json').read_text())
        require(failed['status'] == 'DISTANCE_AUDIT_FAILED' and failed['invalid_selected_rows'] == 1,
                'Missing post-selection corruption evidence')
        faults.append(name)
    return dict(valid_audit_passed=True, selected_row_bytes_unchanged=True,
                ordinary_zero_and_nonfinite_excluded_by_selector=True,
                corrupted_selected_input_failures=faults,
                failed_audit_preserved_selected_row_bytes=True)


def verify_accounting_failures(selector, directory):
    cases = [dict(name='initially_valid', rows=track_hits(), accepted=tuple(range(8)),
                  track_ids=(1,), run=22522, run_rows=1, expected_tracks=(1,))]
    results = []
    for fault in ('native_n_hits', 'native_sum_adc', 'exported_distance'):
        export = directory / fault / 'Export'
        create_exports(export, cases)
        if fault == 'exported_distance':
            source = read_tsv(export / 'Hits.tsv.gz'); source[0]['distance'] = '999.0'
            write_tsv(export / 'Hits.tsv.gz', HIT_FIELDS, source)
        else:
            source = read_tsv(export / 'Tracks.tsv.gz')
            source[0]['n_hits' if fault == 'native_n_hits' else 'sum_adc'] = '12345'
            write_tsv(export / 'Tracks.tsv.gz', TRACK_FIELDS, source)
        out = directory / fault / 'Analysis'
        try:
            selector.audit(export / 'Hits.tsv.gz', export / 'Tracks.tsv.gz', export / 'Events.tsv.gz',
                           out, source_records=1, verify_reference=False, windows=(1,), progress=lambda _: None)
        except selector.CountAuditError:
            pass
        else:
            raise AssertionError('Accounting fault was not rejected: ' + fault)
        report = json.loads((out / 'Counts.json').read_text())
        require(report['accounting_pass'] is False, 'Accounting failure report is missing')
        results.append(fault)
    return results


def verify(*, selection_only=False):
    selector_path = HERE / 'counts.py'
    actual = sha256(selector_path)
    require(actual == COUNTS_SHA256, 'counts.py differs from the verified ordinary-residual selector')
    ordinary_source = restore_reference_run_context(selector_path.read_text())
    reference_source = ordinary_source
    for old, new in reversed(SOURCE_SUBSTITUTIONS):
        require(new in reference_source, 'Missing documented source substitution: ' + new)
        reference_source = reference_source.replace(new, old)
    reconstructed_hash = hashlib.sha256(reference_source.encode()).hexdigest()
    require(reconstructed_hash == ARCHIVED_SELECTOR_SHA256,
            'Changes to counts.py extend beyond the six documented ordinary-residual substitutions')
    replay_source = reference_source
    for old, new in SOURCE_SUBSTITUTIONS:
        replay_source = replay_source.replace(old, new)
    require(replay_source == ordinary_source, 'Source substitution is not exactly reversible')
    selector = load_module('ordinary_nativefit_counts', selector_path)
    require(selector.GROUPS == GROUPS and selector.TOTAL_ADC == 12500
            and selector.HIT_ADC == 500 and selector.RUN == 22522, 'Selection constants differ')
    cases = boundary_cases()
    with tempfile.TemporaryDirectory(prefix='ahdc_symmetric_cuts_') as temporary:
        directory = Path(temporary)
        reference_path = directory / 'ArchivedSelectorForVerificationOnly.py'
        reference_path.write_text(reference_source)
        reference_selector = load_module('archived_selector_for_verification_only', reference_path)
        ordinary = run_selection(selector, directory / 'ordinary_no_lr_columns', cases)
        reference = run_selection(reference_selector, directory / 'relabelled_reference', cases, reference=True)
        require([identity(row) for row in ordinary['selected_hits']] == [identity(row) for row in reference['selected_hits']],
                'Ordinary and relabelled archived selections differ')
        for current, archived in zip(ordinary['selected_hits'], reference['selected_hits']):
            renamed = dict(archived)
            renamed['residual'] = renamed.pop('residualLR')
            renamed['distance'] = renamed.pop('DLR')
            require(current == renamed, 'A selected value differs after symmetric relabelling')
        require(ordinary['selected_tracks'] == reference['selected_tracks'], 'Track rows differ after relabelling')
        require(ordinary['report']['windows'] == reference['report']['windows'], 'Count windows differ after relabelling')
        variants = [
            ('all_zero', {'residualLR': 0.0, 'residual_LR': 0.0, 'DLR': 0.0}),
            ('all_nonfinite', {'residualLR': float('nan'), 'residual_LR': math.inf, 'DLR': -math.inf}),
            ('unparseable', {'residualLR': 'not-a-number', 'residual_LR': 'missing', 'DLR': 'wrong'}),
            ('opposite_and_inconsistent', {'residualLR': -17.0, 'residual_LR': 29.0, 'DLR': 999.0}),
        ]
        invariance = []
        for name, supplementary in variants:
            result = run_selection(selector, directory / ('irrelevant_' + name), cases, supplementary=supplementary)
            require([identity(row) for row in result['selected_hits']] == [identity(row) for row in ordinary['selected_hits']],
                    'Irrelevant archived residual columns changed selected hits: ' + name)
            require(result['selected_tracks'] == ordinary['selected_tracks'], 'Irrelevant columns changed tracks: ' + name)
            require(result['report']['row_counts'] == ordinary['report']['row_counts'], 'Irrelevant columns changed accounting: ' + name)
            for current, appended in zip(ordinary['selected_hits'], result['selected_hits']):
                require(all(appended[key] == current[key] for key in HIT_FIELDS), 'Irrelevant columns changed selected values')
            invariance.append(name)
        accounting_failures = verify_accounting_failures(selector, directory / 'accounting')
        audit_result = None
        if not selection_only:
            module = load_module('ordinary_distance_verification', HERE / 'DistanceAudit.py')
            audit_result = verify_distance_audit(module, ordinary, directory, selector)
            for name, supplementary in variants:
                audited = run_selection(selector, directory / ('audited_irrelevant_' + name), cases,
                                        supplementary=supplementary)
                require(module.audit_selected(audited['analysis'])['status'] == 'DISTANCE_AUDIT_PASS',
                        'Distance audit depended on irrelevant columns: ' + name)
        return dict(status='SELECTION_ONLY_PASS' if selection_only else 'SYMMETRIC_CUTS_PASS',
                    counts_sha256=actual, archived_selector_sha256=reconstructed_hash,
                    only_documented_residual_substitutions_after_run_context_restore=True,
                    run_context_substitutions_verified=True,
                    substitutions=[dict(archived=a, ordinary=b) for a,b in SOURCE_SUBSTITUTIONS],
                    source='explicit synthetic event/track/hit boundary fixtures',
                    detector_data_used=False, native_fits_run=False, reconstruction_run=False,
                    boundary_cases=len(cases), selected_hits=len(ordinary['selected_hits']),
                    selected_tracks=len(ordinary['selected_tracks']),
                    exact_archived_symmetry_under_field_relabeling=True,
                    no_lr_columns_required=True,
                    irrelevant_lr_columns_do_not_change_selection_or_audit=invariance,
                    accounting_failures_detected=accounting_failures,
                    cases=ordinary['cases'], distance_audit=audit_result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test', action='store_true', help='Run the complete verification')
    parser.add_argument('--selection-only', action='store_true', help='Verify selector only, without distance-audit checks')
    parser.add_argument('--report', type=Path, help='Optional JSON report path')
    args = parser.parse_args()
    report = verify(selection_only=args.selection_only)
    text = json.dumps(report, indent=2, allow_nan=False) + '\n'
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding='utf-8')
    print(text, end='')


if __name__ == '__main__':
    main()
