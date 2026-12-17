#!/usr/bin/env python3
"""Two isolated Test6 200K iterative studies using the supplied T0 tables."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
import traceback
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
NAME = "AHDC_Test6_200K_Offsets_v1"
RUN = Path("/path/to/Run_022522")
INPUT_NAME = "rec_clas_022522.evio.00000-00009.NoDup400K.hipo"
EVENTS = 200000
ARMS = ("Native", "Corrected")
CASES = ("Default", "Peak60", "75P40")
MODELS = ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT", "CAUCHY")
SETUP_SCHEMA = "AHDC_TEST6_200K_SETUP_V1"


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def say(message):
    print(now() + "  " + message, flush=True)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def optional(path):
    return read(path) if Path(path).is_file() else {}


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp." + str(os.getpid()))
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def stat_identity(path):
    s = Path(path).stat()
    return {"bytes": s.st_size, "mtime_ns": s.st_mtime_ns, "ctime_ns": s.st_ctime_ns,
            "device": s.st_dev, "inode": s.st_ino}


def module(path, label):
    spec = importlib.util.spec_from_file_location(label, path)
    result = importlib.util.module_from_spec(spec)
    sys.modules[label] = result
    spec.loader.exec_module(result)
    return result


def case_dir(arm, case):
    return HERE / "cases" / arm.lower() / case.lower()


def case_config(arm, case):
    return read(case_dir(arm, case) / "configuration.json")


def setup_dir():
    return RUN / (NAME + "_setup")


def job_dir(arm):
    return RUN / (NAME + "_" + arm + "_job")


def verify_package():
    manifest = read(HERE / "CHECKSUMS.json")
    need(manifest.get("version") == NAME, "Wrong package version")
    files = manifest.get("files", {})
    need({"run.py", "run.sh", "correction_overlay.py", "verify_tables.py", "Study.json", "README.md"} <= set(files),
         "Incomplete release manifest")
    for relative, digest in files.items():
        p = HERE / relative
        need(not Path(relative).is_absolute() and ".." not in Path(relative).parts
             and HERE in p.resolve().parents and p.is_file() and not p.is_symlink(),
             "Missing/redirected release file: " + relative)
        need(sha(p) == digest, "Release file changed: " + relative)
    seen = set()
    common_runtime = None
    for arm in ARMS:
        for case in CASES:
            q = case_config(arm, case)
            version = "AHDC_Test6_200K_" + arm + "_T0_" + case + "_v1"
            need(q["name"] == version and q["records"] == EVENTS
                 and q["input_hipo"] == str(RUN / INPUT_NAME)
                 and q["work_directory"] == str(RUN / (version + "_work"))
                 and q["baseline_t2_width_ns"] == 10
                 and q["iterations_per_branch"] == 5 and q["models"] == list(MODELS),
                 "Case settings differ: " + version)
            need(q["work_directory"] not in seen, "Case work directories overlap")
            seen.add(q["work_directory"])
            need(common_runtime is None or q["runtime"] == common_runtime,
                 "Case native runtimes differ")
            common_runtime = q["runtime"]
    module(HERE / "verify_tables.py", "test6_exact_table_check").verify(HERE)
    return sha(HERE / "CHECKSUMS.json")


def lock(path, create=True):
    path = Path(path)
    if not create and not path.is_file():
        return None
    need(not path.is_symlink(), "Lock path is a symlink: " + str(path))
    handle = path.open("a+" if create else "rb")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def active(path):
    if not Path(path).is_file():
        return False
    handle = lock(path, False)
    if handle is None:
        return True
    handle.close()
    return False


def basic_check():
    need(sys.version_info >= (3, 9), "Python 3.9+ is required")
    need(RUN.is_dir(), "Farm run directory is not available on this computer")
    source = RUN / INPUT_NAME
    need(source.is_file() and not source.is_symlink(), "Source HIPO missing or linked: " + str(source))
    q = case_config("Native", "Default")
    runtime = q["runtime"]
    for key in ("java", "ccdb", "exporter"):
        need(Path(runtime[key]).is_file(), "Configured runtime file missing: " + runtime[key])
    for key in ("coatjava", "groovy_lib"):
        need(Path(runtime[key]).is_dir(), "Configured runtime directory missing: " + runtime[key])
    for name in ("numpy", "matplotlib", "reportlab"):
        need(importlib.util.find_spec(name) is not None,
             "Missing existing analysis Python dependency " + name + "; use run.sh with the established ahdc_t2d_v2_python interpreter")
    for command in ("awk", "sqlite3", "nohup"):
        need(shutil.which(command), "Required farm program missing: " + command)
    need(shutil.which("mysqldump") or shutil.which("mariadb-dump"), "CCDB export needs mysqldump or mariadb-dump")
    return q


def run_logged(command, log, env=None, update=None):
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    say("START " + str(log))
    with log.open("w") as stream:
        proc = subprocess.Popen([str(x) for x in command], stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT, env=env, cwd=RUN,
                                start_new_session=True)
        started = time.monotonic()
        try:
            while True:
                try:
                    code = proc.wait(timeout=20)
                    break
                except subprocess.TimeoutExpired:
                    if update:
                        update(stage_log=str(log), child_pid=proc.pid)
                    say("RUNNING " + log.name + " | " + str(int(time.monotonic() - started)) + " s")
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
    need(code == 0, "Stage failed; see " + str(log))
    say("END " + str(log))


def case_manifest_hashes():
    return {case_config(a, c)["name"]: sha(case_dir(a, c) / "CHECKSUMS.json")
            for a in ARMS for c in CASES}


def validate_setup(path, package_sha, runtime):
    path = Path(path)
    ready = read(path)
    source = RUN / INPUT_NAME
    need(ready.get("schema") == SETUP_SCHEMA and ready.get("status") == "SETUP_VERIFIED"
         and ready.get("records") == EVENTS and ready.get("input_path") == str(source)
         and ready.get("input_stat") == stat_identity(source)
         and ready.get("package_manifest_sha256") == package_sha
         and ready.get("case_manifests") == case_manifest_hashes(),
         "Existing setup belongs to different input, code, event count or cases")
    evidence = Path(ready["input_audit"])
    need(evidence.is_file() and sha(evidence) == ready["input_audit_sha256"], "Fresh prefix audit changed")
    audit = read(evidence)
    need(audit.get("status") == "UNIQUE_PREFIX_VERIFIED" and audit["scanned_events"] == EVENTS
         and audit["byte_identical_extra_copies"] == 0 and audit["hash_candidate_pairs"] == 0
         and audit["ordered_payload_sha256"] == ready["prefix_payload_sha256"],
         "Prefix uniqueness is not verified")
    helper = module(HERE / "correction_overlay.py", "test6_overlay_guard")
    helper.validate_overlay_receipt(ready["overlay_receipt"], ready["overlay_receipt_sha256"],
                                    runtime["coatjava"], runtime["java"], verify_runtime_files=True)
    return ready


def prepare_setup(package_sha, update):
    root = setup_dir()
    need(not root.is_symlink(), "Setup directory cannot be linked")
    root.mkdir(exist_ok=True)
    held = None
    while held is None:
        held = lock(root / "Prepare.lock")
        if held is None:
            update(phase="waiting_for_shared_checks")
            time.sleep(20)
    try:
        q = case_config("Native", "Default")
        runtime = q["runtime"]
        ready_path = root / "Setup_Ready.json"
        if ready_path.is_file():
            update(phase="verifying_shared_checks")
            return validate_setup(ready_path, package_sha, runtime)
        request = root / "Setup_Request.json"
        need(not request.exists(), "Shared setup is incomplete. Keep its logs for review; it is not silently overwritten: " + str(root))
        source = RUN / INPUT_NAME
        before = stat_identity(source)
        save(request, {"package_manifest_sha256": package_sha, "input_path": str(source),
                       "input_stat": before, "records": EVENTS, "created_utc": now()})
        update(phase="native_and_corrected_contract_checks")
        helper = module(HERE / "correction_overlay.py", "test6_overlay_prepare")
        receipt_path, receipt_sha, overlay = helper.prepare_overlay(
            HERE / "Corrections", root / "CorrectedRuntime", RUN,
            runtime=runtime["coatjava"], java=runtime["java"], groovy_lib=runtime["groovy_lib"])
        update(phase="fresh_200K_uniqueness_audit")
        audit_dir = root / "InputAudit"
        audit_dir.mkdir()
        req = audit_dir / "Request.json"
        save(req, {"input": str(source), "output_dir": str(audit_dir), "events": EVENTS, "run": 22522})
        env = os.environ.copy()
        for name in ("CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"):
            env.pop(name, None)
        env.update(CLAS12DIR=overlay["runtime_directory"], COATJAVA=overlay["runtime_directory"], PYTHONDONTWRITEBYTECODE="1")
        run_logged([overlay["java"], "-Xmx2g", "-Djava.awt.headless=true", "-cp",
                    os.pathsep.join(overlay["original_classpath"]), "groovy.ui.GroovyMain",
                    HERE / "Corrections/native/NativeTask.groovy", "audit", req],
                   audit_dir / "Audit.log", env, update)
        audit_file = audit_dir / "Source_Identity.json"
        audit = read(audit_file)
        need(audit["status"] == "UNIQUE_PREFIX_VERIFIED" and audit["scanned_events"] == EVENTS
             and audit["byte_identical_extra_copies"] == audit["hash_candidate_pairs"] == 0,
             "The first 200K must be unique; no events were removed")
        update(phase="binding_input_identity")
        info = module(case_dir("Native", "Default") / "input_info.py", "test6_input_identity")
        total, prefix_hash = info.probe(runtime, EVENTS)
        need(total == audit["source_events"], "Input event count differs between native readers")
        input_sha = sha(source)
        need(stat_identity(source) == before, "Source changed during preparation")
        ready = {"schema": SETUP_SCHEMA, "status": "SETUP_VERIFIED", "records": EVENTS,
                 "input_path": str(source), "input_stat": before, "input_sha256": input_sha,
                 "source_events": total, "prefix_sha256": prefix_hash,
                 "prefix_payload_sha256": audit["ordered_payload_sha256"],
                 "prefix_sha256_definition": "SHA256 of each event payload SHA256 as lowercase hex followed by newline, in order",
                 "prefix_payload_sha256_definition": "SHA256 of complete native event payload bytes concatenated in order",
                 "input_audit": str(audit_file), "input_audit_sha256": sha(audit_file),
                 "case_manifests": case_manifest_hashes(), "package_manifest_sha256": package_sha,
                 "overlay_receipt": str(receipt_path), "overlay_receipt_sha256": receipt_sha,
                 "fixed_fallback_cutoff": datetime.now(ZoneInfo("America/New_York")).strftime("%m/%d/%Y-%H:%M:%S"),
                 "fallback_timezone": "America/New_York", "created_utc": now(),
                 "duplicates_in_prefix": 0, "duplicates_removed": 0, "old_event_mappings_used": False,
                 "supplied_tables_used_unchanged": True, "t2_width_ns_all_iterations": 10}
        save(ready_path, ready)
        return validate_setup(ready_path, package_sha, runtime)
    finally:
        held.close()


def summarize_case(arm, case):
    work = Path(case_config(arm, case)["work_directory"])
    state = optional(work / "Worker_State.json")
    return {"case": case, "status": state.get("status", "NOT_STARTED"),
            "phase": state.get("phase", "pending"), "active": active(work / "Worker.lock"),
            "error": state.get("error"), "work_directory": str(work)}


def worker(arm, fd):
    # Only this detached process is sanitized; the user's login environment is untouched.
    for name in ("CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"):
        os.environ.pop(name, None)
    directory = job_dir(arm)
    held = os.fdopen(os.dup(fd), "a+")
    os.close(fd)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = {"status": "RUNNING", "arm": arm, "pid": os.getpid(), "host": socket.getfqdn(),
             "phase": "starting", "created_utc": now()}

    def update(**values):
        state.update(values)
        state["updated_utc"] = now()
        save(directory / "Status.json", state)

    old_signals = {}

    def interrupted(signum, frame):
        raise InterruptedError("Arm coordinator interrupted by signal " + str(signum))

    for signum in (signal.SIGTERM, signal.SIGINT):
        old_signals[signum] = signal.signal(signum, interrupted)
    try:
        old_failure = directory / "Failure.json"
        if old_failure.is_file():
            history = directory / ("Previous_Failure_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                                   + "_" + str(os.getpid()) + ".json")
            old_failure.replace(history)
        update()
        package_sha = verify_package()
        need(optional(directory / "Job_Request.json").get("package_manifest_sha256") == package_sha,
             "Job package changed since launch")
        basic_check()
        prepare_setup(package_sha, update)
        update(phase="checking_three_T0_cases")
        for case in CASES:
            run_logged([sys.executable, "-B", case_dir(arm, case) / "run.py", "--check"],
                       directory / (case + "_Preflight.log"), update=update)
        update(phase="launching_three_T0_cases")
        for case in CASES:
            run_logged([sys.executable, "-B", case_dir(arm, case) / "run.py", "--start"],
                       directory / (case + "_Launch.log"), update=update)
        update(phase="baseline_and_five_iterations")
        last = None
        launched_at = time.monotonic()
        while True:
            cases = [summarize_case(arm, c) for c in CASES]
            update(cases=cases)
            line = " | ".join(c["case"] + ": " + c["status"] + " / " + c["phase"] for c in cases)
            if line != last:
                say(line)
                last = line
            failed = [c for c in cases if c["status"] == "FAILED"]
            need(not failed, "A case failed; other already-started cases remain independent: " + str(failed))
            if all(c["status"] == "COMPLETE" for c in cases):
                update(status="COMPLETE", phase="all_three_T0_cases_complete")
                say(arm + " COMPLETE: three T0 cases, five iterations for each of three methods")
                return 0
            stopped = [c for c in cases if not c["active"] and c["status"] != "COMPLETE"
                       and (c["status"] != "NOT_STARTED" or time.monotonic() - launched_at > 60)]
            need(not stopped, "Case worker is no longer active: " + str(stopped))
            time.sleep(20)
    except BaseException as error:
        update(status="FAILED", phase="failed", error=str(error))
        save(directory / "Failure.json", {"error": str(error), "traceback": traceback.format_exc()})
        say("FAILED " + str(error))
        return 2
    finally:
        for signum, handler in old_signals.items():
            signal.signal(signum, handler)
        held.close()


def start(arm):
    package_sha = verify_package()
    basic_check()
    directory = job_dir(arm)
    need(not directory.is_symlink(), "Job directory cannot be a symlink")
    directory.mkdir(exist_ok=True)
    held = lock(directory / "Worker.lock")
    if held is None:
        print(arm + " arm coordinator is already active. No duplicate job started.")
        return 0
    try:
        request = {"arm": arm, "package_manifest_sha256": package_sha,
                   "input_path": str(RUN / INPUT_NAME), "records": EVENTS}
        old = optional(directory / "Job_Request.json")
        need(not old or old == request, "Existing job belongs to different code or settings")
        if optional(directory / "Status.json").get("status") == "COMPLETE":
            print(arm + " is already complete. Use --status.")
            return 0
        save(directory / "Job_Request.json", request)
        with (directory / "worker.log").open("a") as log:
            proc = subprocess.Popen([sys.executable, "-u", "-B", str(HERE / "run.py"), "--worker", "--arm", arm,
                                     "--worker-lock-fd", str(held.fileno())],
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    cwd=RUN, start_new_session=True, pass_fds=(held.fileno(),),
                                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        print("Started " + arm + " arm coordinator, PID " + str(proc.pid))
        print("Three T0 cases; first 200,000 current source events; five iterations per fitting method.")
        print("Log: " + str(directory / "worker.log"))
        print("The job continues after disconnecting. Shared checks/preparation run once.")
        return 0
    finally:
        held.close()


def status(arms):
    for arm in arms:
        directory = job_dir(arm)
        state = optional(directory / "Status.json")
        print("\n" + arm + " study")
        print("Arm coordinator:", state.get("status", "NOT_STARTED"), state.get("phase", ""))
        print("Active:", "yes" if active(directory / "Worker.lock") else "no")
        if state.get("error"):
            print("error:", state["error"])
        print("Arm log:", directory / "worker.log")
        for case in CASES:
            print("\n" + arm + " / " + case)
            subprocess.run([sys.executable, "-B", str(case_dir(arm, case) / "run.py"), "--status"], check=False)
    print("\n--status only reads state; it never starts or resumes work.")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = p.add_mutually_exclusive_group(required=True)
    actions.add_argument("--start", action="store_true", help="Start/resume one detached study arm")
    actions.add_argument("--status", action="store_true", help="Read-only status of one or both arms")
    actions.add_argument("--check", action="store_true", help="Read-only package and farm availability check")
    actions.add_argument("--self-test", action="store_true", help="Controlled local package tests; no farm input used")
    actions.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--arm", choices=ARMS)
    p.add_argument("--worker-lock-fd", type=int, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if (a.start or a.worker) and not a.arm:
        p.error("--start requires --arm Native or --arm Corrected")
    if a.worker:
        need(a.worker_lock_fd is not None, "Worker requires inherited lock")
        return worker(a.arm, a.worker_lock_fd)
    if a.status:
        return status((a.arm,) if a.arm else ARMS)
    verify_package()
    if a.self_test:
        return subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", str(HERE / "tests")], cwd=HERE).returncode
    if a.check:
        basic_check()
        print("PACKAGE AND FARM AVAILABILITY PASS. No job, fit, reconstruction, CCDB assignment or duplicate removal started.")
        return 0
    return start(a.arm)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print("ERROR:", error, file=sys.stderr)
        raise SystemExit(2)
