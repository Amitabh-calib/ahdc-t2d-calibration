"""Read-only/pure and mocked-CLI checks for t0 payload handling.

These tests do not claim to exercise live CCDB or a farm reconstruction.
"""
import copy
import csv
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / 'vendor/ahdc_nativefit_test3/vendor/clas12-ahdc-calibration/'
            'suites/alert/ahdc/src/main/resources/workflows/ordinary')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


T0 = load('tested_t0_support', WORKFLOW / 'T0Support.py')
KEYS = {(1, layer, wire) for layer, count in T0.RUN22522_COUNTS.items()
        for wire in range(1, count + 1)}


def rows(base):
    return [dict(zip(T0.COLS, map(str, (*k, base + i / 1000, 2, 3, 4, 5))))
            for i, k in enumerate(sorted(KEYS))]


def config(reference):
    return {'schema_version': 1, 'run': 22522, 'table': T0.TABLE,
            'input_file': 'T0_Input.txt', 'input_sha256': '',
            'expected_input_rows': len(reference),
            'expected_input_keys': [list(T0.key(row)) for row in reference],
            'expected_missing_keys': [], 'missing_policy': 'production_ccdb'}


def fixture_bundle(directory):
    reference = rows(100)
    for row in reference:
        row['t0'] = format(float(row['t0']), '.6f')
    path = directory / 'T0_Input.txt'
    T0.write_tsv(path, reference)
    cfg = config(reference)
    cfg['input_sha256'] = T0.sha256(path)
    (directory / 'T0_Config.json').write_text(json.dumps(cfg))
    return T0.load_bundle(directory, 22522)


class T0SupportTests(unittest.TestCase):
    def setUp(self):
        self.production = rows(100)
        self.reference = rows(100)
        self.cfg = config(self.reference)

    def test_load_binds_exact_bytes_and_detector_keys(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            bundle = fixture_bundle(folder)
            self.assertEqual(len(bundle['rows']), 576)
            with self.assertRaisesRegex(RuntimeError, 'run/schema'):
                T0.load_bundle(folder, 22523)
            with (folder / 'T0_Input.txt').open('a') as stream:
                stream.write(chr(10))
            with self.assertRaisesRegex(RuntimeError, 'bytes changed'):
                T0.load_bundle(folder, 22522)

    def test_returned_rows_come_from_database_and_match_every_field_by_key(self):
        self.reference[0]['t0'] = '100.0000000'
        actual, audit = T0.production_payload(self.production[::-1], self.reference, self.cfg, KEYS)
        self.assertEqual(actual, self.production)
        self.assertEqual((audit['rows'], audit['supplied_rows'], audit['missing_rows']), (576, 0, 0))
        self.assertEqual(audit['changed_t0_rows_vs_production'], 0)
        self.assertEqual(len(audit['row_provenance']), 576)
        self.assertTrue(all(r['source'] == 'production_ccdb' and r['applied_t0'] == r['production_t0']
                            for r in audit['row_provenance']))

    def test_any_production_payload_difference_is_rejected(self):
        for field in T0.COLS[3:]:
            with self.subTest(field=field):
                bad = copy.deepcopy(self.production)
                bad[0][field] = str(T0.number(bad[0][field]) + T0.number('1e-12'))
                with self.assertRaisesRegex(RuntimeError, field):
                    T0.production_payload(bad, self.reference, self.cfg, KEYS)

    def test_missing_or_extra_wire_or_policy_override_is_rejected(self):
        for candidate in [self.reference[:-1], self.reference + [dict(self.reference[0], component='222')]]:
            with self.assertRaisesRegex(RuntimeError, 'coverage'):
                T0.production_payload(self.production, candidate, self.cfg, KEYS)
            with self.assertRaisesRegex(RuntimeError, 'coverage'):
                T0.production_payload(candidate, self.reference, self.cfg, KEYS)
        for policy in [dict(self.cfg, expected_missing_keys=[[1,11,1]]),
                       dict(self.cfg, missing_policy='override'),
                       dict(self.cfg, expected_input_rows=571)]:
            with self.assertRaises(RuntimeError):
                T0.production_payload(self.production, self.reference, policy, KEYS)

    def test_duplicate_rows_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'Duplicate'):
            T0.validate_rows(self.reference + [self.reference[0]])

    def test_nonfinite_and_fractional_keys_rejected(self):
        bad = copy.deepcopy(self.reference)
        bad[0]['t0'] = 'NaN'
        with self.assertRaisesRegex(RuntimeError, 'Nonfinite'):
            T0.validate_rows(bad)
        bad = copy.deepcopy(self.reference)
        bad[0]['component'] = '1.5'
        with self.assertRaisesRegex(RuntimeError, 'Noninteger'):
            T0.validate_rows(bad)

    def test_native_header_and_field_count_must_match(self):
        with self.assertRaisesRegex(RuntimeError, 'header'):
            T0.parse_text('#& sector layer component t0 dt0 extra1 chi2ndf extra2\n')
        with self.assertRaisesRegex(RuntimeError, 'eight fields'):
            T0.parse_text('1 11 1 170 0 0 0\n')

    def test_actual_native_geometry_is_checked_not_only_row_count(self):
        altered = copy.deepcopy(self.production)
        altered[0]['component'] = '0'
        altered_keys = {T0.key(r) for r in altered}
        with self.assertRaisesRegex(RuntimeError, '576-wire keys'):
            T0.validate_rows(altered, expected_keys=altered_keys, run=22522)

    def test_unapproved_readback_field_change_rejected(self):
        expected, _ = T0.production_payload(self.production, self.reference, self.cfg, KEYS)
        actual = copy.deepcopy(expected)
        actual[0]['dt0'] = '0'
        with self.assertRaisesRegex(RuntimeError, 'dt0'):
            T0.compare(expected, actual)

    def test_readback_accepts_numeric_formatting_only(self):
        altered = copy.deepcopy(self.production)
        altered[0]['t0'] = '1.0000000000000000E+2'
        T0.compare(self.production, altered)


