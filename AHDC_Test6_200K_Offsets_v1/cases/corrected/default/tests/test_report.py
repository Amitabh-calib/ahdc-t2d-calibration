"""Numerical and completion-contract tests. All generated study data are synthetic."""
import csv
import gzip
import importlib.util
import json
import math
from pathlib import Path
import shutil
import tempfile
import unittest

import numpy as np

SPEC = importlib.util.spec_from_file_location("native_t2d_report", Path(__file__).resolve().parents[1] / "report.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)


def table(path, rows, delimiter="\t"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


def fixture(suite, include_nonfinite=False, empty_final=False):
    """Use synthetic selected hits spanning the full declared Test 6 ordinal range."""
    suite.mkdir(parents=True, exist_ok=True)
    context = dict(study_sha256="a" * 64, run=22522, variation="rgl_spring2025", t0_input_sha256=report.T0_SHA256, t0_config_sha256="c" * 64)
    state = dict(**context, synthetic_only=True, fit_distance="doca - residual", source_prefix_records=report.SOURCE_RECORDS,
                 production_time_literal="09/11/2026-10:00:00",
                 study={"source_records": report.SOURCE_RECORDS, "study_id": report.STUDY_ID,
                        "input_filename": report.SKIM_NAME}, policy={"iterations": 5, "models": list(report.MODELS),
                 "fit_residual_field": "AHDC::hits.residual", "fit_distance": "doca - residual",
                 "selection_validation_distance": "doca - residual"})
    report.write_json(suite / "Suite.json", state)
    work = next((p for p in suite.parents if p.name == report.VERSION + "_work"), suite.parent)
    report.write_json(work / "Source_Identity.json", {"used_records": 200000, "sha256": "d"*64,
                      "expected_source_records": 637024, "stat": {"bytes": 456},
                      "path": str(work / "rec_clas_022522.evio.00000-00009.NoDup400K.hipo"), "synthetic_only": True})

    def complete(stage, payload):
        attempt = stage / "attempt_001"
        (attempt / "Native.log").write_text("SYNTHETIC COMPLETED STAGE\n")
        seals = {str(path.relative_to(attempt)): report.sha256(path) for path in sorted(attempt.iterdir()) if path.is_file()}
        report.write_json(stage / "COMPLETE.json", dict(**context, status="COMPLETE", attempt=str(attempt),
                                                       compact_evidence_sha256=seals, **payload))

    pars = dict(p1_int=0.0, p1_slope=0.02, p2_int=0.2, p2_slope=0.015, p3_int=1.0, p3_slope=0.005,
                t1_x0=40.0, t1_width=10.0, t2_x0=200.0, t2_width=10.0)
    base_rows, provenance = [], []
    reference = Path(__file__).resolve().parents[1] / "inputs" / report.T0_FILE
    offsets = {(int(r["layer"]), int(r["component"])): float(r["t0"])
               for r in report.read_rows(reference, "\t")}
    for (group, packed), nwires in zip(report.PACKED.items(), (47, 56, 56, 72, 72, 87, 87, 99)):
        for wire in range(1, nwires + 1):
            base_rows.append(dict(sector=1, layer=packed, component=wire, **pars))
            provenance.append(dict(sector=1, layer=packed, component=wire, production_t0=offsets[packed, wire],
                                   applied_t0=offsets[packed, wire], source="production_ccdb"))
    start = suite / "StartingCalibration" / "attempt_001"
    start.mkdir(parents=True)
    table(start / "Starting.tsv", base_rows)
    report.write_json(start / "T0_Application_Provenance.json", dict(rows=576, supplied_rows=0, missing_rows=0,
                                                                  changed_t0_rows_vs_production=0, row_provenance=provenance))
    complete(start.parent, dict(table=str(start / "Starting.tsv"),
                      table_sha256=report.sha256(start / "Starting.tsv"), t0_payload_verified=True,
                      t0_provenance=str(start / "T0_Application_Provenance.json"),
                      t0_provenance_sha256=report.sha256(start / "T0_Application_Provenance.json")))

    def data_stage(stage, multiplier, empty=False):
        analysis = stage / "attempt_001" / "CountAttempts" / "attempt_001" / "Analysis"
        analysis.mkdir(parents=True)
        fields = ["source_record", "trackid", "superlayer", "layer", "time", "residual"]
        n = 0
        with gzip.open(analysis / "selected_hits.tsv.gz", "wt", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
            writer.writeheader()
            if not empty:
                for event in range(40):
                    ordinal = event if event < 39 else report.SOURCE_RECORDS - 1
                    for gi, group in enumerate(report.GROUPS):
                        packed = report.PACKED[group]
                        residual = multiplier * ((event % 9) - 3.5) * (0.12 + 0.015 * gi)
                        if include_nonfinite and gi == 0 and event == 0:
                            residual = float("nan")
                        writer.writerow(dict(source_record=ordinal, trackid=1, superlayer=packed // 10, layer=packed % 10,
                                             time=event * 8.0 + gi * 0.1, residual=residual))
                        n += 1
        counts = dict(complete=True, accounting_pass=True, source_records=report.SOURCE_RECORDS,
                      windows=[dict(source_records=report.SOURCE_RECORDS, selected_events=0 if empty else 40,
                                    selected_tracks=0 if empty else 40, selected_hits=n)])
        report.write_json(analysis / "Counts.json", counts)
        hashes = {name: report.sha256(analysis / name) for name in ("selected_hits.tsv.gz", "Counts.json")}
        complete(stage, dict(analysis_dir=str(analysis), analysis_sha256=hashes))

    data_stage(suite / "CommonBaseline", 1.0)
    for model in report.MODELS:
        for iteration in range(1, 6):
            base = suite / model / f"Iter{iteration}"
            fitdir, caldir = base / "Fit" / "attempt_001", base / "Calibration" / "attempt_001"
            fitdir.mkdir(parents=True)
            caldir.mkdir(parents=True)
            fit_rows, slices, plans = [], [], []
            for index, group in enumerate(report.GROUPS):
                valid = index % 3 != 0 and not (empty_final and model == "CAUCHY" and iteration == 5)
                row = dict(model=model, group=group, points=9, attempted=True, native_valid=valid, usable_for_recook=valid,
                           fixed_unchanged=True, all_returned_parameters_finite=True, native_chi2=10.0, native_ndf=-1,
                           exception="" if valid else "SYNTHETIC_NATIVE_INVALID")
                row.update({"seed_" + name: value for name, value in pars.items()})
                row.update(pars)
                if index == 0:
                    row["p2_int"] = "NaN"
                    row["all_returned_parameters_finite"] = False
                fit_rows.append(row)
                for b in range(68):
                    use = b % 7 == 0
                    t = b * 5 + 2.5
                    center = float(report.t2d_curve(pars, np.array([t]))[0])
                    slices.append(dict(model=model, group=group, bin=b, time_low_ns=5*b, time_high_ns=5*(b+1), time_ns=t,
                                       n_hits=20 if use else 0, native_attempted=use,
                                       native_valid=use,
                                       usable_for_t2d=use, center_mm=center if use else "NaN", width_signed_mm=-0.2 if use else "NaN",
                                       width_abs_mm=0.2 if use else "NaN", t2d_error_mm=0.2 if use else "NaN"))
                for base_row in base_rows:
                    if base_row["layer"] == report.PACKED[group]:
                        plans.append(dict(group=group, layer=base_row["layer"], component=base_row["component"],
                                          native_valid=valid, usable_for_recook=valid,
                                          action="APPLY_NATIVE_VALID_FINITE" if valid else "RETAIN_PREVIOUS_CALIBRATION"))
            table(fitdir / "T2D.csv", fit_rows, ",")
            table(fitdir / "Slices.csv", slices, ",")
            table(caldir / "Plan.tsv", base_rows)
            table(caldir / "Plan_Status.csv", plans, ",")
            complete(fitdir.parent, dict(t2d_csv=str(fitdir / "T2D.csv"),
                              t2d_sha256=report.sha256(fitdir / "T2D.csv"), slices_csv=str(fitdir / "Slices.csv"),
                              slices_sha256=report.sha256(fitdir / "Slices.csv")))
            complete(caldir.parent, dict(table=str(caldir / "Plan.tsv"),
                              table_sha256=report.sha256(caldir / "Plan.tsv"), status_csv=str(caldir / "Plan_Status.csv")))
            data_stage(base / "Recook", 1.0 - 0.1 * iteration, empty_final and model == "CAUCHY" and iteration == 5)
    return suite


class ReportNumerics(unittest.TestCase):
    def test_slice_width_matches_fitter_input(self):
        for model in report.MODELS:
            point = dict(model=model, width_signed_mm=-0.6, width_abs_mm=0.6, t2d_error_mm=0.6)
            report.check_slice_width(point)
            point["t2d_error_mm"] = 0.1
            with self.assertRaisesRegex(RuntimeError, "vertical error"):
                report.check_slice_width(point)

    def test_report_requires_ordinary_distance_and_same_t0(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            st = report.read_json(suite / "Suite.json")
            report.write_json(suite / "Suite.json", dict(st, t0_input_sha256="0"*64))
            with self.assertRaisesRegex(RuntimeError, "different t0"):
                report.Study(suite, selections={})
            st["policy"]["fit_residual_field"] = "incorrect"
            report.write_json(suite / "Suite.json", st)
            with self.assertRaisesRegex(RuntimeError, "ordinary D"):
                report.Study(suite, selections={})

    def test_offset_reference_is_checked_by_wire(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_offsets_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            stage = suite / "StartingCalibration"
            p = stage / "attempt_001/T0_Application_Provenance.json"
            original = p.read_text()
            for mutation, expected in [
                (lambda d: d.update(supplied_rows=1), "zero overrides"),
                (lambda d: d["row_provenance"][0].update(source="override"), "production CCDB"),
                (lambda d: d["row_provenance"][0].update(applied_t0=1), "differs from production"),
                (lambda d: d["row_provenance"][0].update(applied_t0=1, production_t0=1), "differs from production"),
            ]:
                item = json.loads(original)
                mutation(item)
                report.write_json(p, item)
                cp = report.read_json(stage / "COMPLETE.json")
                cp["t0_provenance_sha256"] = cp["compact_evidence_sha256"][p.name] = report.sha256(p)
                report.write_json(stage / "COMPLETE.json", cp)
                with self.assertRaisesRegex(RuntimeError, expected):
                    report.Study(suite, selections={})

    def test_first_200k_scope_and_study_identity(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_input_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            study = report.Study(suite, selections={})
            self.assertEqual(study.records, 200_000)
            self.assertEqual(study.source["source_file"], "rec_clas_022522.evio.00000-00009.NoDup400K.hipo")
            self.assertEqual(study.source["source_bytes"], 456)
            self.assertEqual(study.source["source_records_total"], 637024)
            self.assertIn(199_999, study.data["BASELINE"]["events"])
            self.assertEqual(report.PDF_NAME, report.VERSION + "_Results.pdf")
            receipt = suite / "Suite.json"
            state = report.read_json(receipt)
            for change in (dict(source_prefix_records=study.records - 1),
                           dict(study=dict(state["study"], source_records=study.records - 1)),
                           dict(study=dict(state["study"], study_id="wrong-branch")),
                           dict(study=dict(state["study"], input_filename="other.hipo"))):
                report.write_json(receipt, dict(state, **change))
                with self.assertRaisesRegex(RuntimeError, "Test 6"):
                    report.Study(suite, selections={})

    def test_report_checks_measured_scope_and_source(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_measured_") as root:
            work = Path(root) / (report.VERSION + "_work")
            suite = fixture(work / "Prepared" / "Synthetic_Suite")
            marker = work / "Source_Identity.json"
            identity = report.read_json(marker)
            for name, total in (("renamed.hipo", 200000), ("another-input.hipo", 637047)):
                report.write_json(marker, dict(identity, path=str(Path(root) / name), expected_source_records=total))
                study = report.Study(suite, selections={})
                self.assertEqual(study.source["source_file"], name)
                self.assertEqual(study.source["source_records_total"], total)
            for change in (dict(path="relative.hipo"), dict(path="/tmp/wrong.txt"),
                           dict(path="/tmp/../unsafe.hipo"), dict(path="/tmp/line\nfeed.hipo"),
                           dict(stat={"bytes": 0}), dict(sha256="bad"),
                           dict(expected_source_records=199999), dict(expected_source_records="200000"),
                           dict(used_records=199999), dict(used_records=200001)):
                report.write_json(marker, dict(identity, **change))
                with self.assertRaisesRegex(RuntimeError, "Source identity"):
                    report.Study(suite, selections={})
            marker.unlink()
            with self.assertRaisesRegex(RuntimeError, "Missing Test 6 source identity"):
                report.Study(suite, selections={})

    def test_known_statistics_and_nonfinite_accounting(self):
        stats = report.summary_stats([-2.0, -1.0, 1.0, 2.0, float("nan"), float("inf")])
        self.assertEqual(stats["n_rows"], 6)
        self.assertEqual(stats["n_finite"], 4)
        self.assertEqual(stats["n_nonfinite"], 2)
        self.assertEqual(stats["mean_mm"], 0)
        self.assertAlmostEqual(stats["sd_mm"], math.sqrt(2.5))
        self.assertAlmostEqual(stats["rms_mm"], math.sqrt(2.5))
        self.assertIsNone(report.percentage(1.0, 0.0))
        self.assertAlmostEqual(report.percentage(0.8, 1.0), -20.0)
        self.assertIsNone(report.summary_stats([])["sd_mm"])
        self.assertEqual(report.summary_stats([1.5])["sd_mm"], 0)

    def test_t2d_final_branch_is_not_multiplied_by_first_switch(self):
        # At both logistic centers S1=S2=1/2; a zero P1/P2 and P3=8 gives 4, not 2.
        pars = dict(p1_int=0, p1_slope=0, p2_int=0, p2_slope=0, p3_int=8, p3_slope=0,
                    t1_x0=50, t1_width=10, t2_x0=50, t2_width=10)
        self.assertEqual(report.t2d_curve(pars, [50])[0], 4.0)
        pars["t1_width"] = 0
        self.assertIsNone(report.t2d_curve(pars, [50]))

    def test_completed_receipts_and_zero_population(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite", include_nonfinite=True, empty_final=True)
            study = report.Study(suite)
            self.assertTrue(study.synthetic)
            self.assertEqual(len(study.data), 16)
            self.assertEqual(len(study.fits), 15)
            zero = next(r for r in study.layer_rows if r["dataset"] == "CAUCHY:5" and r["group"] == "SL1_L1")
            self.assertEqual(zero["n_rows"], 0)
            self.assertIsNone(zero["sd_mm"])
            first = next(r for r in study.layer_rows if r["dataset"] == "BASELINE" and r["group"] == "SL1_L1")
            self.assertEqual(first["n_nonfinite"], 1)
            self.assertTrue(all(r["native_chi2_over_native_ndf"] is None for r in study.fit_rows))
            self.assertTrue(all(r["native_ndf"] == -1 and r["points_minus_five_free"] == 4 for r in study.fit_rows))
            selected = suite / "CommonBaseline/attempt_001/CountAttempts/attempt_001/Analysis/selected_hits.tsv.gz"
            with selected.open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(RuntimeError, "Completed report input changed"):
                report.Study(suite)

    def test_missing_completion_is_not_replaced_by_latest_attempt(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            (suite / "CAUCHY/Iter2/Recook/COMPLETE.json").unlink()
            with self.assertRaisesRegex(RuntimeError, "Stage incomplete"):
                report.Study(suite)

    def test_full_report_rejects_changed_or_unsealed_completed_sidecar(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            plan = suite / "CAUCHY/Iter5/Calibration/attempt_001/Plan_Status.csv"
            original = plan.read_bytes()
            plan.write_bytes(original + b"\n")
            # Adding whitespace keeps every action semantically identical;
            # completion integrity, rather than a plot cross-check, rejects it.
            with self.assertRaisesRegex(RuntimeError, "Completed report input changed"):
                report.Study(suite)
            plan.write_bytes(original)
            receipt = suite / "CAUCHY/Iter5/Calibration/COMPLETE.json"
            payload = report.read_json(receipt)
            payload.pop("compact_evidence_sha256")
            report.write_json(receipt, payload)
            with self.assertRaisesRegex(RuntimeError, "lacks compact evidence seals"):
                report.Study(suite)

    def test_relocated_export_remaps_only_verified_original_suite(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            root = Path(root)
            original = fixture(root / "Farm_Suite")
            original_summary = report.Study(original)
            exported = root / "Export" / "Native_Suite"
            shutil.copytree(original, exported)
            source_path = exported.parent / "Evidence/Source_Identity.json"
            source_path.parent.mkdir()
            shutil.copy2(original.parent / "Source_Identity.json", source_path)
            manifest = {"original_suite": str(original), "files": {
                "Evidence/Source_Identity.json": {"sha256": report.sha256(source_path)},
                "Native_Suite/Suite.json": {"sha256": report.sha256(exported / "Suite.json")}}}
            report.write_json(exported.parent / "EXPORT_MANIFEST.json", manifest)
            # Original receipts retain their absolute farm paths. The farm copy
            # need not exist and must never be consulted by a relocated report.
            shutil.rmtree(original)
            relocated = report.Study(exported)
            self.assertEqual(relocated.layer_rows, original_summary.layer_rows)
            self.assertEqual(relocated.count_rows, original_summary.count_rows)
            self.assertEqual(relocated.fit_rows, original_summary.fit_rows)
            self.assertTrue(relocated.export_context["path_remapping_only"])
            receipt = exported / "CommonBaseline/COMPLETE.json"
            payload = report.read_json(receipt)
            saved = payload["analysis_dir"]
            payload["analysis_dir"] = str(root / "Unrelated_Suite/Analysis")
            report.write_json(receipt, payload)
            with self.assertRaisesRegex(RuntimeError, "outside the verified original exported suite"):
                report.Study(exported)
            payload["analysis_dir"] = saved
            report.write_json(receipt, payload)
            selected = exported / "CommonBaseline/attempt_001/CountAttempts/attempt_001/Analysis/selected_hits.tsv.gz"
            external = root / "external_hits.tsv.gz"
            selected.rename(external)
            selected.symlink_to(external)
            with self.assertRaisesRegex(RuntimeError, "resolves outside the selected suite"):
                report.Study(exported)

    def test_export_origin_or_suite_hash_must_be_present_and_match(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Native_Suite")
            manifest_path = suite.parent / "EXPORT_MANIFEST.json"
            report.write_json(manifest_path, {"files": {}})
            with self.assertRaisesRegex(RuntimeError, "older exports without this origin are unsupported"):
                report.Study(suite)
            report.write_json(manifest_path, {"original_suite": "/farm/Original_Suite", "files": {
                "Native_Suite/Suite.json": {"sha256": "0" * 64}}})
            with self.assertRaisesRegex(RuntimeError, "does not verify the supplied"):
                report.Study(suite)

    def test_completed_recook_is_independent_of_later_and_other_methods(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            for model in ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT"):
                shutil.rmtree(suite / model)
            shutil.rmtree(suite / "CAUCHY/Iter1")
            shutil.rmtree(suite / "CAUCHY/Iter5")
            for stage in ("Fit", "Calibration", "Recook"):
                (suite / "CAUCHY/Iter4" / stage / "COMPLETE.json").unlink()
            (suite / "CAUCHY/Iter4/Recook/attempt_001/Native.log").write_text("still running\n")
            study = report.Study(suite, selections={"CAUCHY": [2, 3]})
            self.assertEqual(set(study.data), {"BASELINE", "CAUCHY:2", "CAUCHY:3"})
            self.assertEqual(study.comparison_windows("CAUCHY"), [[2, 3]])
            self.assertEqual(len(study.selected_stage_directories), 8)
            self.assertEqual(study.selected_evidence_files, sorted(study.evidence))
            self.assertFalse(any(name.startswith(("GAUSSIAN_", "CAUCHY/Iter1/", "CAUCHY/Iter4/", "CAUCHY/Iter5/"))
                                 for name in study.selected_evidence_files))
            with self.assertRaisesRegex(RuntimeError, "Stage incomplete"):
                report.Study(suite, selections={"CAUCHY": [3, 4]})

    def test_baseline_only_requires_no_branch_outputs(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            suite = fixture(Path(root) / "Synthetic_Suite")
            for model in report.MODELS:
                shutil.rmtree(suite / model)
            study = report.Study(suite, selections={})
            self.assertEqual(study.models, ())
            self.assertEqual(list(study.data), ["BASELINE"])
            self.assertEqual(study.fits, {})
            self.assertEqual(study.fit_rows, [])
            self.assertEqual(study.selected_stage_directories, ["StartingCalibration", "CommonBaseline"])
            self.assertEqual(len(study.start_table), 576)

    def test_minimal_selected_export_is_portable_and_numerically_identical(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            root = Path(root)
            original = fixture(root / "Farm_Suite")
            selection = {"CAUCHY": [2, 3]}
            source = report.Study(original, selections=selection)
            exported = root / "Export/Native_Suite"
            for relative in source.selected_evidence_files:
                target = exported / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original / relative, target)
            source_path = exported.parent / "Evidence/Source_Identity.json"
            source_path.parent.mkdir()
            shutil.copy2(original.parent / "Source_Identity.json", source_path)
            report.write_json(exported.parent / "EXPORT_MANIFEST.json", {"original_suite": str(original), "files": {
                "Evidence/Source_Identity.json": {"sha256": report.sha256(source_path)},
                "Native_Suite/Suite.json": {"sha256": report.sha256(exported / "Suite.json")}}})
            shutil.rmtree(original)
            relocated = report.Study(exported, selections=selection)
            self.assertEqual(relocated.layer_rows, source.layer_rows)
            self.assertEqual(relocated.time_rows, source.time_rows)
            self.assertEqual(relocated.count_rows, source.count_rows)
            self.assertEqual(relocated.fit_rows, source.fit_rows)
            self.assertEqual(relocated.evidence, source.evidence)
            self.assertEqual(relocated.source, source.source)
            source_path.unlink()
            with self.assertRaisesRegex(RuntimeError, "Exported source identity"):
                report.Study(exported, selections=selection)

    def test_full_five_cycle_windows_never_exceed_three_sample_curves(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_report_") as root:
            study = report.Study(fixture(Path(root) / "Synthetic_Suite"))
            self.assertTrue(study.full_study)
            for model in report.MODELS:
                self.assertEqual(study.comparison_windows(model), [[1, 2], [3, 4], [5]])
                self.assertEqual([len(study.series(model, window)) for window in study.comparison_windows(model)], [3, 3, 2])


if __name__ == "__main__":
    unittest.main()
