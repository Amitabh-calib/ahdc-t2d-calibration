#!/usr/bin/env python3
"""Existing file, CCDB and runtime helpers used by the D-only run.py entry point."""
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
import socket
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone

if sys.version_info < (3, 9):
    raise SystemExit("ERROR: Python 3.9 or newer is required (the study validator uses zoneinfo)")

HERE = Path(__file__).resolve().parent
_support_spec=importlib.util.spec_from_file_location('diagnostic_support', HERE/'DiagnosticSupport.py')
_support=importlib.util.module_from_spec(_support_spec); _support_spec.loader.exec_module(_support)
VENDOR = HERE / "vendor/clas12-ahdc-calibration"
sys.path.insert(0, str(VENDOR / "python"))
from ahdc_calibration import cli as native_cli
from ahdc_calibration.config import (
    ConfigurationError, canonical_digest, config_from_dict, file_sha256,
    verify_execution_runtime,
)
from ahdc_calibration.study import validate_study

WORKFLOW = VENDOR / "suites/alert/ahdc/src/main/resources/workflows/ordinary"


def need(condition, message):
    if not condition:
        raise ConfigurationError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def freeze_json(path, value):
    path = Path(path)
    if path.exists():
        need(read_json(path) == value, "Frozen settings differ: " + str(path))
    else:
        atomic_json(path, value)


def safe_file(base, relative):
    base = Path(base).resolve()
    relative = Path(relative)
    need(not relative.is_absolute() and relative.parts and ".." not in relative.parts,
         "Unsafe relative path: " + str(relative))
    target = base / relative
    for parent in (target,) + tuple(target.parents):
        if parent == base:
            break
        need(not parent.is_symlink(), "Symbolic link in committed evidence: " + str(parent))
    need(base in target.resolve().parents and target.is_file(),
         "Committed evidence is missing: " + str(target))
    return target


def config_for_input(raw, input_path):
    value = dict(raw)
    value["input_hipo"] = str(Path(input_path).resolve())
    return config_from_dict(value)


def next_attempt(parent):
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    numbers = [int(p.name[8:]) for p in parent.glob("attempt_*")
               if p.is_dir() and p.name[8:].isdigit()]
    target = parent / ("attempt_%03d" % (max(numbers, default=0) + 1))
    target.mkdir()
    return target


def clean_env(config, database=None, cache=None):
    environment = os.environ.copy()
    for name in ("CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS",
                 "CCDB_CONNECTION", "CCDB_DATABASE", "CCDB_USER", "CCDB_PASS", "CCDB_PASSWORD",
                 "PYTORCH_LIBRARY_PATH", "PYTORCH_VERSION", "PYTORCH_FLAVOR", "DJL_DEFAULT_ENGINE"):
        environment.pop(name, None)
    environment.update(CLAS12DIR=str(config.coatjava), COATJAVA=str(config.coatjava),
                       COATJAVA_HOME=str(config.coatjava), TZ="America/New_York",
                       DJL_OFFLINE="true")
    if cache is not None:
        environment["DJL_CACHE_DIR"] = str(cache)
    if database is not None:
        environment["CCDB_CONNECTION"] = "sqlite:///" + str(Path(database).resolve())
    return environment


def run_logged(command, log, cwd, environment, lock_fd=None):
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        process = subprocess.run([str(x) for x in command], cwd=str(cwd), env=environment,
                                 stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                 pass_fds=_support.inherited_fds(lock_fd), check=False)
    need(process.returncode == 0,
         "Command exited with status %d; see %s" % (process.returncode, log))


def hash_with_progress(path, label):
    digest = hashlib.sha256()
    total = Path(path).stat().st_size
    done, last = 0, time.monotonic()
    print("HASH START:", label, total, "bytes", flush=True)
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
            done += len(block)
            if time.monotonic() - last >= 30:
                print("HASH:", label, done, "/", total, "bytes", flush=True)
                last = time.monotonic()
    print("HASH DONE:", label, flush=True)
    return digest.hexdigest()


def evidence_hashes(directory, excluded=()):
    result = {}
    for path in sorted(Path(directory).rglob("*")):
        if path.is_file() and not path.is_symlink() and path.suffix.lower() not in excluded:
            result[str(path.relative_to(directory))] = file_sha256(path)
    return result


def verified_reference_clone(root, config, lock_fd):
    parent = root / "Inputs/ReferenceCCDB"
    marker = parent / "COMPLETE.json"
    if marker.is_file():
        receipt = read_json(marker)
        need(receipt.get("status") == "REFERENCE_CLONE_COMPLETE", "Invalid reference clone marker")
        database = safe_file(parent, receipt["database"])
        snapshot = safe_file(parent, receipt["snapshot"])
        need(file_sha256(database) == receipt["database_sha256"] and
             file_sha256(snapshot) == receipt["snapshot_sha256"], "Reference clone evidence changed")
        return database
    completed = []
    for old in sorted(parent.glob("attempt_*"), reverse=True):
        snapshots = list((old / "Clone").glob("CCDB_clone_*/Snapshot.json"))
        if len(snapshots) == 1 and read_json(snapshots[0]).get("status") == "created_integrity_checked":
            completed.append(old)
    attempt = completed[0] if completed else next_attempt(parent)
    output = attempt / "Clone"
    if not completed:
        atomic_json(parent / "State.json", {"stage": "FRESH_REFERENCE_CLONE", "attempt": str(attempt), "time": now()})
        run_logged([sys.executable, WORKFLOW / "Clone_Fresh_CCDB.py", "--directory", output,
                    "--exporter", config.exporter], attempt / "Clone.log", root,
                   clean_env(config), lock_fd)
    snapshots = list(output.glob("CCDB_clone_*/Snapshot.json"))
    databases = list(output.glob("CCDB_fresh_*.sqlite"))
    need(len(snapshots) == 1 and len(databases) == 1, "Fresh reference clone output is ambiguous")
    snapshot, database = snapshots[0], databases[0]
    record = read_json(snapshot)
    digest = file_sha256(database)
    need(record.get("status") == "created_integrity_checked" and
         record.get("source_type") == "new_live_mysql_dump" and
         record.get("existing_sqlite_input") is None and record.get("sqlite_sha256") == digest,
         "Reference clone did not pass its native integrity/provenance checks")
    atomic_json(marker, {"status": "REFERENCE_CLONE_COMPLETE", "database": str(database.relative_to(parent)),
                         "database_sha256": digest, "snapshot": str(snapshot.relative_to(parent)),
                         "snapshot_sha256": file_sha256(snapshot), "time": now()})
    return database