class MockedCCDBWorkflowTests(unittest.TestCase):
    """Model payload selection/writes through the existing ccdb_run boundary."""
    def test_no_offset_assignment_if_production_is_current(self):
        self._exercise(changed=False)

    def test_private_preservation_if_latest_offsets_differ(self):
        self._exercise(changed=True)

    def test_mismatched_production_stops_before_candidate_copy(self):
        self._exercise(changed=False, mismatch=True)

    def _exercise(self, changed, mismatch=False):
        cc = load('tested_calibration_ccdb', WORKFLOW / 'CalibrationCCDB.py')
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            code = base / 'Code'; code.mkdir()
            fixture_bundle(code)
            source = base / 'Fresh.sqlite'
            t2d = []
            for k in sorted(KEYS):
                row = dict.fromkeys(cc.COLS, '0')
                row.update(dict(zip(cc.COLS[:3], map(str, k))))
                row['t2_width'] = '40'
                t2d.append([row[c] for c in cc.COLS])
            production = {cc.TABLE: t2d,
                          T0.TABLE: [[r[c] for c in T0.COLS] for r in rows(100)]}
            for path in cc.OTHER_AHDC_TABLES:
                if path != T0.TABLE:
                    production[path] = [[str(v) for v in (*k, 1, 2)] for k in sorted(KEYS)]
            if mismatch:
                production[T0.TABLE][0][3] = '99.25'
            current = copy.deepcopy(production)
            if changed:
                current[T0.TABLE] = [[r[c] for c in T0.COLS] for r in rows(300)]
            changed_other = '/calibration/alert/ahdc/raw_hit_cuts'
            current[changed_other][0][3] = '999'
            source.write_text(json.dumps({'production': production, 'current': current}))
            source_sha = cc.sha256(source)
            calls = []

            def fake_cli(db, args, logfile, *, can_fail=False):
                calls.append((Path(db), list(args)))
                state = json.loads(Path(db).read_text())
                if args[0] == 'user':
                    text = 'amitabh was created.'
                elif args[0] == 'dump':
                    table, run, variation, moment = args[-1].split(':', 3)
                    self.assertEqual((int(run), variation), (22522, cc.VAR))
                    payload = state['production' if moment == cc.PRODUCTION_TIME else 'current'][table]
                    text = '\n'.join(' '.join(row) for row in payload) + '\n'
                elif args[0] == 'add':
                    self.assertNotEqual(Path(db), source)
                    self.assertEqual(args[2:6], ['-v', 'rgl_spring2025', '-r', '22522-22522'])
                    if args[1] == T0.TABLE:
                        self.assertEqual(Path(args[-1]).name, 'Preserve_Production_time_offsets.txt')
                    payload = [line.split() for line in Path(args[-1]).read_text().splitlines()
                               if line.strip() and not line.lstrip().startswith('#')]
                    state['current'][args[1]] = payload
                    Path(db).write_text(json.dumps(state))
                    text = 'added privately'
                else:
                    raise AssertionError(args)
                Path(logfile).write_text(text)
                return text, 0

            fixed_time = datetime(2026, 12, 10, 12, 0, tzinfo=ZoneInfo(cc.CALIBRATION_TIMEZONE))
            with patch.object(cc, 'HERE', code), patch.object(cc, 'ccdb_run', side_effect=fake_cli), \
                 patch.object(cc._support, 'safe_future_cutoff', return_value=fixed_time):
                initial = base / 'Initial'; initial.mkdir()
                request = {**cc.study_context(), 'source_db': str(source),
                           'output_db': str(initial / 'Candidate.sqlite'),
                           'output_table': str(initial / 'T2D.tsv'), 'output_dir': str(initial)}
                reqpath = initial / 'Request.json'; reqpath.write_text(json.dumps(request))
                if mismatch:
                    with self.assertRaisesRegex(RuntimeError, 'Production CCDB vs default'):
                        cc.apply(reqpath, initial=True)
                    self.assertFalse(Path(request['output_db']).exists())
                    self.assertTrue(all(args[0] == 'dump' for _, args in calls))
                    self.assertEqual(cc.sha256(source), source_sha)
                    return
                cc.apply(reqpath, initial=True)
                receipt = json.loads((initial / 'INITIAL10_COMPLETE.json').read_text())
                self.assertTrue(receipt['only_t2_width_modified'])
                self.assertTrue(receipt['t2d_table_only_t2_width_modified'])
                self.assertTrue(receipt['t2d_only_modified'])
                self.assertEqual(receipt['authorized_payload_changes'], {cc.TABLE:['t2_width']})
                self.assertTrue(receipt['t0_payload_verified'])
                self.assertEqual(receipt['t0_assignment_this_stage'], changed)
                self.assertEqual(receipt['t0_missing_rows'], 0)
                self.assertEqual(receipt['t0_missing_keys'], [])
                self.assertEqual(receipt['t0_supplied_rows'], 0)
                self.assertEqual(receipt['t0_changed_rows_vs_production'], 0)
                self.assertEqual(receipt['t0_missing_policy'], 'production_ccdb')
                self.assertEqual([r['table'] for r in receipt['production_payload_preservation_assignments']],
                                 [changed_other] + ([T0.TABLE] if changed else []))
                applied = T0.read_tsv(receipt['actual_t0_table'])
                self.assertEqual(applied, rows(100))
                audit = json.loads(Path(receipt['t0_provenance']).read_text())
                self.assertFalse(audit['new_t0_assignment_this_stage'])
                self.assertEqual(audit['private_production_preservation_this_stage'], changed)
                self.assertTrue(all(r['source'] == 'production_ccdb' for r in audit['row_provenance']))
                self.assertEqual(json.loads(Path(request['output_db']).read_text())['current'][T0.TABLE],
                                 production[T0.TABLE])
                self.assertEqual(cc.sha256(source), source_sha)

                # A new candidate must inherit exactly the fixed initial table.
                iteration = base / 'Iteration'; iteration.mkdir()
                previous = Path(request['output_table'])
                plan = cc.read_tsv(previous)
                plan[0]['p2_int'] = '0.25'
                planpath = iteration / 'Plan.tsv'; cc.table_to_tsv(planpath, plan)
                req = {**cc.study_context(), 'source_db': request['output_db'],
                       'output_db': str(iteration / 'Candidate.sqlite'),
                       'source_cutoff': receipt['active_cutoff'], 'source_table': str(previous),
                       'plan_table': str(planpath), 'output_dir': str(iteration)}
                reqpath2 = iteration / 'Request.json'; reqpath2.write_text(json.dumps(req))
                before_count = sum(args[:2] == ['add', T0.TABLE] for db, args in calls)
                cc.apply(reqpath2, initial=False)
                done = json.loads((iteration / 'CALIBRATION_COMPLETE.json').read_text())
                self.assertTrue(done['t2d_only_modified'])
                self.assertFalse(done['t0_assignment_this_stage'])
                self.assertEqual(done['actual_t0_sha256'], receipt['actual_t0_sha256'])
                after_count = sum(args[:2] == ['add', T0.TABLE] for db, args in calls)
                self.assertEqual((before_count, after_count), (int(changed), int(changed)))
                self.assertEqual(json.loads(source.read_text())['production'], production)

                # Exercise the actual plan builder with all eight native fits
                # unusable, including nonfinite returned parameters. These
                # parameters must never enter a candidate calibration.
                controller = load('tested_t0_controller', WORKFLOW / 'controller.py')
                all_invalid = base / 'AllInvalid'; all_invalid.mkdir()
                invalid_csv = all_invalid / 'T2D.csv'
                names = ['group', 'usable_for_recook', 'native_valid',
                         'fixed_unchanged', 'all_returned_parameters_finite', *cc.FREE]
                with invalid_csv.open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=names)
                    writer.writeheader()
                    for group in controller.GROUP_LAYER:
                        writer.writerow({'group': group, 'usable_for_recook': 'false',
                                         'native_valid': 'false', 'fixed_unchanged': 'false',
                                         'all_returned_parameters_finite': 'false',
                                         **{field: 'NaN' for field in cc.FREE}})
                retained_plan = all_invalid / 'Plan_All576.tsv'
                retained_status = all_invalid / 'Plan_Status.csv'
                stats = controller.build_plan(planpath, invalid_csv, retained_plan, retained_status)
                self.assertEqual(stats, {'valid_layers': 0, 'invalid_or_nonfinite_layers': 8})
                self.assertEqual(retained_plan.read_bytes(), planpath.read_bytes())
                with retained_status.open(newline='') as stream:
                    status_rows = list(csv.DictReader(stream))
                self.assertEqual(len(status_rows), 576)
                self.assertEqual({row['action'] for row in status_rows}, {'RETAIN_PREVIOUS_CALIBRATION'})

                # A copied iteration with this no-change plan still follows the
                # official add/readback path; it preserves prior coefficients,
                # fixed t0, unrelated payloads and historical production data.
                prior_db = Path(req['output_db'])
                prior_hash = cc.sha256(prior_db)
                prior_current = json.loads(prior_db.read_text())['current']
                unchanged_req = {**cc.study_context(), 'source_db': str(prior_db),
                                 'output_db': str(all_invalid / 'Candidate.sqlite'),
                                 'source_cutoff': done['active_cutoff'],
                                 'source_table': str(planpath), 'plan_table': str(retained_plan),
                                 'output_dir': str(all_invalid)}
                unchanged_reqpath = all_invalid / 'Request.json'
                unchanged_reqpath.write_text(json.dumps(unchanged_req))
                cc.apply(unchanged_reqpath, initial=False)
                retained = json.loads((all_invalid / 'CALIBRATION_COMPLETE.json').read_text())
                actual = json.loads(Path(unchanged_req['output_db']).read_text())
                self.assertEqual(actual['current'], prior_current)
                self.assertEqual(actual['production'], production)
                self.assertEqual(cc.sha256(prior_db), prior_hash)
                self.assertEqual(retained['actual_t0_sha256'], receipt['actual_t0_sha256'])
                self.assertFalse(retained['t0_assignment_this_stage'])
                self.assertEqual(retained['production_payload_preservation_assignments'], [])
                self.assertEqual(sum(args[:2] == ['add', T0.TABLE] for db, args in calls), int(changed))
                self.assertEqual(sum(args[:2] == ['add', cc.TABLE] for db, args in calls), 3)
                # Detect a changed inherited assignment before producing a new file.
                corrupted = json.loads(prior_db.read_text())
                corrupted['current'][T0.TABLE][10][3] = '101.25'
                prior_db.write_text(json.dumps(corrupted))
                rejected = base / 'Rejected'; rejected.mkdir()
                req.update(source_db=str(prior_db), output_db=str(rejected / 'Candidate.sqlite'),
                           output_dir=str(rejected), source_table=str(planpath))
                badreq = rejected / 'Request.json'; badreq.write_text(json.dumps(req))
                with self.assertRaisesRegex(RuntimeError, 'Inherited production'):
                    cc.apply(badreq, initial=False)
                self.assertFalse(Path(req['output_db']).exists())


if __name__ == '__main__':
    unittest.main()
