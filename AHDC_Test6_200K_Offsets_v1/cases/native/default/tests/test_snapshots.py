"""Independent completed-recook exports; every detector-like input is synthetic.

Most tests use the real scoped Study reader with a labelled lightweight mock
renderer. Separate integration evidence runs the actual PDF renderer. No native
calibration, reconstruction, source-HIPO lookup or CCDB access occurs here.
"""
import contextlib
import copy
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
import zipfile

PACKAGE = Path(__file__).resolve().parents[1]


def import_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshots = import_module(PACKAGE / "snapshots.py", "native_snapshot_tests")
fixtures = import_module(PACKAGE / "tests/test_report.py", "native_snapshot_report_fixtures")


def fixture(root):
    root = Path(root)
    work = root / "work"
    suite = fixtures.fixture(work / "Native_Suite")
    state = snapshots.read_json(suite / "Suite.json")
    context = {key: state[key] for key in snapshots.CONTEXT_FIELDS}
    code = suite / "Code"
    code.mkdir()
    snapshots.atomic_json(code / "Study.json", {"synthetic_only": True, **state["study"]})
    snapshots.atomic_json(code / "SHA256.json", {"Study.json": snapshots.sha(code / "Study.json")})
    snapshots.atomic_json(work / "Source_Identity.json", {"sha256": "d" * 64, "used_records": snapshots.SOURCE_RECORDS,
                           "expected_source_records": 637024,
                           "stat": {"bytes": 456},
                           "path": str(root / "rec_clas_022522.evio.00000-00009.NoDup400K.hipo"), "synthetic_only": True})
    snapshots.atomic_json(work / "Suite_Link.json", {"suite": str(suite)})
    # Mirror the existing chosen-count completion link without native files.
    for stage in [suite / "CommonBaseline"] + [suite / model / f"Iter{n}/Recook" for model in snapshots.MODELS for n in range(1, 6)]:
        cp = snapshots.read_json(stage / "COMPLETE.json")
        analysis = Path(cp["analysis_dir"])
        count = analysis.parent
        snapshots.atomic_json(count / "Count_Request.json", {**context, "synthetic_only": True,
                               "source": str(Path(cp["attempt"]) / "Recook.hipo"), "expected_records": snapshots.SOURCE_RECORDS})
        (count / "Export").mkdir()
        snapshots.atomic_json(count / "Export/Export.json", {"status": "COUNT_EXPORT_COMPLETE", "synthetic_only": True})
        seals = {"Analysis/" + name: digest for name, digest in cp["analysis_sha256"].items()}
        seals.update({name: snapshots.sha(count / name) for name in ("Count_Request.json", "Export/Export.json")})
        snapshots.atomic_json(count / "ANALYSIS_COMPLETE.json", {**context, "status": "ANALYSIS_COMPLETE",
                               "analysis_sha256": cp["analysis_sha256"], "evidence_sha256": seals})
        # These files must never be opened by an export.
        (Path(cp["attempt"]) / "Recook.hipo").write_bytes(b"synthetic excluded HIPO")
    (suite / "CAUCHY/Iter2/Calibration/attempt_001/private.sqlite").write_bytes(b"synthetic excluded SQLite")
    package = root / "package"
    package.mkdir()
    files = ("report.py", "requirements-presentation.txt", "inputs/" + snapshots.T0_FILE)
    (package / "inputs").mkdir()
    for name in files:
        shutil.copy2(PACKAGE / name, package / name)
    snapshots.atomic_json(package / "CHECKSUMS.json", {"version": snapshots.VERSION,
                           "files": {name: snapshots.sha(package / name) for name in files}})
    return work, suite, package


def fast_render(package, suite, selections, output):
    """Real completed/scoped Study parsing; only page drawing is mocked."""
    report = import_module(package / "report.py", "scoped_snapshot_fixture_renderer")
    study = report.Study(suite, selections=selections)
    output = Path(output)
    output.mkdir(parents=True)
    (output / snapshots.PDF_NAME).write_bytes(b"%PDF-1.4\n%SYNTHETIC MOCK RENDERER ONLY\n")
    snapshots.atomic_json(output / "Numerical_Summary.json", {"synthetic_only": True, "mock_renderer": True,
                           "selections": selections, "counts": study.count_rows, "residuals": study.layer_rows})
    files = {p.name: {"sha256": snapshots.sha(p), "bytes": p.stat().st_size} for p in output.iterdir() if p.is_file()}
    snapshots.atomic_json(output / "REPORT_COMPLETE.json", {"status": "REPORT_COMPLETE", "synthetic_only": True, "pages": 1, "files": files})
    return study, {"pages": 1, "synthetic_only": True, "mock_renderer": True}


