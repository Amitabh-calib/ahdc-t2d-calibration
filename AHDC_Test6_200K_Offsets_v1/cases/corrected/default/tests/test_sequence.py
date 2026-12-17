"""Local Test 4 checks. Use real process locks and branch sequencing with stand-in native stages."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import run
WF = ROOT / run.WORKFLOW_REL
ctl = run.module(WF / "controller.py", "test6_sequence")
REF = WF / "Test4_Baseline_Reference.tsv"


class TestSequence(unittest.TestCase):
    def test_baseline_matches_both_prior_tables(self):
        ctl.verify_test4_starting_table(REF)
        self.assertEqual(run.sha(REF), run.BASELINE_SHA)
        with tempfile.TemporaryDirectory() as root:
            table = Path(root) / "start.tsv"
            rows = ctl.read_tsv(REF)[::-1]
            ctl.write_tsv(table, rows)
            ctl.verify_test4_starting_table(table)
            for column, value in [("t2_width", "9.999"), ("p2_slope", "1.234567"), ("t1_x0", "33")]:
                ctl.write_tsv(table, [dict(rows[0], **{column: value})] + rows[1:])
                with self.assertRaises(RuntimeError):
                    ctl.verify_test4_starting_table(table)

    def test_install_and_freeze(self):
        cli = run.helpers().native_cli
        cli.verify_manifest(WF)
        cfg = run.helpers().config_from_dict(run.load_configuration()["runtime"])
        with tempfile.TemporaryDirectory() as d:
            c = Path(d) / "template"
            shutil.copytree(WF, c)
            policy = run.read_json(c / "Execution_Policy.json")
            setup = Path(d) / "Setup_Ready.json"
            run.atomic_json(setup, {"schema":"AHDC_TEST6_200K_SETUP_V1", "status":"SETUP_VERIFIED",
                "records":200000, "duplicates_in_prefix":0, "case_manifests":{run.VERSION:run.verify_package()},
                "overlay_receipt":"/synthetic/not_used", "overlay_receipt_sha256":"a"*64,
                "fixed_fallback_cutoff":"12/15/2026-12:00:00"})
            policy["setup_receipt"] = str(setup)
            run.atomic_json(c / "Execution_Policy.json", policy)
            cli.configure_copy(c, cfg)
            identity = cli.engine_identity(c, "ordinary")
            self.assertEqual(identity["STUDY_SHA256"], ctl.STUDY_SHA256)
            self.assertEqual(identity["ROOT_NAME"], "NativeFit_Test6_200K_Corrected_T0_Default")
            frozen = run.snapshot(d, run.verify_package())
            self.assertEqual(frozen, run.snapshot(d, run.verify_package()))
            self.assertEqual(run.sha(frozen / "inputs/T0_Default_Reference.tsv"), run.T0_SHA)
            (frozen / "inputs/T0_Default_Reference.tsv").write_text("changed")
            with self.assertRaises(RuntimeError):
                run.snapshot(d, run.verify_package())

    def test_native_invalid_t2d_retains_previous_layer(self):
        import csv
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fields = ["group", "native_valid", "usable_for_recook", "fixed_unchanged",
                      "all_returned_parameters_finite"] + list(ctl.FREE)
            def build(bad=False):
                with (root / "T2D.csv").open("w", newline="") as fh:
                    out = csv.writer(fh)
                    out.writerow(fields)
                    for g in ctl.GROUP_LAYER:
                        valid = g != "SL1_L1"
                        out.writerow([g, valid, valid or bad, True, True] + [0.5] * len(ctl.FREE))
                return ctl.build_plan(REF, root / "T2D.csv", root / "out.tsv", root / "status.csv")
            self.assertEqual(build()["valid_layers"], 7)
            for before, after in zip(ctl.read_tsv(REF), ctl.read_tsv(root / "out.tsv")):
                if before["layer"] == "11":
                    self.assertEqual(before, after)
                else:
                    self.assertTrue(all(float(after[col]) == 0.5 for col in ctl.FREE))
                self.assertEqual(float(after["t2_width"]), 10.0)
            with self.assertRaises(RuntimeError):
                build(True)

    def test_parallel_workers_follow_their_own_recooks_and_resume(self):
        # Only native I/O, fitting and heavy reconstruction are replaced. The
        # controller coordinates real detached processes, locks and receipts.
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            root = Path(d).resolve() / ctl.ROOT_NAME
            root.mkdir()
            wire = root / ctl.WIRE_SKIM
            wire.write_text("synthetic")
            with patch.object(ctl, "check_native"), patch.object(ctl, "verify_source", return_value=wire):
                suite = ctl.init_suite(root)
            c = suite / "Code"
            ctl.verify_suite(suite)
            start = suite / "StartingCalibration"
            start.mkdir()
            fixture = start / "baseline"
            fixture.write_text("synthetic")
            ctl.write_json(start / "COMPLETE.json", dict(sqlite=str(fixture), table=str(fixture),
                           active_cutoff="0", sqlite_sha256=ctl.sha(fixture), table_sha256=ctl.sha(fixture)))
            baseline = suite / "CommonBaseline"
            baseline.mkdir()
            (baseline / "COMPLETE.json").write_text("{}")
            driver = c / "fixture_driver.py"
            driver.write_text(DRIVER)
            popen = subprocess.Popen
            processes = []
            def launch(args, **kwargs):
                argv = [str(driver) if x == str(c / "controller.py") else x for x in args]
                proc = popen(argv, **kwargs)
                processes.append(proc)
                return proc
            try:
                with patch.object(ctl.subprocess, "Popen", side_effect=launch), patch.object(ctl, "require_crosscase_baseline", return_value={"fixture_only":True}):
                    first = ctl.launch_workers(suite, ctl.MODELS)
                    self.assertEqual(len({q["pid"] for q in first}), 3)
                    end = time.monotonic() + 15
                    while not all((suite / m / "ready").exists() for m in ctl.MODELS):
                        if time.monotonic() > end:
                            self.fail("Workers failed to overlap " + str([(suite / m / "Branch.log").read_text()[-500:] for m in ctl.MODELS]))
                        time.sleep(0.025)
                    self.assertEqual(ctl.launch_workers(suite, ctl.MODELS), [])
                    (suite / "release").touch()
                    for proc in processes:
                        self.assertEqual(proc.wait(timeout=12), 0)
                    for model in ctl.MODELS:
                        result = ctl.read_json(suite / model / "BRANCH_COMPLETE.json")
                        self.assertEqual(result["completed_through_iteration"], 5)
                        self.assertEqual([r["recook"]["input"] for r in result["iterations"]],
                                         ["baseline"] + [model + str(i) for i in range(1,5)])
                    self.assertEqual(ctl.launch_workers(suite, ctl.MODELS), [])
                    self.assertEqual(len(processes), 3)
            finally:
                (suite / "release").touch()
                for proc in processes:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(timeout=10)


DRIVER = """
from pathlib import Path
import controller as c
import time
c.runtime_check = lambda: None
c.require_crosscase_baseline = lambda *args: {"fixture_only":True}
c.verify_source = lambda root: root / c.WIRE_SKIM
c.package_safely = lambda *args: None
c.run_common_baseline = lambda *args: 'baseline'
c.analysis_paths = lambda previous: previous['output'] if isinstance(previous, dict) else previous

def fit(branch, i, model, previous, db, table, *args):
    assert table.name == db.name == previous
    assert previous == ('baseline' if i == 1 else model + str(i-1))
    if i == 1:
        (branch/'ready').touch()
        end = time.monotonic() + 20
        while not (branch.parent/'release').is_file():
            assert time.monotonic() < end
            time.sleep(0.02)
    return {'input':previous}

def calibrate(branch, i, fit, db, table, cutoff, *args):
    assert cutoff == str(i-1)
    name = branch.name + str(i)
    return dict(table=name,sqlite=name,active_cutoff=str(i),prior=fit['input'])

def cook(branch, i, cal, wire, code, root, model):
    assert wire == root/c.WIRE_SKIM
    return dict(input=cal['prior'],output=cal['table'])

c.run_fit = fit
c.run_calibration = calibrate
c.run_recook = cook
c.main()
"""
