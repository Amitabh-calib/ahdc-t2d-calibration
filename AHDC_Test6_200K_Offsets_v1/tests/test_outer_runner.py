"""Contracts for detached study isolation, read-only status and setup binding."""
from pathlib import Path
import hashlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

PACK = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('test6_outer_under_test', PACK / 'run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class ParentContracts(unittest.TestCase):
    def test_six_unique_work_directories_and_fixed_source(self):
        found = set()
        for arm in runner.ARMS:
            for case in runner.CASES:
                q = runner.case_config(arm, case)
                self.assertEqual(q['records'], 200000)
                self.assertTrue(q['input_hipo'].endswith('/rec_clas_022522.evio.00000-00009.NoDup400K.hipo'))
                self.assertEqual(q['baseline_t2_width_ns'], 10)
                self.assertEqual(q['iterations_per_branch'], 5)
                self.assertEqual(q['models'], list(runner.MODELS))
                self.assertNotIn(q['work_directory'], found)
                found.add(q['work_directory'])
                self.assertNotIn('400K_Correction_Test', q['work_directory'])
        self.assertEqual(len(found), 6)

    def test_read_only_status_creates_no_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(runner, 'RUN', Path(tmp)), patch.object(runner.subprocess, 'run') as child:
                runner.status(runner.ARMS)
                self.assertEqual(child.call_count, 6)
                for call in child.call_args_list:
                    self.assertEqual(call.args[0][-1], '--status')
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_lock_prevents_duplicate_coordinator(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Worker.lock'
            first = runner.lock(path)
            self.assertIsNotNone(first)
            self.assertIsNone(runner.lock(path))
            self.assertTrue(runner.active(path))
            first.close()
            self.assertFalse(runner.active(path))

    def test_atomic_json_rejects_nonfinite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.json'
            runner.save(path, {'value': 3})
            with self.assertRaises(ValueError):
                runner.save(path, {'value': float('nan')})
            self.assertEqual(runner.read(path), {'value': 3})

    def test_source_stat_detects_content_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'source'
            p.write_bytes(b'first')
            a = runner.stat_identity(p)
            replacement = Path(tmp) / 'replacement'
            replacement.write_bytes(b'first')
            replacement.replace(p)
            self.assertNotEqual(a, runner.stat_identity(p))

    def test_input_tables_exact_supplied_bytes(self):
        for name, expected in [
            ('T0(Peak-60).txt', 'f38601bbcd6c0e40a5ace429fcc870773b59303d292b129bbdb408848f318f6b'),
            ('T0(75P-40).txt', '15ce15802a8c64b14a899edc43b792176411e76fbc28f47895c593bd9cb74b96')]:
            self.assertEqual(runner.sha(PACK / 'Inputs' / name), expected)

    def test_no_detector_input_required_for_package_integrity(self):
        with patch.object(runner, 'basic_check', side_effect=AssertionError('Must not inspect farm')):
            self.assertEqual(len(runner.verify_package()), 64)

    def test_failed_command_preserves_log_and_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'Failure.log'
            with patch.object(runner, 'RUN', Path(tmp)):
                with self.assertRaisesRegex(RuntimeError, 'Stage failed'):
                    runner.run_logged([sys.executable, '-c', 'print("fixture failure");raise SystemExit(7)'], log)
            self.assertIn('fixture failure', log.read_text())

    def test_sigterm_cleans_active_setup_child(self):
        # Actual processes exercise the new coordinator's interruption path.
        # No native runtime, HIPO, CCDB or case worker is used.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            harness = root / 'harness.py'
            harness.write_text('''import importlib.util,os,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('fixture_runner',sys.argv[1])
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
r.RUN=Path(sys.argv[2]);r.verify_package=lambda:'0'*64;r.basic_check=lambda:None
job=r.job_dir('Native');job.mkdir()
r.save(job/'Job_Request.json',{'package_manifest_sha256':'0'*64})
held=r.lock(job/'Worker.lock')
def setup(package_sha,update):
    code="import os,sys,time;from pathlib import Path;Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(60)"
    r.run_logged([sys.executable,'-c',code,r.RUN/'child.pid'],r.RUN/'Child.log',update=update)
r.prepare_setup=setup
raise SystemExit(r.worker('Native',held.fileno()))
''')
            with (root / 'Harness.log').open('w') as stream:
                proc = subprocess.Popen([sys.executable, '-B', str(harness), str(PACK / 'run.py'), str(root)],
                                        stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    deadline = time.monotonic() + 10
                    while not (root / 'child.pid').exists() and time.monotonic() < deadline and proc.poll() is None:
                        time.sleep(0.05)
                    self.assertTrue((root / 'child.pid').exists(), (root / 'Harness.log').read_text())
                    child = int((root / 'child.pid').read_text())
                    proc.send_signal(signal.SIGTERM)
                    self.assertEqual(proc.wait(timeout=12), 2)
                    with self.assertRaises(ProcessLookupError):
                        os.kill(child, 0)
                    state = json.loads((root / (runner.NAME + '_Native_job') / 'Status.json').read_text())
                    self.assertEqual(state['status'], 'FAILED')
                    self.assertIn('interrupted by signal', state['error'])
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()


if __name__ == '__main__':
    unittest.main()