def make_only_cauchy_two_complete(suite):
    for model in ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT"):
        shutil.rmtree(suite / model)
    for n in (4, 5):
        shutil.rmtree(suite / "CAUCHY" / f"Iter{n}")
    for stage in ("Fit", "Calibration", "Recook"):
        (suite / "CAUCHY/Iter3" / stage / "COMPLETE.json").unlink()
    (suite / "CAUCHY/Iter3/Recook/attempt_001/Native.log").write_text("ACTIVE NEXT RECOOK; DO NOT READ\n")


@contextlib.contextmanager
def forbid_heavy_or_active_reads(active=None):
    original = Path.open
    def checked(path, mode="r", *args, **kwargs):
        if "r" in mode or "+" in mode:
            low = str(path).lower()
            if low.endswith((".hipo", ".sqlite", ".jar", ".db")):
                raise AssertionError("Exporter opened a forbidden detector/runtime/database file: " + str(path))
            if active is not None and Path(path).resolve().is_relative_to(Path(active).resolve()):
                raise AssertionError("Exporter opened an uncompleted later stage: " + str(path))
        return original(path, mode, *args, **kwargs)
    with mock.patch.object(Path, "open", new=checked):
        yield


class SnapshotTests(unittest.TestCase):
    def test_snapshot_rejects_wrong_table(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            st = snapshots.read_json(suite / "Suite.json")
            snapshots.atomic_json(suite / "Suite.json", dict(st, t0_input_sha256="0"*64))
            with self.assertRaisesRegex(RuntimeError, "different t0"):
                snapshots.export_one(work, suite, package=package)
            self.assertFalse(snapshots.destination_path(work).exists())

    def test_snapshot_rejects_bad_input_identity(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            marker = work / "Source_Identity.json"
            identity = snapshots.read_json(marker)
            for change in (dict(path="relative.hipo"), dict(stat={"bytes": 0}),
                           dict(path="/tmp/not-a-hipo.tsv"), dict(path="/tmp/../other.hipo"),
                           dict(expected_source_records=199999), dict(expected_source_records=None),
                           dict(used_records=199_999), dict(used_records=200_001),
                           dict(sha256="malformed")):
                snapshots.atomic_json(marker, dict(identity, **change))
                with forbid_heavy_or_active_reads(), self.assertRaisesRegex(RuntimeError, "Source identity"):
                    snapshots.export_one(work, suite, package=package)
                self.assertFalse(snapshots.destination_path(work).exists())

    def test_snapshot_carries_input_name_and_measured_total(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_alternate_") as root:
            work, suite, package = fixture(root)
            marker = work / "Source_Identity.json"
            identity = snapshots.read_json(marker)
            snapshots.atomic_json(marker, dict(identity, path=str(Path(root) / "alternate.hipo"),
                                              expected_source_records=200000))
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render), forbid_heavy_or_active_reads():
                result = snapshots.export_one(work, suite, package=package)
            with zipfile.ZipFile(result["results_zip"]) as archive:
                selected = json.loads(archive.read("selection.json"))
                self.assertEqual(selected["source_file"], "alternate.hipo")
                self.assertEqual(selected["source_records_total"], 200000)
                self.assertIn("alternate.hipo", archive.read("README_SNAPSHOT.md").decode())

    def test_baseline_only_does_not_require_any_branch(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            for model in snapshots.MODELS:
                shutil.rmtree(suite / model)
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render), forbid_heavy_or_active_reads():
                result = snapshots.export_one(work, suite, package=package)
            self.assertEqual(result["status"], "COMPLETE")
            with zipfile.ZipFile(result["results_zip"]) as archive:
                names = archive.namelist()
                self.assertFalse(any(n.startswith("Native_Suite/" + model) for n in names for model in snapshots.MODELS))
                selected = json.loads(archive.read("selection.json"))
                self.assertEqual(selected["selections"], {})
                self.assertEqual(selected["distance"], "doca - residual")
                self.assertEqual(selected["version"], snapshots.VERSION)
                self.assertEqual(selected["source_records_used"], 200_000)
                self.assertEqual(selected["source_records_total"], 637024)
                self.assertEqual(selected["source_file"], "rec_clas_022522.evio.00000-00009.NoDup400K.hipo")
                self.assertEqual(selected["wire_skim"], "Run022522_Test6_200K_Offsets_v1_Wires_ADCgt500.hipo")
                self.assertIn("Test 6 D", archive.read("README_SNAPSHOT.md").decode())
                manifest = json.loads(archive.read("EXPORT_MANIFEST.json"))
                self.assertEqual(manifest["source_records_used"], 200_000)
                self.assertEqual(manifest["context"]["source_bytes"], 456)
                self.assertEqual(manifest["context"]["source_records_total"], 637024)
                self.assertEqual(selected["t0_file"], snapshots.T0_FILE)
                self.assertEqual(selected["t0_file_role"], "verification_only")
                self.assertEqual(selected["t0_source"], "production_ccdb")
                self.assertEqual(selected["study_id"], snapshots.STUDY_ID)
                self.assertEqual(hashlib.sha256(archive.read("Macro/inputs/" + snapshots.T0_FILE)).hexdigest(), snapshots.T0_SHA256)
                self.assertIn("T0 default", archive.read("README_SNAPSHOT.md").decode())
                self.assertIn("Macro/inputs/" + snapshots.T0_FILE, names)
                self.assertIn("Presentation/" + snapshots.PDF_NAME, names)
                self.assertIn("--baseline-only", selected["portable_rerender_command"])

    def test_iteration_two_exports_while_three_runs_and_relocates(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            make_only_cauchy_two_complete(suite)
            active = suite / "CAUCHY/Iter3"
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render), forbid_heavy_or_active_reads(active):
                result = snapshots.export_one(work, suite, "CAUCHY", 2, package)
            self.assertEqual(result["selections"], {"CAUCHY": [1, 2]})
            with zipfile.ZipFile(result["results_zip"]) as archive:
                names = archive.namelist()
                self.assertTrue(any("CAUCHY/Iter1/Recook/" in n for n in names))
                self.assertTrue(any("CAUCHY/Iter2/Calibration/" in n for n in names))
                self.assertFalse(any("CAUCHY/Iter3/" in n for n in names))
                self.assertFalse(any(n.lower().endswith((".hipo", ".sqlite", ".jar", ".db")) for n in names))
                manifest = json.loads(archive.read("EXPORT_MANIFEST.json"))
                self.assertEqual(manifest["original_suite"], str(suite))
                self.assertIn("Native_Suite/Suite.json", manifest["files"])
                extracted = Path(root) / "extracted"
                archive.extractall(extracted)
            # Portable rerender must work after the original suite is unavailable.
            suite.rename(suite.with_name("Original_Removed_From_Path"))
            report = import_module(extracted / "Macro/report.py", "portable_scoped_snapshot_report")
            with forbid_heavy_or_active_reads():
                study = report.Study(extracted / "Native_Suite", selections={"CAUCHY": [1, 2]})
            self.assertEqual(set(study.data), {"BASELINE", "CAUCHY:1", "CAUCHY:2"})

    def test_later_snapshots_need_only_previous_and_current_cycles(self):
        for current in (3, 5):
            with self.subTest(iteration=current), tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
                work, suite, package = fixture(root)
                selected = [current - 1, current]
                for model in ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT"):
                    shutil.rmtree(suite / model)
                omitted = [n for n in range(1, 6) if n not in selected]
                for n in omitted:
                    shutil.rmtree(suite / "CAUCHY" / f"Iter{n}")
                with mock.patch.object(snapshots, "render_report", side_effect=fast_render), forbid_heavy_or_active_reads():
                    result = snapshots.export_one(work, suite, "CAUCHY", current, package)
                self.assertEqual(result["selections"], {"CAUCHY": selected})
                with zipfile.ZipFile(result["results_zip"]) as archive:
                    self.assertFalse(any(f"CAUCHY/Iter{n}/" in name for name in archive.namelist() for n in omitted))

    def test_manual_reexport_reuses_bytes_and_does_not_redraw(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            make_only_cauchy_two_complete(suite)
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render):
                first = snapshots.export_one(work, suite, "CAUCHY", 2, package)
            archive = Path(first["results_zip"])
            before = (snapshots.sha(archive), archive.stat().st_mtime_ns, snapshots.receipt_path(work, "CAUCHY", 2).read_bytes())
            (suite / "CAUCHY/Iter3/Recook/attempt_001/Native.log").write_text("LATER JOB HAS ADVANCED\n")
            with mock.patch.object(snapshots, "render_report", side_effect=AssertionError("Unexpected redraw")):
                again = snapshots.export_one(work, suite, "CAUCHY", 2, package)
            self.assertTrue(again["reused"])
            self.assertEqual(before, (snapshots.sha(archive), archive.stat().st_mtime_ns, snapshots.receipt_path(work, "CAUCHY", 2).read_bytes()))

    def test_uncompleted_requested_recook_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            (suite / "CAUCHY/Iter3/Recook/COMPLETE.json").unlink()
            with self.assertRaisesRegex(RuntimeError, "Missing declared snapshot evidence"):
                snapshots.export_one(work, suite, "CAUCHY", 3, package)
            self.assertFalse(snapshots.destination_path(work, "CAUCHY", 3).exists())

    def test_changed_compact_sidecar_or_numerical_seal_is_rejected(self):
        for relative in ("CAUCHY/Iter2/Calibration/attempt_001/Plan_Status.csv",
                         "CAUCHY/Iter2/Recook/attempt_001/CountAttempts/attempt_001/Analysis/selected_hits.tsv.gz"):
            with self.subTest(file=relative), tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
                work, suite, package = fixture(root)
                with (suite / relative).open("ab") as stream:
                    stream.write(b"changed")
                with self.assertRaisesRegex(RuntimeError, "Completed compact evidence changed"):
                    snapshots.export_one(work, suite, "CAUCHY", 2, package)
                self.assertFalse(snapshots.destination_path(work, "CAUCHY", 2).exists())

    def test_per_export_lock_returns_in_progress_without_native_lock(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            checkpoint = snapshots.receipt_path(work, "CAUCHY", 2).parent
            checkpoint.mkdir(parents=True)
            with (checkpoint / "Export.lock").open("a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = snapshots.export_one(work, suite, "CAUCHY", 2, package)
                self.assertEqual(result["status"], "IN_PROGRESS")
                self.assertFalse(snapshots.receipt_path(work, "CAUCHY", 2).exists())
            self.assertFalse((work / "Worker.lock").exists())

    def test_published_zip_recovers_before_completion_receipt(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            complete = snapshots.receipt_path(work, "CAUCHY", 2)
            original = snapshots.atomic_json
            def interrupted(path, value):
                if Path(path) == complete:
                    raise OSError("synthetic post-publication interruption")
                return original(path, value)
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render), mock.patch.object(snapshots, "atomic_json", side_effect=interrupted):
                with self.assertRaisesRegex(OSError, "post-publication"):
                    snapshots.export_one(work, suite, "CAUCHY", 2, package)
            destination = snapshots.destination_path(work, "CAUCHY", 2)
            digest = snapshots.sha(destination)
            self.assertFalse(complete.exists())
            with mock.patch.object(snapshots, "render_report", side_effect=AssertionError("Unexpected redraw")):
                result = snapshots.export_one(work, suite, "CAUCHY", 2, package)
            self.assertTrue(result["recovered"])
            self.assertEqual(snapshots.sha(destination), digest)

    def test_unpublished_sealed_zip_recovers_without_redraw(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render), mock.patch.object(snapshots, "publish_archive", side_effect=OSError("synthetic publication interruption")):
                with self.assertRaisesRegex(OSError, "publication interruption"):
                    snapshots.export_one(work, suite, "CAUCHY", 2, package)
            sealed = snapshots.read_json(snapshots.receipt_path(work, "CAUCHY", 2).parent / "SEALED.json")
            self.assertTrue(Path(sealed["temporary_zip"]).is_file())
            with mock.patch.object(snapshots, "render_report", side_effect=AssertionError("Unexpected redraw")):
                result = snapshots.export_one(work, suite, "CAUCHY", 2, package)
            self.assertEqual(result["results_zip_sha256"], sealed["results_zip_sha256"])

    def test_unrecognized_or_changed_zip_is_not_overwritten(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            destination = snapshots.destination_path(work, "CAUCHY", 2)
            destination.parent.mkdir()
            destination.write_bytes(b"unrecognized archive")
            with self.assertRaisesRegex(RuntimeError, "Unrecognized snapshot ZIP"):
                snapshots.export_one(work, suite, "CAUCHY", 2, package)
            self.assertEqual(destination.read_bytes(), b"unrecognized archive")
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            with mock.patch.object(snapshots, "render_report", side_effect=fast_render):
                result = snapshots.export_one(work, suite, "CAUCHY", 2, package)
            destination = Path(result["results_zip"])
            destination.chmod(0o644)
            with destination.open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(RuntimeError, "Completed snapshot archive changed"):
                snapshots.export_one(work, suite, "CAUCHY", 2, package)

    def test_completed_discovery_ignores_uncompleted_later_stage(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_snapshot_") as root:
            work, suite, package = fixture(root)
            make_only_cauchy_two_complete(suite)
            self.assertEqual([(x["method"], x["iteration"]) for x in snapshots.available_exports(suite)],
                             [(None, None), ("CAUCHY", 1), ("CAUCHY", 2)])
            self.assertEqual(snapshots.completed_exports(work), [])


if __name__ == "__main__":
    unittest.main()
