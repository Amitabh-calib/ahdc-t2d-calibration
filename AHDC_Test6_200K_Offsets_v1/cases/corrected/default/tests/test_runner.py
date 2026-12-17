"""Outer-runner contracts using temporary synthetic files only.

These tests do not touch farm paths, reconstruct detector data, fit calibration,
read CCDB, or require native JARs. Native subprocess mocking is labelled below;
separate native validation evidence covers the actual Groovy origin probe.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import warnings
import zipfile

PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("native_t2d_outer_runner", PACKAGE / "run.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def write_bytes(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)
    return path


def file_tree(root):
    """File names, bytes and modification times; ignore access-time changes."""
    root = Path(root)
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns, runner.sha(p))
            for p in root.rglob("*") if p.is_file()}


def small_archive(path, entries, *, reverse=False, compression=zipfile.ZIP_STORED):
    items = list(entries.items())
    if reverse:
        items.reverse()
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        archive.writestr("synthetic/", b"")
        for name, value in items:
            archive.writestr(name, value)
    return {"archive_sha256": runner.sha(path),
            "entries": {name: {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
                        for name, value in entries.items()}}


def skim_report():
    q = {"records": 200000, "source_records": 637024}
    flags = ("all_retained_adc_gt500", "ordered_events_preserved", "other_banks_unchanged",
             "retained_raw_row_bits_preserved", "source_output_paired_readback_pass",
             "output_waveform_absence_verified", "every_original_record_in_window_retained",
             "zero_wire_event_records_retained")
    report = {"status": "NATIVE_SKIM_READBACK_PASS", **dict.fromkeys(flags, True),
              "records": 200000, "readback_records": 200000, "source_total_records": 637024,
              "source_records_outside_window": 437024, "source_record_start": 0,
              "source_record_end_exclusive": 200000, "source_prefix_selection_applied": True,
              "event_selection_applied": False, "track_selection_applied": False,
              "event_content_cut_applied": False, "nonfinite_replacements": 0, "output_waveform_rows": 0,
              "counts": {"records": 200000, "input_adc_rows": 1800000, "retained_adc_rows": 1500000,
                         "rejected_adc_rows": 300000, "empty_after_skim": 30,
                         "source_zero_adc_records": 20, "events_emptied_by_cut": 10,
                         "source_events_with_adc": 199980, "metadata_records_without_valid_run": 7,
                         "events_with_retained_adc": 199970, "output_waveform_rows": 0,
                         "source_waveform_rows": 5000, "removed_waveform_rows": 5000,
                         "source_events_with_waveforms": 100}}
    return q, report


def export_fixture(root):
    """Minimal synthetic completed evidence, not a farm/fit result."""
    root = Path(root)
    work, suite = root / "work", root / "work/Native_Suite"
    presentation = work / "Presentation/attempt_001"
    destination = root / "Synthetic_Results.zip"
    write_json(work / "Source_Identity.json", {"sha256": "a" * 64, "used_records": 200000})
    write_json(work / "Presentation/COMPLETE.json", {"status": "PRESENTATION_COMPLETE", "synthetic_only": True})
    write_json(suite / "Code/SHA256.json", {"synthetic_fixture": True})
    write_json(work / "Inputs/ReferenceCCDB/COMPLETE.json", {"snapshot": "Snapshot.json", "synthetic_only": True})
    write_json(work / "Inputs/ReferenceCCDB/Snapshot.json", {"synthetic_only": True, "database_read": False})
    write_bytes(presentation / "AHDC_Test6_200K_Corrected_T0_Default_v1_Results.pdf", b"%PDF-1.4\n%synthetic archive fixture only\n")
    write_bytes(presentation / "Residuals.csv", b"group,mean\nSL1_L1,0.1\n")
    write_bytes(work / "Package_Snapshot/run.py", b"# synthetic archive input\n")
    write_json(work / "Base_Runtime_Origins/Receipt.json", {"synthetic_only": True})
    write_bytes(work / "Inputs/SourceWire/Events.tsv.gz", b"synthetic compressed-table placeholder")
    write_bytes(suite / "Fit/Slices.csv", b"bin,center\n0,0.2\n")
    # These must stay out of the result ZIP, wherever they occur under roots.
    for name in ("Recook.hipo", "Recook.HIPO", "private.sqlite", "private.db", "runtime.jar", "raw.hipo.gz"):
        write_bytes(suite / "Excluded" / name, b"must not leave the farm")
    write_bytes(suite / "djl-cache/model.json", b"{\"must_not_export\":true}")
    write_bytes(suite / "__pycache__/cached.py", b"must not export")
    return work, suite, presentation, destination


class StatusAndConfigurationTests(unittest.TestCase):
    def test_five_cycles_and_sixteen_full_recooks_are_configured(self):
        q = runner.load_configuration()
        self.assertEqual(q["iterations_per_branch"], 5)
        self.assertEqual(q["records"], 200000)
        self.assertEqual(1 + len(q["models"]) * q["iterations_per_branch"], 16)

    def test_tcsh_wrapper_basename_and_paths_when_tcsh_available(self):
        executable = os.environ.get("AHDC_TEST_TCSH") or shutil.which("tcsh")
        if not executable:
            self.skipTest("tcsh unavailable; separate native wrapper evidence may supply AHDC_TEST_TCSH")
        with tempfile.TemporaryDirectory(prefix="synthetic_tcsh_status_") as temp:
            root = Path(temp)
            package = root / "macro with spaces"
            package.mkdir()
            for name in ("run.py", "run.csh"):
                shutil.copy2(PACKAGE / name, package / name)
            q = copy.deepcopy(runner.load_configuration())
            q["work_directory"] = str(root / "nonexistent work")
            q["input_hipo"] = str(root / "rec_clas_022522.evio.00000-00009.NoDup400K.hipo")
            q["runtime"]["input_hipo"] = q["input_hipo"]
            write_json(package / "configuration.json", q)
            before = file_tree(root)
            for label, cwd, script in (("basename", package, "run.csh"),
                                       ("relative_path", root, "macro with spaces/run.csh"),
                                       ("absolute_path", root, str(package / "run.csh"))):
                with self.subTest(invocation=label):
                    proc = subprocess.run([executable, "-f", script, "--status"], cwd=cwd,
                                          capture_output=True, text=True, timeout=20,
                                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertIn("status: NOT_STARTED", proc.stdout)
                    self.assertFalse(Path(q["work_directory"]).exists())
                    self.assertEqual(file_tree(root), before)

    def test_status_cli_leaves_empty_work_directory_absent(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_runner_status_") as temp:
            root = Path(temp)
            package = root / "macro"
            package.mkdir()
            shutil.copy2(PACKAGE / "run.py", package / "run.py")
            q = copy.deepcopy(runner.load_configuration())
            q["work_directory"] = str(root / "nonexistent_work")
            q["input_hipo"] = str(root / "rec_clas_022522.evio.00000-00009.NoDup400K.hipo")
            q["runtime"]["input_hipo"] = q["input_hipo"]
            write_json(package / "configuration.json", q)
            before = file_tree(root)
            proc = subprocess.run([sys.executable, "-B", str(package / "run.py"), "--status"],
                                  cwd=root, capture_output=True, text=True, timeout=20,
                                  env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("status: NOT_STARTED", proc.stdout)
            self.assertIn("Outer worker active: no", proc.stdout)
            self.assertFalse(Path(q["work_directory"]).exists())
            self.assertFalse(Path(q["input_hipo"]).exists())
            self.assertEqual(file_tree(root), before)

    def test_status_existing_evidence_is_read_only(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_runner_status_") as temp:
            root = Path(temp)
            work, suite = root / "work", root / "suite"
            write_json(work / "Worker_State.json", {"status": "COMPLETE", "phase": "export_complete"})
            write_json(work / "Suite_Link.json", {"suite": str(suite)})
            write_json(suite / "CoordinatorState.json", {"stage": "complete"})
            write_bytes(work / "Worker.lock", b"existing lock bytes")
            before = file_tree(root)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                runner.status({"work_directory": str(work)})
            self.assertIn("status: COMPLETE", output.getvalue())
            self.assertEqual(file_tree(root), before)

    def test_verification_reference_matches_native_copy(self):
        q = runner.load_configuration()
        self.assertEqual(q["t0_file"], "inputs/T0_Default_Reference.tsv")
        self.assertEqual(q["t0_sha256"], runner.T0_SHA)
        self.assertEqual(runner.sha(PACKAGE / q["t0_file"]), runner.T0_SHA)
        self.assertEqual(runner.sha(PACKAGE / runner.WORKFLOW_REL / "T0_Input.txt"), runner.T0_SHA)
        with tempfile.TemporaryDirectory(prefix="synthetic_runner_config_") as temp:
            wrong = copy.deepcopy(q)
            wrong["t0_file"] = "inputs/T0_75percent.txt"
            write_json(Path(temp) / "configuration.json", wrong)
            with self.assertRaisesRegex(RuntimeError, "Configuration differs"):
                runner.load_configuration(Path(temp))


class NativeIdentityTests(unittest.TestCase):
    def test_exact_archive_and_complete_entry_equivalent_repack(self):
        # Synthetic bytes test the pinning algorithm; they are not native classes.
        with tempfile.TemporaryDirectory(prefix="synthetic_native_identity_") as temp:
            root = Path(temp)
            entries = {"META-INF/MANIFEST.MF": b"Synthetic-Test: true\n", "x/HitReader.class": b"synthetic class bytes"}
            exact = root / "exact.jar"
            pin = small_archive(exact, entries)
            result = runner.native_archive_identity(exact, pin)
            self.assertEqual(result["verification"], "official_exact_archive")
            repacked = root / "repacked.jar"
            small_archive(repacked, entries, reverse=True, compression=zipfile.ZIP_DEFLATED)
            self.assertNotEqual(runner.sha(repacked), runner.sha(exact))
            result = runner.native_archive_identity(repacked, pin)
            self.assertEqual(result["verification"], "all_uncompressed_entries_identical")
            self.assertEqual(result["entries_checked"], len(entries))

    def test_changed_missing_extra_and_duplicate_class_entries_rejected(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_native_identity_") as temp:
            root = Path(temp)
            entries = {"META-INF/MANIFEST.MF": b"Synthetic-Test: true\n", "x/HitReader.class": b"original bytes"}
            pin = small_archive(root / "exact.jar", entries)
            for name, changed in (("changed", {**entries, "x/HitReader.class": b"changed bytes"}),
                                  ("missing", {"META-INF/MANIFEST.MF": entries["META-INF/MANIFEST.MF"]}),
                                  ("extra", {**entries, "x/New.class": b"extra bytes"})):
                with self.subTest(case=name):
                    p = root / (name + ".jar")
                    small_archive(p, changed)
                    with self.assertRaisesRegex(RuntimeError, "differs from official"):
                        runner.native_archive_identity(p, pin)
            duplicate = root / "duplicate.jar"
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with zipfile.ZipFile(duplicate, "w") as archive:
                    archive.writestr("x/HitReader.class", b"first")
                    archive.writestr("x/HitReader.class", b"second")
            with self.assertRaisesRegex(RuntimeError, "Duplicate native service JAR entries"):
                runner.native_archive_identity(duplicate, pin)

    def test_origins_request_receipt_and_reuse_with_mocked_native_subprocess(self):
        # This checks Python/Groovy file/argument contracts, not native execution.
        with tempfile.TemporaryDirectory(prefix="synthetic_origin_contract_") as temp:
            root = Path(temp)
            worker = object.__new__(runner.Worker)
            worker.work = root / "work"
            worker.work.mkdir()
            worker.runtime = SimpleNamespace(coatjava=root / "runtime", groovy_lib=root / "groovy", java=root / "java")
            for p in (worker.runtime.coatjava / "lib/clas/coat-libs-14.2.0.jar",
                      worker.runtime.coatjava / "lib/services/clas12detector-alert-14.2.0.jar",
                      worker.runtime.groovy_lib / "groovy-4.0.20.jar"):
                write_bytes(p, b"synthetic identity file only")
            def attempt(parent):
                p = Path(parent) / "attempt_001"
                p.mkdir(parents=True)
                return p
            worker.h = SimpleNamespace(next_attempt=attempt, clean_env=lambda runtime: {"SYNTHETIC_TEST": "1"})
            worker.update = mock.Mock()
            commands = []
            def command(argv, log, cwd, environment):
                commands.append(argv)
                self.assertEqual(argv[-3], runner.HERE / "tools/VerifyNativeOrigins.groovy")
                request = runner.read_json(argv[-2])
                self.assertEqual(set(request), {"coat", "alert", "groovy", "expected_sha256"})
                for key in ("coat", "alert", "groovy"):
                    self.assertIsInstance(request[key], str)
                    self.assertEqual(runner.sha(Path(request[key])), request["expected_sha256"][key])
                write_json(argv[-1], {"status": "NATIVE_ORIGIN_API_PASS", "mocked_subprocess": True})
                write_bytes(log, b"Mock native subprocess for outer interface test only\n")
            worker.run_command = command
            worker.origins()
            saved = runner.read_json(worker.work / "Base_Runtime_Origins/COMPLETE.json")
            self.assertEqual(saved["status"], "NATIVE_ORIGINS_COMPLETE")
            worker.origins()
            self.assertEqual(len(commands), 1, "Completed native origins should be reused")
            write_bytes(worker.runtime.coatjava / "lib/services/clas12detector-alert-14.2.0.jar", b"changed runtime identity")
            with self.assertRaisesRegex(RuntimeError, "runtime identity changed"):
                worker.origins()


class SkimCoverageTests(unittest.TestCase):
    def test_valid_complete_nodup_is_accepted(self):
        q, report = skim_report()
        runner.validate_skim_report(report, q)

    def test_dropped_records_metadata_and_prefix_are_rejected(self):
        q, good = skim_report()
        cases = {
            "event_record_dropped": {"records": 199999},
            "metadata_records_dropped": {"records": 199993, "readback_records": 199993},
            "zero_wire_record_dropped": {"zero_wire_event_records_retained": False},
            "metadata_preservation_unverified": {"every_original_record_in_window_retained": False},
            "old_prefix": {"records": 100000, "readback_records": 100000,
                           "source_record_end_exclusive": 100000, "source_records_outside_window": 537024,
                           "source_prefix_selection_applied": True},
            "prefix_flag": {"source_prefix_selection_applied": False},
            "content_cut": {"event_content_cut_applied": True},
            "shifted_full_window": {"source_record_start": 1, "source_record_end_exclusive": 200001},
            "event_selection_added": {"event_selection_applied": True},
            "raw_rows_unverified": {"retained_raw_row_bits_preserved": False},
        }
        for name, changes in cases.items():
            with self.subTest(case=name):
                report = copy.deepcopy(good)
                report.update(changes)
                with self.assertRaises(RuntimeError):
                    runner.validate_skim_report(report, q)

    def test_nested_row_and_record_accounting_must_agree(self):
        q, good = skim_report()
        for field, value in (("records", 199993), ("retained_adc_rows", 1499999),
                             ("source_zero_adc_records", 13), ("empty_after_skim", 29),
                             ("events_with_retained_adc", 199969), ("metadata_records_without_valid_run", -1),
                             ("records", True)):
            with self.subTest(field=field, value=value):
                report = copy.deepcopy(good)
                report["counts"][field] = value
                with self.assertRaises(RuntimeError):
                    runner.validate_skim_report(report, q)


class ResultArchiveTests(unittest.TestCase):
    def test_archive_filters_detector_runtime_and_database_files(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_archive_") as temp:
            work, suite, presentation, destination = export_fixture(temp)
            runner.archive_results(work, suite, presentation, destination)
            with zipfile.ZipFile(destination) as archive:
                self.assertIsNone(archive.testzip())
                names = archive.namelist()
                self.assertIn("Presentation/AHDC_Test6_200K_Corrected_T0_Default_v1_Results.pdf", names)
                self.assertIn("Native_Suite/Fit/Slices.csv", names)
                self.assertIn("Evidence/Fresh_CCDB_Snapshot.json", names)
                self.assertFalse(any("/Excluded/" in n or "/djl-cache/" in n or "/__pycache__/" in n for n in names))
                self.assertFalse(any(n.lower().endswith((".hipo", ".sqlite", ".db", ".jar", ".hipo.gz")) for n in names))
                manifest = json.loads(archive.read("EXPORT_MANIFEST.json"))
                self.assertEqual(manifest["source_records_used"], 200000)
                self.assertFalse(manifest["hipo_sqlite_runtime_included"])
                for name, item in manifest["files"].items():
                    data = archive.read(name)
                    self.assertEqual(item["bytes"], len(data))
                    self.assertEqual(item["sha256"], hashlib.sha256(data).hexdigest())

    def test_published_archive_recovers_before_work_complete_without_rebuild(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_archive_recovery_") as temp:
            work, suite, presentation, destination = export_fixture(temp)
            runner.archive_results(work, suite, presentation, destination)
            self.assertFalse((work / "COMPLETE.json").exists())
            self.assertTrue((work / "Export_Verified.json").is_file())
            before = (runner.sha(destination), destination.stat().st_mtime_ns)
            with mock.patch.object(runner, "atomic_json", side_effect=AssertionError("Unexpected archive rebuild")):
                runner.archive_results(work, suite, presentation, destination)
            self.assertEqual((runner.sha(destination), destination.stat().st_mtime_ns), before)

    def test_verified_unpublished_archive_recovers_after_rename_failure(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_archive_publish_") as temp:
            work, suite, presentation, destination = export_fixture(temp)
            rename = Path.rename
            def fail_publish(path, target):
                if Path(target) == destination:
                    raise OSError("synthetic publication interruption")
                return rename(path, target)
            with mock.patch.object(Path, "rename", new=fail_publish):
                with self.assertRaisesRegex(OSError, "synthetic publication interruption"):
                    runner.archive_results(work, suite, presentation, destination)
            saved = runner.read_json(work / "Export_Verified.json")
            temporary = Path(saved["temporary"])
            self.assertTrue(temporary.is_file())
            self.assertFalse(destination.exists())
            digest = runner.sha(temporary)
            runner.archive_results(work, suite, presentation, destination)
            self.assertEqual(runner.sha(destination), digest)
            self.assertFalse(temporary.exists())

    def test_unrecognized_existing_archive_is_rejected_and_preserved(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_archive_unknown_") as temp:
            work, suite, presentation, destination = export_fixture(temp)
            write_bytes(destination, b"unknown pre-existing archive bytes")
            before = destination.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "Unrecognized result archive"):
                runner.archive_results(work, suite, presentation, destination)
            self.assertEqual(destination.read_bytes(), before)
            self.assertFalse((work / "Export_Verified.json").exists())

    def test_changed_verified_archive_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_archive_changed_") as temp:
            work, suite, presentation, destination = export_fixture(temp)
            runner.archive_results(work, suite, presentation, destination)
            with destination.open("ab") as stream:
                stream.write(b"unapproved trailing change")
            with self.assertRaisesRegex(RuntimeError, "Verified export archive changed"):
                runner.archive_results(work, suite, presentation, destination)


class IndependentExportSchedulingTests(unittest.TestCase):
    def test_only_completed_recooks_are_discovered_while_next_cycle_is_partial(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_completed_recooks_") as temp:
            suite = Path(temp)
            write_json(suite / "CommonBaseline/COMPLETE.json", {"status": "COMPLETE"})
            write_json(suite / "CAUCHY/Iter3/Recook/COMPLETE.json", {"status": "COMPLETE"})
            write_json(suite / "CAUCHY/Iter4/Recook/attempt_001/Request.json", {"status": "RUNNING"})
            write_json(suite / "GAUSSIAN_PSF/Iter5/Fit/COMPLETE.json", {"status": "COMPLETE"})
            self.assertEqual(runner.completed_recooks(suite), [(None, None), ("CAUCHY", 3)])

    def test_pump_serializes_exports_and_keeps_other_ready_outputs_after_one_failure(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_pump_") as temp:
            work = Path(temp)
            suite = work / "suite"
            write_json(suite / "CommonBaseline/COMPLETE.json", {"status": "COMPLETE"})
            write_json(suite / "CAUCHY/Iter3/Recook/COMPLETE.json", {"status": "COMPLETE"})
            write_json(suite / "CAUCHY/Iter4/Recook/attempt_001/Request.json", {"status": "RUNNING"})
            processes, commands = [], []
            class Process:
                def __init__(self): self.code = None
                def poll(self): return self.code
            def launch(command, **kwargs):
                self.assertTrue(all(p.code is not None for p in processes), "A second automatic export was started concurrently")
                self.assertEqual(Path(command[2]).name, "snapshots.py")
                self.assertNotIn("--start", command)
                commands.append(command)
                processes.append(Process())
                return processes[-1]
            pump = runner.SnapshotPump(work, suite)
            with mock.patch.object(runner.subprocess, "Popen", side_effect=launch):
                pump.tick()
                pump.tick()
                self.assertEqual(len(commands), 1)
                self.assertIn("--baseline-only", commands[0])
                processes[0].code = 2
                pump.tick()
                self.assertEqual(len(commands), 2)
                self.assertEqual(commands[1][-4:], ["--method", "CAUCHY", "--iteration", "3"])
                write_json(work / "Exports/CAUCHY_Recook03/COMPLETE.json",
                           {"status": "COMPLETE", "results_zip": str(work / "CAUCHY_Recook03_Results.zip")})
                processes[1].code = 0
                pump.tick()
                self.assertFalse(pump.pending())
                self.assertIn("BASELINE", pump.failed)
                self.assertEqual(pump.completed, {("CAUCHY", 3)})
                self.assertEqual(len(commands), 2, "Partial Recook4 must not be exported")

    def test_busy_manual_export_is_deferred_and_reused_after_publication(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_busy_") as temp:
            work, suite = Path(temp), Path(temp) / "suite"
            write_json(suite / "CommonBaseline/COMPLETE.json", {"status": "COMPLETE"})
            proc = mock.Mock()
            proc.poll.return_value = 0
            pump = runner.SnapshotPump(work, suite)
            with mock.patch.object(runner.subprocess, "Popen", return_value=proc) as launch:
                pump.tick()
                pump.tick()
                self.assertEqual(launch.call_count, 1)
                self.assertFalse(pump.failed)
                self.assertTrue(pump.pending())
                pump.retry_after[(None, None)] = 0
                write_json(work / "Exports/BASELINE/COMPLETE.json",
                           {"status": "COMPLETE", "results_zip": str(work / "BASELINE_Results.zip")})
                pump.tick()
                pump.tick()
                self.assertEqual(launch.call_count, 2)
                self.assertFalse(pump.pending())

    def test_manual_export_does_not_call_native_preflight_or_start(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_manual_export_") as temp:
            work = Path(temp)
            (work / "Package_Snapshot").mkdir()
            suite = work / "suite"
            suite.mkdir()
            write_json(work / "Suite_Link.json", {"suite": str(suite)})
            exporter = SimpleNamespace(export_one=mock.Mock(return_value={"status": "COMPLETE", "results_zip": "synthetic.zip"}))
            with mock.patch.object(runner, "verify_package", return_value="same-manifest"), \
                 mock.patch.object(runner, "module", return_value=exporter), \
                 mock.patch.object(runner, "preflight", side_effect=AssertionError("Native preflight called")), \
                 mock.patch.object(runner, "start", side_effect=AssertionError("Native worker started")), \
                 mock.patch.object(runner.subprocess, "Popen", side_effect=AssertionError("Native subprocess started")):
                runner.export_completed({"work_directory": str(work)}, "CAUCHY", 3)
            exporter.export_one.assert_called_once_with(work, suite, method="CAUCHY", iteration=3, package=runner.HERE)

    def test_successful_manual_retry_clears_earlier_automatic_failure(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_export_manual_retry_") as temp:
            work, suite = Path(temp), Path(temp) / "suite"
            write_json(suite / "CommonBaseline/COMPLETE.json", {"status": "COMPLETE"})
            proc = mock.Mock()
            proc.poll.return_value = 2
            pump = runner.SnapshotPump(work, suite)
            with mock.patch.object(runner.subprocess, "Popen", return_value=proc) as launch:
                pump.tick()
                pump.tick()
                self.assertIn("BASELINE", pump.failed)
                pump.tick()
                self.assertEqual(launch.call_count, 1, "Do not spin on an unrepaired error")
                write_json(work / "Exports/BASELINE/COMPLETE.json",
                           {"status": "COMPLETE", "results_zip": str(work / "BASELINE_Results.zip")})
                proc.poll.return_value = 0
                pump.tick()
                pump.tick()
                self.assertFalse(pump.failed)
                self.assertEqual(pump.completed, {(None, None)})
                self.assertEqual(launch.call_count, 2)

    def test_invalid_export_selections_stop_before_configuration_or_native_work(self):
        with mock.patch.object(runner, "load_configuration", side_effect=AssertionError("Configuration accessed")):
            for argv in (["--export"], ["--export", "--method", "CAUCHY"],
                         ["--export", "--baseline", "--iteration", "3"],
                         ["--start", "--method", "CAUCHY", "--iteration", "3"],
                         ["--export", "--method", "CAUCHY", "--iteration", "6"]):
                with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as error:
                        runner.main(argv)
                    self.assertEqual(error.exception.code, 2)


class CompletedEvidenceSealTests(unittest.TestCase):
    def test_seal_protects_compact_sidecars_without_reading_detector_binary(self):
        controller = runner.module(PACKAGE / runner.WORKFLOW_REL / "controller.py", "synthetic_compact_seal_controller")
        with tempfile.TemporaryDirectory(prefix="synthetic_completed_seal_") as temp:
            stage = Path(temp) / "Recook"
            attempt = stage / "attempt_001"
            write_json(attempt / "RECON_COMPLETE.json", {"status": "synthetic"})
            write_json(attempt / "COUNT_COMPLETE.json", {"status": "synthetic"})
            write_bytes(attempt / "Native.log", b"Closed native synthetic log\n")
            write_bytes(attempt / "Native_Tables/t0.tsv", b"1\t11\t1\t4.0\n")
            write_bytes(attempt / "Recook.hipo", b"Never open this detector file in a compact seal")
            write_bytes(attempt / "private.sqlite", b"Never open this database in a compact seal")
            original_sha = controller.sha
            def compact_sha(path):
                self.assertNotIn(Path(path).suffix, (".hipo", ".sqlite"))
                return original_sha(path)
            with mock.patch.object(controller, "sha", side_effect=compact_sha):
                controller.mark_complete(stage, {"attempt": str(attempt)})
            complete = runner.read_json(stage / "COMPLETE.json")
            evidence = complete["compact_evidence_sha256"]
            self.assertEqual(set(evidence), {"RECON_COMPLETE.json", "COUNT_COMPLETE.json", "Native.log", "Native_Tables/t0.tsv"})
            self.assertEqual(evidence["Native.log"], runner.sha(attempt / "Native.log"))
            write_bytes(attempt / "Native.log", b"Altered after completion\n")
            self.assertNotEqual(evidence["Native.log"], runner.sha(attempt / "Native.log"))


if __name__ == "__main__":
    unittest.main()
