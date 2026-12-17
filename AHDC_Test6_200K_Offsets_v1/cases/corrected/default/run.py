#!/usr/bin/env python3
"""Prepare the authorized input sample and run the existing native T2D workflow.

This file manages files, processes and receipts. Native fitting, reconstruction,
hit selection and T2D arithmetic live in the reviewed vendored workflow.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import shlex
import socket
import subprocess
import sys
import time
import traceback
import zipfile
from datetime import datetime, timezone

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
VERSION = "AHDC_Test6_200K_Corrected_T0_Default_v1"
MODELS = ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT", "CAUCHY")
T0_SHA = "2985862f81008840c07af91db8896619ece5ce51195b1ddd187a3bde5d740973"
BASELINE_SHA = "c70b1d30b2893af9f258fb5d0fea46e172c27001393c132afea91835f1f35d95"
SKIM_NAME = "Run022522_Test6_200K_Offsets_v1_Wires_ADCgt500.hipo"
SOURCE_NAME = "rec_clas_022522.evio.00000-00009.NoDup400K.hipo"
SHARED_NAME = "AHDC_Test6_200K_Offsets_v1_shared"
TEST3_REL = Path("vendor/ahdc_nativefit_test3")
WORKFLOW_REL = TEST3_REL / "vendor/clas12-ahdc-calibration/suites/alert/ahdc/src/main/resources/workflows/ordinary"


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def say(message):
    print(now() + "  " + message, flush=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def optional_json(path):
    return read_json(path) if Path(path).is_file() else {}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp." + str(os.getpid()))
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def stat_identity(path):
    s = Path(path).stat()
    return {"bytes": s.st_size, "mtime_ns": s.st_mtime_ns, "ctime_ns": s.st_ctime_ns,
            "device": s.st_dev, "inode": s.st_ino}


def safe_file(base, relative):
    base = Path(base).resolve()
    rel = Path(relative)
    need(not rel.is_absolute() and rel.parts and ".." not in rel.parts, "Unsafe manifest path: " + str(rel))
    target = base / rel
    need(base in target.resolve().parents and target.is_file(), "Missing package/evidence file: " + str(target))
    for item in (target,) + tuple(target.parents):
        if item == base:
            break
        need(not item.is_symlink(), "Symbolic link in committed evidence: " + str(item))
    return target


def verify_package(directory=HERE):
    directory = Path(directory)
    record = read_json(directory / "CHECKSUMS.json")
    need(record.get("version") == VERSION, "Package version differs; extract the complete release ZIP")
    files = record.get("files", {})
    required = {"InputInfo.java", "input_info.py", "run.py", "run.csh", "configuration.json", "report.py", "snapshots.py", "inputs/T0_Default_Reference.tsv",
                str(WORKFLOW_REL / "T0Support.py"), str(WORKFLOW_REL / "T0_Config.json"),
                str(WORKFLOW_REL / "T0_Input.txt"), str(WORKFLOW_REL / "SHA256.json")}
    need(required.issubset(files), "Package manifest is incomplete")
    for relative, expected in files.items():
        need(sha(safe_file(directory, relative)) == expected, "Package file changed: " + relative)
    need(sha(directory / "inputs/T0_Default_Reference.tsv") == T0_SHA, "T0 default reference changed")
    need(sha(directory / WORKFLOW_REL / "T0_Input.txt") == T0_SHA, "Native T0 default reference differs")
    need(sha(directory / WORKFLOW_REL / "Test4_Baseline_Reference.tsv") == BASELINE_SHA,
         "The starting T2D reference differs from the two previous Test 4 baselines")
    return sha(directory / "CHECKSUMS.json")


def load_configuration(directory=HERE):
    q = read_json(Path(directory) / "configuration.json")
    expected = {"baseline_reference_sha256": BASELINE_SHA, "baseline_t2_width_ns": 10, "schema_version": 1, "name": VERSION, "run": 22522,
                "records": 200000, "source_records": None, "source_bytes": None,
                "residual_mode": "ordinary", "iterations_per_branch": 5,
                "models": list(MODELS), "t0_file": "inputs/T0_Default_Reference.tsv", "t0_sha256": T0_SHA,
                "t0_source": "production_ccdb", "t0_label": "T0 default", "t0_file_role": "verification_only",
                "missing_t0_policy": "production_ccdb", "native_parallel_branches": 3,
                "ccdb_variation": "rgl_spring2025", "production_time_literal": "09/11/2026-10:00:00",
                "calibration_timezone": "America/New_York", "results_zip": VERSION + "_Results.zip"}
    need(all(q.get(k) == v for k, v in expected.items()), "Configuration differs from this reviewed input study")
    for key in ("input_hipo", "work_directory"):
        need(Path(q[key]).is_absolute(), key + " must be an absolute path")
    need(Path(q["input_hipo"]).name == SOURCE_NAME, "Unexpected configured default basename")
    need(q["runtime"]["input_hipo"] == q["input_hipo"], "Runtime source path differs")
    return q


def module(path, label):
    spec = importlib.util.spec_from_file_location(label, path)
    result = importlib.util.module_from_spec(spec)
    sys.modules[label] = result
    spec.loader.exec_module(result)
    return result


def helpers(directory=HERE):
    return module(Path(directory) / TEST3_REL / "launch.py", "test6_input_native_helpers")


def native_archive_identity(path, pin):
    """Accept the official archive or exactly the same complete uncompressed entries."""
    path = Path(path)
    need(path.is_file(), "Missing official native service JAR: " + str(path))
    digest = sha(path)
    if digest == pin["archive_sha256"]:
        return {"path": str(path), "sha256": digest, "verification": "official_exact_archive"}
    with zipfile.ZipFile(path) as archive:
        members = [x for x in archive.infolist() if not x.is_dir()]
        need(len({x.filename for x in members}) == len(members), "Duplicate native service JAR entries")
        actual = {x.filename: {"bytes": x.file_size, "sha256": hashlib.sha256(archive.read(x)).hexdigest()}
                  for x in members}
    need(actual == pin["entries"], "Native ALERT service JAR differs from official COATJAVA 14.2.0")
    return {"path": str(path), "sha256": digest, "verification": "all_uncompressed_entries_identical",
            "official_archive_sha256": pin["archive_sha256"], "entries_checked": len(actual)}


def preflight(q, directory=HERE):
    directory = Path(directory)
    need(sys.version_info >= (3, 9), "Python 3.9 or newer is required")
    package_sha = verify_package(directory)
    setup_guard = module(directory / "SetupSupport.py", "test6_setup_guard")
    setup_identity = setup_guard.require_setup(q, directory)
    h = helpers(directory)
    runtime = h.config_from_dict(q["runtime"])
    need(runtime.input_hipo.is_file() and not runtime.input_hipo.is_symlink(), "Production source HIPO is missing or a symlink")
    info = module(directory / "input_info.py", "test6_input_meta")
    src, base = info.locations(runtime.input_hipo.parent, runtime.input_hipo.name)
    need(Path(q["work_directory"]).parent == base and src == runtime.input_hipo, "Unexpected input or work path")
    before=stat_identity(src)
    q["source_bytes"]=before["bytes"]
    q["source_records"],_=info.probe(q["runtime"],0)
    need(before==stat_identity(src), "Input changed during header read")
    previous=base / SHARED_NAME / "Source_Identity.json"
    if previous.exists():
        old=read_json(previous)
        need(old["stat"]==before and old["path"]==str(src) and old["expected_source_records"]==q["source_records"],
             "Existing work refers to a different file. Use a distinct HIPO filename.")
    say(f"Measured {q['source_records']:,} input events. Using the first 200,000 from {src.name}")
    need(not Path(q["work_directory"]).is_symlink(), "Work directory must not be a symlink")
    for command in ("awk", "sqlite3", "nohup"):
        need(shutil.which(command), "Required command is not on PATH: " + command)
    need(shutil.which("mysqldump") or shutil.which("mariadb-dump"), "Official CCDB export needs mysqldump or mariadb-dump on PATH")
    for name in ("numpy", "matplotlib", "reportlab"):
        need(importlib.util.find_spec(name) is not None, "Missing presentation dependency: " + name)
    identity = h.verify_execution_runtime(runtime)
    alert = native_archive_identity(runtime.coatjava / "lib/services/clas12detector-alert-14.2.0.jar",
                                    read_json(directory / "reference/Official_ALERT_14_2_0.json"))
    identity["alert_service"] = alert
    artifacts = {}
    for relative in ("etc/bankdefs/hipo4/alert.json", "etc/data/nnet/rg-l/model_AHDC_GNN",
                     "etc/data/magfield/Symm_solenoid_r601_phi1_z1201_13June2018.dat",
                     "etc/data/magfield/Full_torus_r251_phi181_z251_25Jan2021.dat"):
        target = runtime.coatjava / relative
        need(target.exists(), "Missing native runtime data: " + str(target))
        paths = [target] if target.is_file() else [p for p in sorted(target.rglob("*")) if p.is_file()]
        need(paths, "Empty native runtime data: " + relative)
        for p in paths:
            artifacts[str(p.relative_to(runtime.coatjava))] = {"bytes": p.stat().st_size, "sha256": sha(p)}
    identity["runtime_data"] = artifacts
    workflow = directory / WORKFLOW_REL
    h.native_cli.verify_manifest(workflow)
    checked = h.native_cli.engine_identity(workflow, "ordinary")
    need(checked["STUDY"]["study_id"] == "run022522-test6-200k-v1-corrected-ordinary-t0-default-5cycles" and checked["ITERATIONS"] == 5
         and checked["SOURCE_RECORDS"] == 200000 and checked["RESIDUAL_FIELD"] == "AHDC::hits.residual"
         and checked["FIT_DISTANCE"] == checked["SELECTION_DISTANCE"] == "doca - residual",
         "Unexpected study or residual selection")
    need(Path(q["work_directory"]).name == VERSION + "_work", "Incorrect package work directory")
    support = module(workflow / "T0Support.py", "test6_input_input_check")
    # The adapter performs the schema/key/value audit before any private assignment.
    t0_bundle = support.load_bundle(workflow, q["run"])
    t0_config = t0_bundle["config"]
    need(t0_config["expected_missing_keys"] == [] and t0_config["input_sha256"] == T0_SHA
         and len(t0_bundle["rows"]) == 576 and t0_config["missing_policy"] == "production_ccdb",
         "T0 coverage policy differs")
    need(before==stat_identity(src),"Input changed during preflight")
    return {"total_records": q["source_records"], "status": "PREFLIGHT_PASS", "version": VERSION, "package_manifest_sha256": package_sha,
            "configuration_sha256": sha(directory / "configuration.json"),
            "runtime_identity": identity, "setup_identity": setup_identity, "source_path": str(runtime.input_hipo),
            "source_stat": stat_identity(runtime.input_hipo), "source_records_requested": q["records"],
            "detector_data_fit_or_reconstruction_started": False}


def try_lock(path, create=True):
    path = Path(path)
    if not create and not path.is_file():
        return None
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+" if create else "rb")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def busy(path):
    if not Path(path).is_file():
        return False
    handle = try_lock(path, False)
    if handle is None:
        return True
    handle.close()
    return False


def snapshot(work, package_sha):
    target = Path(work) / "Package_Snapshot"
    if target.exists():
        need(verify_package(target) == package_sha, "Existing work uses a different frozen package")
        return target
    stage = Path(work) / ("Package_Snapshot.preparing." + str(os.getpid()))
    stage.mkdir()
    manifest = read_json(HERE / "CHECKSUMS.json")
    for name in list(manifest["files"]) + ["CHECKSUMS.json"]:
        dst = stage / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(safe_file(HERE, name), dst)
    need(verify_package(stage) == package_sha, "Frozen package verification failed")
    stage.rename(target)
    return target


def completed_recooks(suite, iterations=5):
    """Discover committed outputs only; no native runtime or HIPO is opened."""
    suite = Path(suite)
    found = []
    if (suite / "CommonBaseline/COMPLETE.json").is_file():
        found.append((None, None))
    for iteration in range(1, iterations + 1):
        for model in MODELS:
            if (suite / model / ("Iter" + str(iteration)) / "Recook/COMPLETE.json").is_file():
                found.append((model, iteration))
    return found


def export_label(method, iteration):
    return "BASELINE" if method is None else method + "_Recook" + str(iteration).zfill(2)


def export_completed(q, method=None, iteration=None, baseline=False, all_completed=False):
    """Analysis-only entry point, also permitted while the reconstruction worker runs."""
    package_sha = verify_package()
    work = Path(q["work_directory"])
    need(not work.is_symlink(), "Work directory must not be a symlink")
    need((work / "Package_Snapshot").is_dir(), "No prepared run exists yet; there is no recook to export")
    need(verify_package(work / "Package_Snapshot") == package_sha,
         "The run uses a different frozen package; use its matching export command")
    link = optional_json(work / "Suite_Link.json")
    need(link.get("suite"), "No native suite exists yet; there is no recook to export")
    suite = Path(link["suite"])
    need(work.resolve() in suite.resolve().parents, "Native suite is outside this run")
    exporter = module(HERE / "snapshots.py", "test6_input_independent_export")
    chosen = completed_recooks(suite, q["iterations_per_branch"]) if all_completed else [(method, iteration)]
    if not chosen:
        print("No recook has a completion receipt yet. No reconstruction was started.")
        return
    failures = []
    for selected_method, selected_iteration in chosen:
        label = export_label(selected_method, selected_iteration)
        try:
            result = exporter.export_one(work, suite, method=selected_method,
                                         iteration=selected_iteration, package=HERE)
            if result.get("status") == "IN_PROGRESS":
                print(label + ": export already in progress; reconstruction continues independently.")
            else:
                need(result.get("status") == "COMPLETE", "Export did not complete: " + label)
                print("Results ready:", result["results_zip"])
        except (RuntimeError, OSError, ValueError, KeyError) as error:
            failures.append(label + ": " + str(error))
            print("Export failed:", failures[-1], file=sys.stderr)
    need(not failures, "Some selected exports failed; completed native work is unchanged. " + " | ".join(failures))


class SnapshotPump:
    """One compact analysis job at a time, independent of the three native workers."""
    def __init__(self, work, suite, package=HERE, worker_fd=None):
        self.work, self.suite, self.package = map(Path, (work, suite, package))
        self.worker_fd = worker_fd
        self.child = None
        self.current = None
        self.completed = set()
        self.failed = {}
        self.failed_receipts = {}
        self.retry_after = {}

    def receipt_identity(self, label):
        path = self.work / "Exports" / label / "COMPLETE.json"
        try:
            return sha(path) if path.is_file() else None
        except OSError:
            return None

    def note_failure(self, label):
        self.failed[label] = str(self.logfile)
        self.failed_receipts[label] = self.receipt_identity(label)

    def state(self):
        return {"active": export_label(*self.current) if self.current else None,
                "completed": sorted(export_label(*key) for key in self.completed),
                "failed": dict(self.failed)}

    def tick(self):
        # A successful manual retry can resolve an earlier automatic error.
        # Reverify only a newly published receipt; do not loop on an unchanged
        # bad archive that still has its old completion file.
        for label in list(self.failed):
            identity = self.receipt_identity(label)
            if identity is not None and identity != self.failed_receipts.get(label):
                self.failed.pop(label)
                self.failed_receipts.pop(label, None)
        if self.child is not None:
            code = self.child.poll()
            if code is None:
                return
            key = self.current
            label = export_label(*key)
            try:
                receipt = optional_json(self.work / "Exports" / label / "COMPLETE.json")
            except (OSError, ValueError) as error:
                receipt = {}
                code = 2
                say("Cannot read independent export receipt " + label + ": " + str(error))
            if code == 0 and receipt.get("status") == "COMPLETE":
                self.completed.add(key)
                say("Independent results ready: " + receipt["results_zip"])
            elif code == 0:
                # An explicit --export command may already hold this label's lock.
                self.retry_after[key] = time.monotonic() + 30
            else:
                self.note_failure(label)
                say("Independent export failed; native recooks continue. See " + str(self.logfile))
            self.child, self.current = None, None
        for key in completed_recooks(self.suite):
            label = export_label(*key)
            if key in self.completed or label in self.failed or time.monotonic() < self.retry_after.get(key, 0):
                continue
            logs = self.work / "Snapshot_Jobs" / label
            self.logfile = logs / ("export_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f") + ".log")
            command = [sys.executable, "-u", str(self.package / "snapshots.py"),
                       "--work", str(self.work), "--suite", str(self.suite)]
            command += (["--baseline-only"] if key[0] is None else
                        ["--method", key[0], "--iteration", str(key[1])])
            environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "MPLBACKEND": "Agg",
                           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
            try:
                logs.mkdir(parents=True, exist_ok=True)
                with self.logfile.open("w") as stream:
                    self.child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream,
                        stderr=subprocess.STDOUT, cwd=self.work, env=environment, start_new_session=True,
                        pass_fds=(() if self.worker_fd is None else (self.worker_fd,)))
            except OSError as error:
                self.note_failure(label)
                say("Cannot start independent export " + label + "; native recooks continue: " + str(error))
                continue
            self.current = key
            say("Started independent export " + label + " | " + str(self.logfile))
            break

    def pending(self):
        return self.child is not None or any(
            key not in self.completed and export_label(*key) not in self.failed
            for key in completed_recooks(self.suite))

    def drain(self, update=None):
        self.tick()
        while self.pending():
            self.tick()
            if update:
                update("export_completed_recooks", independent_exports=self.state())
            if self.pending():
                time.sleep(20)


def status(q):
    """Read-only, even when no work directory exists."""
    work = Path(q["work_directory"])
    print("Test 6  /  Corrected  /  T0 default  /  input  /  10 ns")
    print("Work directory:", work)
    state = optional_json(work / "Worker_State.json")
    print("status:", state.get("status", "NOT_STARTED"))
    for field in ("phase", "host", "pid", "updated_utc", "error", "results_zip"):
        if field in state:
            print(field + ":", state[field])
    print("Outer worker active:", "yes" if busy(work / "Worker.lock") else "no")
    link = optional_json(work / "Suite_Link.json")
    if link:
        suite = Path(link["suite"])
        coordinator = optional_json(suite / "CoordinatorState.json")
        print("Native coordinator:", coordinator.get("stage", "pending"),
              "active" if busy(suite / "Coordinator.lock") else "idle")
        print("Native log:", suite / "Coordinator.log")
        for model in MODELS:
            branch = suite / model
            s = optional_json(branch / "BranchState.json")
            print(model + ":", s.get("stage", "pending"), "iteration", s.get("iteration", "-"),
                  "active" if busy(branch / "Branch.lock") else "idle")
            if (branch / "BRANCH_FAILED.json").is_file():
                print("  failure:", read_json(branch / "BRANCH_FAILED.json").get("error"))
            print("  log:", branch / "Branch.log")
        for method, iteration in completed_recooks(suite):
            label = export_label(method, iteration)
            receipt = optional_json(work / "Exports" / label / "COMPLETE.json")
            if receipt.get("status") == "COMPLETE":
                print("Independent results:", receipt["results_zip"])
            else:
                print("Ready to export:", label)
    print("Worker log:", work / "worker.log")
    print("--status only reads state; it never starts or resumes work.")


def start(q):
    package_sha = verify_package()
    work = Path(q["work_directory"])
    need(not work.is_symlink(), "Work directory must not be a symlink")
    work.mkdir(parents=True, exist_ok=True)
    held = try_lock(work / "Worker.lock")
    if held is None:
        print("Worker already active. No duplicate work started.")
        status(q)
        return
    try:
        frozen = snapshot(work, package_sha)
        completed = optional_json(work / "COMPLETE.json")
        if completed:
            archive = Path(completed["results_zip"])
            need(archive.is_file() and sha(archive) == completed["results_zip_sha256"], "Completed result archive changed or is missing")
            print("Already complete:", archive)
            return
        with (work / "worker.log").open("a") as stream:
            proc = subprocess.Popen([sys.executable, "-u", str(frozen / "run.py"), "--worker", "--input="+Path(q["input_hipo"]).name,
                                     "--worker-lock-fd", str(held.fileno())],
                                    stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                    cwd=work, start_new_session=True, pass_fds=(held.fileno(),),
                                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        print("Started detached Corrected T2D worker", proc.pid)
        print("D only  /  T0 default  /  200,000 records  /  one 10 ns baseline and three parallel methods with five recooks each.")
        print("Completed stages are verified and reused when restarting.")
        print("Each completed recook is exported independently while later cycles continue.")
        print("Log:", work / "worker.log")
    finally:
        held.close()


class Worker:
    def __init__(self, q, fd):
        self.q = q
        self.work = Path(q["work_directory"])
        need(HERE == self.work / "Package_Snapshot", "Worker must use the frozen package")
        self.held = os.fdopen(os.dup(fd), "a+")
        fcntl.flock(self.held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(fd)
        self.fd = self.held.fileno()
        self.h = helpers()
        self.runtime = self.h.config_from_dict(q["runtime"])
        self.phase = "preflight"
        self.child = None
        self.last_update = 0.0

    def update(self, phase=None, **extra):
        if phase:
            self.phase = phase
        atomic_json(self.work / "Worker_State.json", {"version": VERSION, "status": "RUNNING",
                    "phase": self.phase, "pid": os.getpid(), "host": socket.getfqdn(),
                    "updated_utc": now(), **extra})
        self.last_update = time.monotonic()

    def run_command(self, command, logfile, cwd, environment, lock_fd=None):
        logfile = Path(logfile)
        logfile.parent.mkdir(parents=True, exist_ok=True)
        say("Started " + self.phase + " | " + str(logfile))
        started = time.monotonic()
        with logfile.open("w") as stream:
            self.child = subprocess.Popen([str(x) for x in command], stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, cwd=cwd, env=environment,
                start_new_session=True, pass_fds=(self.fd,) + ((self.prepare_fd,) if getattr(self, "prepare_fd", None) is not None else ()))
            try:
                while True:
                    try:
                        result = self.child.wait(timeout=20)
                        break
                    except subprocess.TimeoutExpired:
                        self.update(child_pid=self.child.pid, stage_log=str(logfile))
                        say("Running " + self.phase + " | " + str(int(time.monotonic() - started)) + " s")
            finally:
                if self.child.poll() is None:
                    os.killpg(self.child.pid, signal.SIGTERM)
                    try:
                        self.child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(self.child.pid, signal.SIGKILL)
                        self.child.wait()
                self.child = None
        need(result == 0, "Stage failed; see " + str(logfile))
        say("Finished " + self.phase)

    def prepare_shared(self, check):
        """One Test6-only source, clone, ordered event audit and wire HIPO."""
        self.shared = self.work.parent / SHARED_NAME
        self.update("waiting_for_Test6_input")
        need(not self.shared.is_symlink(), "Test6 shared directory cannot be a link")
        self.shared.mkdir(exist_ok=True)
        lock = self.shared / "Prepare.lock"
        need(not lock.is_symlink(), "Test6 preparation lock cannot be a link")
        with lock.open("a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.prepare_fd = held.fileno()
            try:
                return self.prepare_locked(check)
            finally:
                self.prepare_fd = None

    def prepare_locked(self, check):
        root = self.shared
        binding = {"name": SHARED_NAME, "source_stat": check["source_stat"],
                   "source": check["source_path"], "total_records": self.q["source_records"],
                   "runtime": self.q["runtime"], "runtime_identity": check["runtime_identity"],
                   "records": self.q["records"], "run": self.q["run"],
                   "variation": self.q["ccdb_variation"], "cutoff": self.q["production_time_literal"],
                   "timezone": self.q["calibration_timezone"],
                   "inputs": {str(p):sha(HERE / p) for p in
                              [TEST3_REL / "launch.py", TEST3_REL / "wire/Skim.groovy",
                               WORKFLOW_REL / "Clone_Fresh_CCDB.py", Path("input_info.py"),Path("InputInfo.java")]}}
        seal = root / "Binding.json"
        if not seal.exists():
            need(all(p.name == "Prepare.lock" or p.name.startswith("Binding.json.tmp.") for p in root.iterdir()),
                 "Unrecognized shared files. Test6 requires its own empty or bound directory")
            atomic_json(seal, binding)
        need(not seal.is_symlink() and read_json(seal) == binding, "Test6 input or runtime binding differs")
        for p in [root / "Inputs", root / "Inputs/SourceWire", root / "Inputs/ReferenceCCDB",
                  root / "Source_Identity.json", root / "Event_Audit.json"]:
            need(not p.is_symlink(), "Linked input checkpoint: " + str(p))
        for p in (root / "Inputs").rglob("*"):
            need(not p.is_symlink(), "Linked evidence under Test6 input " + str(p))
        source = self.source_identity()
        need(source["stat"] == check["source_stat"] and source["used_records"] == self.q["records"]
             and source["expected_source_records"] == self.q["source_records"]
             and source["path"] == check["source_path"] and len(source["sha256"]) == 64,
             "Test6 source identity differs")
        need(source["sha256"] == check["setup_identity"]["input_sha256"] and
             source["prefix_sha256"] == check["setup_identity"]["prefix_sha256"],
             "The new first-200K source identity differs from the setup audit")
        self.update("fresh_private_ccdb_clone")
        self.h.run_logged = self.run_command
        database = self.h.verified_reference_clone(root, self.runtime, self.fd)
        if database.stat().st_mode & 0o222:
            database.chmod(0o444)
        self.update("verify_Test6_wire_input")
        wire = self.wire_input(source, database)
        need(wire["version"] == SHARED_NAME and wire["source_stat"] == source["stat"]
             and wire["records"] == self.q["records"], "Wrong Test6 skim receipt")
        base = root / "Inputs/SourceWire"
        attempt = Path(wire["skim_report"]).parent
        event_map = str(attempt / "Events.tsv.gz")
        row_map = str(attempt / "ADC_Row_Map.tsv.gz")
        need({event_map, row_map, str(attempt / "Request.json"), wire["skim_report"]} <= set(wire["evidence_sha256"]),
             "Fresh event or ADC evidence is missing")
        request = read_json(safe_file(base, attempt / "Request.json"))
        report = read_json(safe_file(base, wire["skim_report"]))
        output = safe_file(base, wire["output"])
        need(output.name == SKIM_NAME and output.parent == base / attempt and
             request["source"] == source["path"] == report["source_hipo"] and
             request["database"] == str(database) and request["output_hipo"] == str(output) and
             report["skim_sha256"] == wire["output_sha256"] and
             report["skim_bytes"] == wire["output_bytes"] and report["source_bytes"] == self.q["source_bytes"] and
             request["records"] == self.q["records"] and request["expected_source_records"] == self.q["source_records"],
             "Skim request, readback or new input identity differs")
        self.update("verify_fresh_Test6_event_map")
        data = module(HERE / "input_info.py", "test6_input").validate_map(safe_file(base, event_map))
        need(data["ordered_source_event_sha256"] == source["prefix_sha256"],
             "The native map differs from the independent input first 200,000 readback")
        audit = {"new_source": source["sha256"], "wire_sha256": wire["output_sha256"],
                 "event_file_sha256": wire["evidence_sha256"][event_map],
                 "adc_file_sha256": wire["evidence_sha256"][row_map], "audit": data}
        marker = root / "Event_Audit.json"
        if not marker.exists():
            atomic_json(marker, audit)
        need(read_json(marker) == audit, "Test6 event map changed")
        need(stat_identity(self.runtime.input_hipo) == source["stat"], "input changed while preparing Test6")
        clone = read_json(root / "Inputs/ReferenceCCDB/COMPLETE.json")
        # Give each report its own frozen evidence. Large HIPO and SQLite inputs remain shared read-only.
        evidence = [Path(x) for x in ("Source_Identity.json", "Event_Audit.json", "Binding.json",
                                      "Inputs/SourceWire/COMPLETE.json", "Inputs/ReferenceCCDB/COMPLETE.json")]
        evidence.append(Path("Inputs/ReferenceCCDB") / clone["snapshot"])
        evidence.extend(Path("Inputs/SourceWire") / rel for rel in wire["evidence_sha256"])
        for rel in evidence:
            original = safe_file(root, rel)
            target = self.work / rel
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(target.name + ".copy." + str(os.getpid()))
                shutil.copyfile(original, temp)
                temp.replace(target)
            need(sha(safe_file(self.work, rel)) == sha(original), "Test6 evidence changed: " + str(rel))
        say("Test6 input confirmed. The first 200,000 input events and the newly built ADC map passed readback.")
        return wire, database

    def input_prefix(self):
        return module(HERE / "input_info.py","test6_read_source").probe(self.q["runtime"], self.q["records"])

    def source_identity(self):
        marker = self.shared / "Source_Identity.json"
        path = self.runtime.input_hipo
        current = stat_identity(path)
        need(current["bytes"] == self.q["source_bytes"], "Production source byte count differs")
        if marker.is_file():
            result = read_json(marker)
            need(result.get("path") == str(path) and result.get("stat") == current,
                 "Production source changed since its complete hash; use a separate work directory")
            say("Reusing complete source SHA256; path, size, device, inode and timestamps agree")
            return result
        self.update("source_identity")
        say("Hashing the source once before selecting the first 200,000 records")
        digest = self.h.hash_with_progress(path, "original source")
        total, ordered = self.input_prefix()
        need(total == self.q["source_records"], "Native source count changed")
        need(stat_identity(path) == current, "Source changed while hashing or reading the selected events")
        result = {"path": str(path), "stat": current, "sha256": digest, "prefix_sha256": ordered,
                  "expected_source_records": self.q["source_records"], "used_records": self.q["records"],
                  "created": now()}
        atomic_json(marker, result)
        return result

    def origins(self):
        parent = self.work / "Base_Runtime_Origins"
        marker = parent / "COMPLETE.json"
        jars = {"coat": self.runtime.coatjava / "lib/clas/coat-libs-14.2.0.jar",
                "alert": self.runtime.coatjava / "lib/services/clas12detector-alert-14.2.0.jar",
                "groovy": self.runtime.groovy_lib / "groovy-4.0.20.jar"}
        request = {**{key: str(value) for key, value in jars.items()},
                   "expected_sha256": {key: sha(value) for key, value in jars.items()}}
        if marker.is_file():
            saved = read_json(marker)
            need(saved["request"] == request, "Native origins runtime identity changed")
            receipt = safe_file(parent, saved["receipt"])
            need(sha(receipt) == saved["sha256"] and read_json(receipt).get("status") == "NATIVE_ORIGIN_API_PASS",
                 "Native class-origin evidence changed")
            return
        attempt = self.h.next_attempt(parent)
        atomic_json(attempt / "Request.json", request)
        cp = os.pathsep.join(str(p) for p in (self.runtime.coatjava / "lib/clas/*",
             self.runtime.coatjava / "lib/services/*", self.runtime.coatjava / "lib/utils/*", self.runtime.groovy_lib / "*"))
        self.update("base_runtime_class_origins")
        receipt = attempt / "Native_Origins.json"
        self.run_command([self.runtime.java, "-Xmx512m", "-Djava.awt.headless=true", "-cp", cp,
                          "groovy.ui.GroovyMain", HERE / "tools/VerifyNativeOrigins.groovy", attempt / "Request.json", receipt],
                         attempt / "Native_Origins.log", self.work, self.h.clean_env(self.runtime))
        need(read_json(receipt).get("status") == "NATIVE_ORIGIN_API_PASS", "Native class origin check did not pass")
        atomic_json(marker, {"status": "NATIVE_ORIGINS_COMPLETE", "request": request,
                            "receipt": str(receipt.relative_to(parent)), "sha256": sha(receipt)})

    def wire_input(self, source, database):
        parent = self.shared / "Inputs/SourceWire"
        marker = parent / "COMPLETE.json"
        if marker.is_file():
            saved = read_json(marker)
            need(saved.get("status") == "WIRE_INPUT_COMPLETE" and saved.get("source_sha256") == source["sha256"],
                 "Prepared wire input belongs to a different source")
            for rel, digest in saved["evidence_sha256"].items():
                need(sha(safe_file(parent, rel)) == digest, "Wire-input evidence changed: " + rel)
            need(saved["reference_database"] == str(database) and sha(database) == saved["reference_database_sha256"],
                 "Wire-input fresh clone changed")
            output = safe_file(parent, saved["output"])
            need(output.stat().st_size == saved["output_bytes"] and sha(output) == saved["output_sha256"],
                 "Prepared wire HIPO changed")
            validate_skim_report(read_json(safe_file(parent, saved["skim_report"])), self.q)
            say("Reusing verified input wire input")
            return saved
        completed = [p for p in sorted(parent.glob("attempt_*"), reverse=True) if (p / "Skim.json").is_file()]
        attempt = completed[0] if completed else self.h.next_attempt(parent)
        output = attempt / "Run022522_Test6_200K_Offsets_v1_Wires_ADCgt500.hipo"
        request = {"source": str(self.runtime.input_hipo), "expected_source_bytes": self.q["source_bytes"],
                   "expected_source_records": self.q["source_records"], "records": self.q["records"],
                   "expected_run": self.q["run"], "database": str(database),
                   "timestamp": self.q["production_time_literal"], "timezone": self.q["calibration_timezone"],
                   "variation": self.q["ccdb_variation"], "output_dir": str(attempt), "output_hipo": str(output)}
        if completed:
            need(read_json(attempt / "Request.json") == request, "Recovered wire-input request differs")
        else:
            atomic_json(attempt / "Request.json", request)
            cp = os.pathsep.join(str(p) for p in (self.runtime.coatjava / "lib/clas/*", self.runtime.coatjava / "lib/services/*",
                 self.runtime.coatjava / "lib/utils/*", self.runtime.groovy_lib / "*"))
            self.update("prepare_200K_wire_input")
            self.run_command([self.runtime.java, "-Xmx6g", "-Djava.awt.headless=true", "-Duser.timezone=" + self.q["calibration_timezone"],
                              "-DCCDB_CONNECTION=sqlite:///" + str(database), "-cp", cp, "groovy.ui.GroovyMain",
                              HERE / TEST3_REL / "wire/Skim.groovy", attempt / "Request.json"],
                             attempt / "Native.log", self.work,
                             self.h.clean_env(self.runtime, database, attempt / "djl-cache"))
        report = read_json(attempt / "Skim.json")
        validate_skim_report(report, self.q)
        need(stat_identity(self.runtime.input_hipo) == source["stat"], "Original source changed during wire preparation")
        need(output.is_file() and output.stat().st_size == report["skim_bytes"] and sha(output) == report["skim_sha256"],
             "Prepared wire input differs from native paired readback")
        output.chmod(0o444)
        evidence = {str(p.relative_to(parent)): sha(p) for p in sorted(attempt.iterdir())
                    if p.is_file() and p.suffix != ".hipo" and p.name != "Native.log"}
        saved = {"status": "WIRE_INPUT_COMPLETE", "version": SHARED_NAME, "records": self.q["records"],
                 "source_sha256": source["sha256"], "source_stat": source["stat"],
                 "output": str(output.relative_to(parent)), "output_bytes": output.stat().st_size,
                 "output_sha256": report["skim_sha256"], "skim_report": str((attempt / "Skim.json").relative_to(parent)),
                 "reference_database": str(database), "reference_database_sha256": sha(database),
                 "evidence_sha256": evidence, "completed": now()}
        atomic_json(marker, saved)
        return saved

    def suite(self, wire_receipt, database):
        wire = safe_file(self.shared / "Inputs/SourceWire", wire_receipt["output"])
        need(wire.name == SKIM_NAME and wire.stat().st_size == wire_receipt["output_bytes"] > 1
             and wire_receipt["output_sha256"] != "0"*64, "Unbound native input cannot launch")
        study = self.h.validate_study({"schema_version": 2, "study_id": "run022522-test6-200k-v1-corrected-ordinary-t0-default-5cycles",
            "residual_mode": "ordinary", "run": self.q["run"], "source_records": self.q["records"],
            "input_filename": wire.name, "input_bytes": wire_receipt["output_bytes"], "input_sha256": wire_receipt["output_sha256"],
            "iterations_per_branch": 5, "selection_profile": "ahdc-eight-layer-strict-v1",
            "fit_profile": "native-three-model-width10-v1", "ccdb_variation": self.q["ccdb_variation"],
            "production_time_literal": self.q["production_time_literal"], "calibration_timezone": self.q["calibration_timezone"]})
        self.update("prepare_native_workflow")
        config = self.h.config_for_input(self.q["runtime"], wire)
        self.h.native_cli.prepare(config, self.work / "Prepared", "ordinary", study)
        _, run_root, code = self.h.native_cli.locations(self.work / "Prepared", "ordinary")
        controller = module(code / "controller.py", "test6_input_prepared_controller")
        need(controller.STUDY == study, "The native study was not bound to the verified wire HIPO")
        link = optional_json(self.work / "Suite_Link.json")
        if link:
            suite = Path(link["suite"])
            need(suite.parent == run_root and link["study_sha256"] == controller.STUDY_SHA256,
                 "Frozen suite belongs to a different study")
            controller.verify_suite(suite)
        else:
            # Recover a fully created, never-launched suite if interrupted before link creation.
            candidates = [p.parent for p in run_root.glob(controller.VERSION + "_*/Suite.json")]
            need(len(candidates) <= 1, "Multiple suites need explicit review; refusing to select one by date")
            if candidates:
                suite = candidates[0]
                controller.verify_suite(suite)
            else:
                self.update("native_synthetic_checks")
                controller.ACTIVE_WORKER_LOCK_FD = self.fd
                try:
                    suite = controller.init_suite(run_root)
                finally:
                    controller.ACTIVE_WORKER_LOCK_FD = None
            atomic_json(self.work / "Suite_Link.json", {"suite": str(suite), "run_root": str(run_root),
                        "study_sha256": controller.STUDY_SHA256, "code_manifest_sha256": sha(suite / "Code/SHA256.json")})
        clone = read_json(self.shared / "Inputs/ReferenceCCDB/COMPLETE.json")
        snapshot_path = safe_file(self.shared / "Inputs/ReferenceCCDB", clone["snapshot"])
        clone_marker = suite / "FreshClone/COMPLETE.json"
        if clone_marker.is_file():
            saved = read_json(clone_marker)
            controller.verify_context(saved, "Shared fresh clone")
            need(saved["sqlite"] == str(database) and saved["sqlite_sha256"] == clone["database_sha256"],
                 "Suite fresh clone differs from the source-wire gain reference")
        else:
            controller.mark_complete(suite / "FreshClone", {
                "attempt": str(database.parent), "sqlite": str(database), "sqlite_sha256": clone["database_sha256"],
                "snapshot": str(snapshot_path), "snapshot_sha256": sha(snapshot_path),
                "source_type": "NEW_LIVE_MYSQL_DUMP", "prior_sqlite_used": False,
                "shared_with_this_run_wire_gain_lookup": True,
                "reference_clone_receipt": str(self.shared / "Inputs/ReferenceCCDB/COMPLETE.json")})
        return controller, suite

    def run_native(self, controller, suite):
        self.update("native_baseline_and_five_cycles", suite=str(suite))
        exports = SnapshotPump(self.work, suite, worker_fd=self.fd)
        try:
            controller.resume(suite_argument=str(suite))
            self.watch_native(controller, suite, exports)
        finally:
            # Completed recooks remain exportable even when a different branch fails.
            exports.drain(self.update)
        need(not exports.failed, "Native recooks are complete, but some independent exports failed: " +
             str(exports.failed) + ". Use --export for an individual retry, or --start to resume reporting.")

    def watch_native(self, controller, suite, exports):
        last_line = None
        idle_since = None
        while True:
            exports.tick()
            states = {}
            complete = True
            failures = []
            active = controller.suite_active(suite)
            for model in MODELS:
                branch = suite / model
                s = optional_json(branch / "BranchState.json")
                states[model] = {"stage": s.get("stage", "PENDING"), "iteration": s.get("iteration")}
                complete &= (branch / "BRANCH_COMPLETE.json").is_file()
                if (branch / "BRANCH_FAILED.json").is_file() and not busy(branch / "Branch.lock"):
                    failures.append(model + ": " + read_json(branch / "BRANCH_FAILED.json").get("error", "failure"))
            if (suite / "COORDINATOR_FAILED.json").is_file() and not busy(suite / "Coordinator.lock"):
                failures.append("coordinator: " + read_json(suite / "COORDINATOR_FAILED.json").get("error", "failure"))
            if complete and not active:
                for model in MODELS:
                    record = read_json(suite / model / "BRANCH_COMPLETE.json")
                    controller.verify_context(record, "Final branch")
                    need(record.get("status") == "BRANCH_COMPLETE" and record.get("completed_through_iteration") == self.q["iterations_per_branch"],
                         "Branch completion does not cover all five cycles")
                say("Common baseline and all fifteen branch recooks complete")
                return
            # Let unaffected active branches finish and retain their checkpoints after a failure.
            if failures and not active:
                raise RuntimeError("Native workflow failed; completed work is retained. " + " | ".join(failures))
            if not active:
                if idle_since is None:
                    idle_since = time.monotonic()
                need(time.monotonic() - idle_since < 60, "Native workers exited without all completion receipts; inspect coordinator/branch logs, then use --start to resume")
            else:
                idle_since = None
            coordinator = optional_json(suite / "CoordinatorState.json").get("stage", "PENDING")
            line = coordinator + " | " + " | ".join(m + " " + s["stage"] + (" " + str(s["iteration"]) if s["iteration"] else "") for m, s in states.items())
            self.update("native_baseline_and_five_cycles", suite=str(suite), coordinator=coordinator, branches=states,
                        native_failures=failures, independent_exports=exports.state())
            if line != last_line or time.monotonic() - self.last_update >= 19:
                say(line)
                last_line = line
            else:
                say("Running " + line)
            time.sleep(20)

    def report_and_export(self, suite):
        stage = self.work / "Presentation"
        marker = stage / "COMPLETE.json"
        if marker.is_file():
            record = read_json(marker)
            output = Path(record["output"])
            for name, digest in record["files"].items():
                need(sha(safe_file(output, name)) == digest, "Completed presentation changed: " + name)
        else:
            attempt = self.h.next_attempt(stage)
            output = attempt / "Results"
            self.update("analysis_and_presentation")
            environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "MPLBACKEND": "Agg",
                           "MPLCONFIGDIR": str(attempt / "matplotlib-cache")}
            self.run_command([sys.executable, HERE / "report.py", "--suite", suite, "--output", output],
                             attempt / "Presentation.log", self.work, environment)
            need((output / "AHDC_Test6_200K_Corrected_T0_Default_v1_Results.pdf").is_file(), "Numerical presentation was not produced")
            files = {str(p.relative_to(output)): sha(p) for p in sorted(output.rglob("*")) if p.is_file()}
            atomic_json(marker, {"status": "PRESENTATION_COMPLETE", "output": str(output), "files": files,
                                 "suite": str(suite), "completed": now()})
        self.update("copy_shared_study_evidence")
        provenance = module(Path(suite) / "Code/StudyEvidence.py", "test6_portable_study_evidence")
        provenance.collect(Path(suite) / "Code", self.work / "Study_Evidence")
        self.update("export_compact_results")
        destination = self.work.parent / self.q["results_zip"]
        archive_results(self.work, suite, output, destination)
        result = {"status": "COMPLETE", "version": VERSION, "phase": "export_complete", "completed": now(),
                  "results_zip": str(destination), "results_zip_sha256": sha(destination),
                  "results_zip_bytes": destination.stat().st_size, "suite": str(suite),
                  "presentation": str(output / "AHDC_Test6_200K_Corrected_T0_Default_v1_Results.pdf")}
        atomic_json(self.work / "COMPLETE.json", result)
        atomic_json(self.work / "Worker_State.json", {**result, "pid": os.getpid(), "host": socket.getfqdn(), "updated_utc": now()})
        say("Results ready: " + str(destination))

    def execute(self):
        try:
            self.update("preflight")
            say("Verifying official base runtime and checked correction overlay, T0 default reference and input study")
            check = preflight(self.q)
            marker = self.work / "Preflight.json"
            if marker.is_file():
                need(read_json(marker) == check, "Frozen runtime, source metadata or package changed")
            else:
                atomic_json(marker, check)
            self.origins()
            wire, database = self.prepare_shared(check)
            controller, suite = self.suite(wire, database)
            self.run_native(controller, suite)
            self.report_and_export(suite)
        except BaseException as error:
            failure = {"status": "FAILED", "version": VERSION, "phase": self.phase,
                       "host": socket.getfqdn(), "pid": os.getpid(), "updated_utc": now(),
                       "error": str(error), "traceback": traceback.format_exc(),
                       "completed_stages_retained": True, "resume_command": "./ahdc_t2d_v2_python/bin/python -B AHDC_Test6_200K_Offsets_v1/run.py --start --arm Corrected"}
            atomic_json(self.work / "Worker_State.json", failure)
            atomic_json(self.work / "FailureHistory" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f") + ".json"), failure)
            say("ERROR: " + str(error))
            traceback.print_exc()
            return 2
        finally:
            self.held.close()
        return 0


def validate_skim_report(report, q):
    flags = ("all_retained_adc_gt500", "ordered_events_preserved", "other_banks_unchanged",
             "retained_raw_row_bits_preserved", "source_output_paired_readback_pass", "output_waveform_absence_verified",
             "every_original_record_in_window_retained", "zero_wire_event_records_retained")
    need(report.get("status") == "NATIVE_SKIM_READBACK_PASS" and all(report.get(k) is True for k in flags),
         "Wire preparation did not pass complete native payload/readback checks")
    need(report.get("records") == q["records"] and report.get("readback_records") == q["records"]
         and report.get("source_total_records") == q["source_records"]
         and report.get("source_records_outside_window") == q["source_records"] - q["records"]
         and report.get("source_record_start") == 0 and report.get("source_record_end_exclusive") == q["records"],
         "Wire input record coverage differs from the first 200,000 input records")
    counts = report.get("counts", {})
    count_keys = ("records", "input_adc_rows", "retained_adc_rows", "rejected_adc_rows", "empty_after_skim",
                  "source_zero_adc_records", "events_emptied_by_cut", "source_events_with_adc",
                  "metadata_records_without_valid_run", "events_with_retained_adc", "output_waveform_rows")
    need(all(type(counts.get(key)) is int and counts[key] >= 0 for key in count_keys),
         "Wire-input accounting counters are missing or invalid")
    need(counts["records"] == q["records"]
         and counts["events_with_retained_adc"] + counts["empty_after_skim"] == q["records"]
         and counts["source_zero_adc_records"] + counts["source_events_with_adc"] == q["records"]
         and counts["source_zero_adc_records"] + counts["events_emptied_by_cut"] == counts["empty_after_skim"]
         and counts["retained_adc_rows"] + counts["rejected_adc_rows"] == counts["input_adc_rows"]
         and counts["metadata_records_without_valid_run"] <= q["records"] and counts["output_waveform_rows"] == 0,
         "Wire-input event/metadata/ADC accounting contradicts 200K input readback")
    need(q["source_records"] >= q["records"] == 200000 and report.get("event_content_cut_applied") is False
         and report.get("source_prefix_selection_applied") is (q["source_records"] > q["records"]) and report.get("event_selection_applied") is False
         and report.get("track_selection_applied") is False and report.get("nonfinite_replacements") == 0
         and report.get("output_waveform_rows") == 0, "Wire filtering/preservation policy differs")


def archive_results(work, suite, presentation, destination):
    """Export numerical evidence, code and PDF; detector HIPO/SQLite/runtime stay on farm."""
    work, suite, presentation, destination = map(Path, (work, suite, presentation, destination))
    export_receipt = work / "Export_Verified.json"
    export_context = {"suite": str(suite.resolve()), "presentation": str(presentation.resolve()),
                      "source_identity_sha256": sha(work / "Source_Identity.json"),
                      "presentation_complete_sha256": sha(work / "Presentation/COMPLETE.json"),
                      "suite_code_manifest_sha256": sha(suite / "Code/SHA256.json"),
                      "shared_study_evidence_sha256": sha(work / "Study_Evidence/MANIFEST.json") if (work / "Study_Evidence/MANIFEST.json").is_file() else None,
                      "destination": str(destination.resolve())}
    if export_receipt.is_file():
        saved = read_json(export_receipt)
        need(saved.get("context") == export_context, "Completed export belongs to a different suite/presentation")
        candidate = destination if destination.is_file() else Path(saved["temporary"])
        if candidate.is_file():
            need(sha(candidate) == saved["archive_sha256"], "Verified export archive changed")
            with zipfile.ZipFile(candidate) as check:
                need(check.testzip() is None, "Verified export ZIP readback failed")
            if candidate != destination:
                need(not destination.exists(), "Export destination unexpectedly exists")
                candidate.rename(destination)
            return
        need(not destination.exists(), "Export destination is not a regular file")
        # A missing unpublished temporary file may be regenerated from complete evidence.
    need(not destination.exists(), "Unrecognized result archive exists; preserve it and inspect its provenance")
    roots = [(work / "Package_Snapshot", "Macro"), (presentation, "Presentation"),
             (work / "Base_Runtime_Origins", "Evidence/Base_Runtime_Origins"), (suite, "Native_Suite"),
             (work / "Inputs/SourceWire", "Evidence/SourceWire"),
             (work / "Study_Evidence", "Evidence/Shared_Study")]
    allowed = {".json", ".txt", ".tsv", ".csv", ".log", ".md", ".py", ".groovy", ".csh", ".sh",
               ".pdf", ".png", ".svg", ".yaml", ".yml"}
    files = {}
    for source, label in roots:
        for p in sorted(source.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            relative = p.relative_to(source)
            if any(part.lower() in {"__pycache__", "djl-cache", "cache", "matplotlib-cache"} for part in relative.parts):
                continue
            if p.suffix.lower() not in allowed and not p.name.endswith((".tsv.gz", ".csv.gz")):
                continue
            files[label + "/" + str(relative)] = p
    for name in ("Source_Identity.json", "Event_Audit.json", "Binding.json", "Preflight.json", "Suite_Link.json", "worker.log"):
        p = work / name
        if p.is_file():
            files["Evidence/" + name] = p
    clone = read_json(work / "Inputs/ReferenceCCDB/COMPLETE.json")
    files["Evidence/Fresh_CCDB_COMPLETE.json"] = work / "Inputs/ReferenceCCDB/COMPLETE.json"
    files["Evidence/Fresh_CCDB_Snapshot.json"] = safe_file(work / "Inputs/ReferenceCCDB", clone["snapshot"])
    source_id = read_json(work / "Source_Identity.json")
    manifest = {"version": VERSION, "original_suite": str(suite.resolve()), "source_sha256": source_id["sha256"],
                "source_records_used": source_id["used_records"], "files": {},
                "hipo_sqlite_runtime_included": False, "created": now()}
    temporary = destination.with_name(destination.name + ".tmp." + str(os.getpid()))
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for name, path in sorted(files.items()):
                digest = hashlib.sha256(); length = 0
                with path.open("rb") as source, archive.open(name, "w", force_zip64=True) as target:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        target.write(block); digest.update(block); length += len(block)
                manifest["files"][name] = {"bytes": length, "sha256": digest.hexdigest()}
            archive.writestr("EXPORT_MANIFEST.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        with zipfile.ZipFile(temporary) as archive:
            need(archive.testzip() is None, "Exported ZIP readback failed")
            need(any(n.endswith("AHDC_Test6_200K_Corrected_T0_Default_v1_Results.pdf") for n in archive.namelist()), "Export lacks presentation")
        atomic_json(export_receipt, {"status": "ARCHIVE_VERIFIED", "context": export_context,
                    "temporary": str(temporary), "archive_sha256": sha(temporary),
                    "archive_bytes": temporary.stat().st_size, "verified": now()})
        temporary.rename(destination)
    finally:
        # Keep a verified temporary archive for recovery if publication was interrupted.
        saved = optional_json(export_receipt)
        if temporary.exists() and saved.get("temporary") != str(temporary):
            temporary.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Test 6, T0 default from production CCDB, native D T2D, first 200,000 input records")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--start", action="store_true", help="Start or resume verified completed stages")
    action.add_argument("--status", action="store_true", help="Read-only progress")
    action.add_argument("--export", action="store_true", help="Export completed recooks without starting reconstruction")
    action.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--method", choices=MODELS, help="Method for an independent recook export")
    selection.add_argument("--baseline", action="store_true", help="Export the completed common baseline")
    selection.add_argument("--completed", action="store_true", help="Export every currently completed recook")
    parser.add_argument("--iteration", type=int, choices=range(1, 6), help="Completed recook number, 1 through 5")
    parser.add_argument("--worker-lock-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--input", help="Existing HIPO file in run directory")
    args = parser.parse_args(argv)
    if args.export:
        if not (args.method or args.baseline or args.completed):
            parser.error("--export requires --baseline, --completed, or --method NAME --iteration N")
        if bool(args.method) != (args.iteration is not None):
            parser.error("--method and --iteration must be supplied together")
    elif args.method or args.baseline or args.completed or args.iteration is not None:
        parser.error("Export selections require --export")
    try:
        q = load_configuration()
        if args.input is not None:
            module(HERE/"input_info.py","t5_path").bind(q,args.input)
        if args.start:
            path=Path(q["input_hipo"])
            need(path.is_file() and not path.is_symlink(),"An existing HIPO is required")
        if args.status:
            status(q)
        elif args.check:
            say("Checking package, runtime, input identity, T0 policy and presentation dependencies")
            checked = preflight(q)
            print("PREFLIGHT PASS: T0 default. The 576-wire reference is for verification only. The worker reads the production CCDB offsets.")
            print("Scope: 200,000 source records; D = doca - residual only; three parallel methods; five cycles each.")
            print("No private calibration assignment, detector-data fit or reconstruction was started.")
            print("All three methods require native VALID at slice and T2D stages.")
            print("Gaussian PSF and Gaussian Direct supply abs(sigma) as the T2D y error. Cauchy supplies abs(gamma).")
            print("Source SHA256, HIPO record/run readback and loaded native tables are checked by --start.")
        elif args.start:
            start(q)
        elif args.export:
            export_completed(q, args.method, args.iteration, args.baseline, args.completed)
        else:
            need(args.worker_lock_fd is not None, "Worker requires its inherited process lock")
            return Worker(q, args.worker_lock_fd).execute()
        return 0
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        print("ERROR:", error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
