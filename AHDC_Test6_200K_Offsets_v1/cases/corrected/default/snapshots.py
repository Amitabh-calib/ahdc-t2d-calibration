#!/usr/bin/env python3
"""Export one completed native recook while independent reconstruction continues.

Only immutable COMPLETE-selected compact evidence is opened. Detector HIPO,
SQLite databases and runtime JARs are neither read nor copied. The numerical
presentation is rendered from the copied, verified evidence, without fitting.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import uuid
import zipfile
from datetime import datetime, timezone

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
MODELS = ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT", "CAUCHY")
CONTEXT_FIELDS = ("study_sha256", "run", "variation", "t0_input_sha256", "t0_config_sha256")
COMPACT_SUFFIXES = {".json", ".txt", ".tsv", ".csv", ".log", ".md", ".py", ".groovy", ".csh", ".sh", ".pdf", ".png", ".svg", ".yaml", ".yml"}
VERSION = "AHDC_Test6_200K_Corrected_T0_Default_v1"
STUDY_ID = "run022522-test6-200k-v1-corrected-ordinary-t0-default-5cycles"
SOURCE_RECORDS = 200_000
SKIM_NAME = "Run022522_Test6_200K_Offsets_v1_Wires_ADCgt500.hipo"
PDF_NAME = VERSION + "_Results.pdf"
T0_FILE = 'T0_Default_Reference.tsv'
T0_SHA256 = '2985862f81008840c07af91db8896619ece5ce51195b1ddd187a3bde5d740973'


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def source_description(source):
    """Read the selected input identity and verify the 200,000-row window."""
    size = source.get("stat", {}).get("bytes")
    total = source.get("expected_source_records")
    raw = source.get("path")
    path = Path(raw) if isinstance(raw, str) else Path()
    name = path.name
    need(type(source.get("used_records")) is int and source["used_records"] == SOURCE_RECORDS
         and type(size) is int and size > 0 and type(total) is int
         and total >= SOURCE_RECORDS and path.is_absolute() and ".." not in path.parts
         and path.suffix.lower() == ".hipo" and raw.endswith(name)
         and raw.isprintable() and "\\" not in name
         and isinstance(source.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", source["sha256"]),
         "Source identity must specify a HIPO file with at least 200,000 records and exactly 200,000 used")
    return {"source_file": name, "source_bytes": size, "source_records_total": total,
            "source_sha256": source["sha256"]}


def read_json(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp." + uuid.uuid4().hex)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def compact_name(name):
    name = str(name)
    relative = PurePosixPath(name)
    return (not relative.is_absolute() and bool(relative.parts) and ".." not in relative.parts and "\\" not in name
            and (relative.suffix.lower() in COMPACT_SUFFIXES or name.lower().endswith((".tsv.gz", ".csv.gz"))))


def inside_file(base, value):
    """Resolve a declared compact file without following symlinks outside its root."""
    base = Path(base).resolve()
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = base / candidate
    need(".." not in candidate.parts, "Parent traversal in snapshot evidence path")
    resolved = candidate.resolve()
    need(resolved.is_relative_to(base) and resolved != base, "Snapshot evidence is outside its declared root: " + str(value))
    for part in (candidate,) + tuple(candidate.parents):
        if part == base:
            break
        need(not part.is_symlink(), "Symbolic link in snapshot evidence: " + str(value))
    need(compact_name(str(resolved.relative_to(base))), "Noncompact file requested for snapshot: " + str(value))
    need(resolved.is_file(), "Missing declared snapshot evidence: " + str(value))
    return resolved


def selection(method=None, iteration=None):
    if method is None:
        need(iteration in (None, 0), "A recook iteration requires a native method")
        return "BASELINE", {}, None, 0
    need(method in MODELS, "Unknown native method: " + str(method))
    need(type(iteration) is int and 1 <= iteration <= 5, "Recook iteration must be an integer from 1 through 5")
    return f"{method}_Recook{iteration:02d}", {method: ([iteration - 1, iteration] if iteration > 1 else [iteration])}, method, iteration


def receipt_path(work, method=None, iteration=None):
    label, _, _, _ = selection(method, iteration)
    return Path(work) / "Exports" / label / "COMPLETE.json"


def destination_path(work, method=None, iteration=None):
    label, _, _, _ = selection(method, iteration)
    return Path(work).resolve().parent / (VERSION + "_Exports") / (label + "_Results.zip")


def completed_exports(work):
    """Read existing per-export completion metadata; export_one verifies ZIP bytes."""
    result = []
    for method, iteration in [(None, None)] + [(m, n) for m in MODELS for n in range(1, 6)]:
        path = receipt_path(work, method, iteration)
        if path.is_file():
            receipt = read_json(path)
            need(receipt.get("status") == "COMPLETE", "Malformed snapshot completion: " + str(path))
            result.append(receipt)
    return result


def available_exports(suite):
    """Return explicit completed recook requests, without examining any attempt directory."""
    suite = Path(suite)
    result = []
    if (suite / "CommonBaseline/COMPLETE.json").is_file():
        result.append({"method": None, "iteration": None, "label": "BASELINE"})
    for method in MODELS:
        for iteration in range(1, 6):
            if (suite / method / f"Iter{iteration}/Recook/COMPLETE.json").is_file():
                result.append({"method": method, "iteration": iteration, "label": f"{method}_Recook{iteration:02d}"})
    return result


def stage_names(selections):
    result = ["StartingCalibration", "CommonBaseline"]
    for method, iterations in selections.items():
        for iteration in iterations:
            result.extend(f"{method}/Iter{iteration}/{stage}" for stage in ("Fit", "Calibration", "Recook"))
    return result


def input_context(work, suite, package, method, iteration):
    label, selections, method, iteration = selection(method, iteration)
    suite_file = inside_file(suite, "Suite.json")
    state = read_json(suite_file)
    need(state.get("fit_distance") == "doca - residual", "Snapshots require the native D suite")
    policy = state.get("policy", {})
    need(state.get("t0_input_sha256") == T0_SHA256, "Snapshot belongs to a different t0 table")
    need(state.get("study", {}).get("study_id") == STUDY_ID and state.get("run") == 22522 and
         state.get("variation") == "rgl_spring2025" and state.get("production_time_literal") == "09/11/2026-10:00:00",
         "Expected the Test 6 D T0 default study for run 022522 at the production timestamp")
    need(policy.get("fit_residual_field") == "AHDC::hits.residual" and
         policy.get("fit_distance") == "doca - residual" and
         policy.get("selection_validation_distance") == "doca - residual",
         "Snapshots require ordinary D for both selection and fitting")
    need(policy.get("iterations") == 5 and policy.get("models") == list(MODELS), "Snapshots require the D-only five-cycle native study")
    records = state.get("source_prefix_records", state.get("study", {}).get("source_records"))
    need(records == SOURCE_RECORDS and state.get("study", {}).get("source_records") == SOURCE_RECORDS,
         "Test 6 D snapshots require the first 200,000 records of the selected input")
    need(state.get("study", {}).get("input_filename") == SKIM_NAME, "Test 6 D requires the 200K wire skim")
    expected = {name: state.get(name) for name in CONTEXT_FIELDS}
    need(all(value is not None for value in expected.values()), "Suite calibration/source context is incomplete")
    stages, seals = {}, {}
    for relative in stage_names(selections):
        path = inside_file(suite, relative + "/COMPLETE.json")
        item = read_json(path)
        need(item.get("status") == "COMPLETE", "Requested stage is not COMPLETE: " + relative)
        need(all(item.get(k) == v for k, v in expected.items()), "Completed snapshot stage has a different context: " + relative)
        need(isinstance(item.get("compact_evidence_sha256"), dict) and item["compact_evidence_sha256"],
             "Completed D-only stage lacks compact evidence seals: " + relative)
        need(isinstance(item.get("attempt"), str), "Completed stage does not name its immutable attempt: " + relative)
        attempt = Path(item["attempt"]).resolve()
        need(attempt.is_relative_to((suite / relative).resolve()), "Selected attempt is outside its completed stage: " + relative)
        stages[relative] = item
        seals[relative + "/COMPLETE.json"] = sha(path)
    source_file = inside_file(work, "Source_Identity.json")
    source = read_json(source_file)
    source_info = source_description(source)
    manifest_file = inside_file(package, "CHECKSUMS.json")
    package_manifest = read_json(manifest_file)
    need(package_manifest.get("version") == VERSION, "Use the D-only analysis package for independent recook exports")
    recorded = package_manifest.get("files", {})
    need(recorded.get("inputs/" + T0_FILE) == T0_SHA256, "Snapshot package uses a different t0 reference table")
    need({"report.py", "requirements-presentation.txt"}.issubset(recorded),
         "Package manifest does not seal the portable report and dependencies")
    report_file = inside_file(package, "report.py")
    need(sha(report_file) == recorded["report.py"], "Analysis report code differs from the D-only package manifest")
    context = {"version": VERSION, "t0_file": T0_FILE, "t0_file_role": "verification_only", "t0_source": "production_ccdb", "study_id": STUDY_ID, "distance": "doca - residual", "label": label, "method": method, "iteration": iteration,
               "selections": selections, "original_suite": str(suite), "suite_json_sha256": sha(suite_file),
               "completed_stages_sha256": seals, "source_identity_sha256": sha(source_file),
               **source_info, "source_records_used": records, "wire_skim": SKIM_NAME,
               "analysis_report_sha256": recorded["report.py"], "package_manifest_sha256": sha(manifest_file),
               "calibration_context": expected}
    return context, stages, package_manifest


def collect_inputs(work, suite, package, context, stages, package_manifest):
    files = {}

    def add(root, value, archive_name, expected=None):
        need(compact_name(archive_name), "Unsafe/noncompact archive member: " + archive_name)
        path = inside_file(root, value)
        digest = sha(path)
        need(expected is None or digest == expected, "Completed compact evidence changed: " + str(path))
        item = {"source": path, "sha256": digest, "bytes": path.stat().st_size}
        if archive_name in files:
            need(files[archive_name] == item, "Conflicting snapshot evidence paths: " + archive_name)
        files[archive_name] = item
        return path

    def suite_add(value, expected=None):
        path = inside_file(suite, value)
        return add(suite, path, "Native_Suite/" + str(path.relative_to(suite)), expected)

    suite_add("Suite.json", context["suite_json_sha256"])
    code_manifest_path = suite_add("Code/SHA256.json")
    code_manifest = read_json(code_manifest_path)
    need(isinstance(code_manifest, dict) and code_manifest, "Missing immutable native workflow code manifest")
    for relative, digest in code_manifest.items():
        path = inside_file(suite / "Code", relative)
        suite_add(path, digest)
    for name, field in (("T0_Input.txt", "t0_input_sha256"), ("T0_Config.json", "t0_config_sha256")):
        if name in code_manifest:
            need(code_manifest[name] == context["calibration_context"][field], "Frozen code/t0 context differs: " + name)
    for relative, item in stages.items():
        suite_add(relative + "/COMPLETE.json", context["completed_stages_sha256"][relative + "/COMPLETE.json"])
        attempt = Path(item["attempt"]).resolve()
        for name, digest in item["compact_evidence_sha256"].items():
            suite_add(inside_file(attempt, name), digest)
        # Fit input identities are sealed beside the chosen attempt, not in it.
        if "inputs_sha256" in item:
            suite_add(relative + "/Inputs.json", item["inputs_sha256"])
        # Selected numerical tables are already sealed by the completed recount.
        if "analysis_dir" in item:
            analysis = Path(item["analysis_dir"]).resolve()
            need(analysis.is_relative_to(attempt), "Completed analysis is outside the selected recook attempt")
            hashes = item.get("analysis_sha256", {})
            need(isinstance(hashes, dict) and {"selected_hits.tsv.gz", "Counts.json"}.issubset(hashes),
                 "Completed recook lacks selected numerical seals")
            count_attempt = analysis.parent
            count_marker = inside_file(count_attempt, "ANALYSIS_COMPLETE.json")
            count = read_json(count_marker)
            need(count.get("status") == "ANALYSIS_COMPLETE"
                 and all(count.get(k) == v for k, v in context["calibration_context"].items()),
                 "Selected recount completion has a different context")
            need(count.get("analysis_sha256") == hashes, "Recook and selected recount numerical seals disagree")
            count_seals = count.get("evidence_sha256", {})
            need(isinstance(count_seals, dict) and all(count_seals.get("Analysis/" + name) == digest
                 for name, digest in hashes.items()), "Selected recount evidence does not seal the same numerical inputs")
            suite_add(count_marker)
            for name, digest in count_seals.items():
                if name == "Count_Request.json" or (name.startswith("Export/") and name.endswith(".json")):
                    suite_add(inside_file(count_attempt, name), digest)
            for name, digest in hashes.items():
                suite_add(inside_file(analysis, name), digest)
            audit = analysis / "DistanceAudit.json"
            if "DistanceAudit.json" in hashes:
                extra = read_json(audit).get("completed_analysis_files_sha256", {})
                need(isinstance(extra, dict), "Malformed completed distance-audit file seals")
                for name, digest in extra.items():
                    suite_add(inside_file(analysis, name), digest)
        # Native calibration/t0 payloads may be shared with StartingCalibration.
        for pathkey, hashkey in (("table", "table_sha256"), ("actual_t0_table", "actual_t0_sha256"),
                                 ("expected_t0_table", "expected_t0_sha256"), ("t0_provenance", "t0_provenance_sha256")):
            if pathkey in item:
                need(hashkey in item, "Unsealed completed payload: " + pathkey)
                suite_add(item[pathkey], item[hashkey])

    add(work, "Source_Identity.json", "Evidence/Source_Identity.json", context["source_identity_sha256"])
    # Provenance receipts only: never follow their HIPO/database/runtime paths.
    for relative in ("Suite_Link.json",):
        if (work / relative).is_file():
            add(work, relative, "Evidence/" + relative)
    clone = work / "Inputs/ReferenceCCDB/COMPLETE.json"
    if clone.is_file():
        document = read_json(clone)
        add(work, clone, "Evidence/Fresh_CCDB_COMPLETE.json")
        if "snapshot" in document:
            path = inside_file(clone.parent, document["snapshot"])
            add(work, path, "Evidence/Fresh_CCDB_Snapshot.json", document.get("snapshot_sha256"))
    wire = work / "Inputs/SourceWire/COMPLETE.json"
    if wire.is_file():
        document = read_json(wire)
        add(work, wire, "Evidence/SourceWire/COMPLETE.json")
        relative = document.get("skim_report")
        if relative:
            need(relative in document.get("evidence_sha256", {}), "Wire-skim report lacks its completed seal")
            path = inside_file(wire.parent, relative)
            add(work, path, "Evidence/SourceWire/Skim.json", document["evidence_sha256"][relative])
    origins = work / "Base_Runtime_Origins/COMPLETE.json"
    if origins.is_file():
        document = read_json(origins)
        need(document.get("status") == "NATIVE_ORIGINS_COMPLETE", "Native origin evidence is not complete")
        add(work, origins, "Evidence/Base_Runtime_Origins/COMPLETE.json")
        path = inside_file(origins.parent, document["receipt"])
        add(work, path, "Evidence/Base_Runtime_Origins/Native_Origins.json", document["sha256"])
    # Small portable renderer and readable method/provenance documentation.
    package_names = ("report.py", "requirements-presentation.txt", "configuration.json", "inputs/" + T0_FILE,
                     "reference/Scope_And_Changes.md", "reference/Official_Source_Anchors.md", "reference/Official_ALERT_14_2_0.json")
    for name in package_names:
        if name in package_manifest["files"]:
            add(package, name, "Macro/" + name, package_manifest["files"][name])
    add(package, "CHECKSUMS.json", "Macro/Source_Package_CHECKSUMS.json", context["package_manifest_sha256"])
    return files


def copy_verified(files, payload):
    manifest = {}
    for name, item in sorted(files.items()):
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        digest, length = hashlib.sha256(), 0
        with item["source"].open("rb") as source, target.open("xb") as output:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                output.write(block)
                digest.update(block)
                length += len(block)
        need(length == item["bytes"] and digest.hexdigest() == item["sha256"],
             "Completed evidence changed while copying: " + str(item["source"]))
        manifest[name] = {"sha256": digest.hexdigest(), "bytes": length}
    return manifest


def render_report(package, copied_suite, selections, output):
    cache = Path(output).parent.parent / "matplotlib-cache"
    cache.mkdir(parents=True, exist_ok=True)
    environment = {"MPLCONFIGDIR": str(cache), "MPLBACKEND": "Agg", "OMP_NUM_THREADS": "1",
                   "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    previous = {key: os.environ.get(key) for key in environment}
    try:
        os.environ.update(environment)
        spec = importlib.util.spec_from_file_location("native_t2d_snapshot_report_" + uuid.uuid4().hex, package / "report.py")
        report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(report)
        study = report.Study(copied_suite, selections=selections)
        result = report.render(study, output)
        return study, result
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def archive_manifest(context, files):
    return {"version": VERSION, "snapshot_kind": "completed_recook", "original_suite": context["original_suite"],
            "source_sha256": context["source_sha256"], "source_records_used": context["source_records_used"],
            "context": context, "selections": context["selections"], "files": files,
            "hipo_sqlite_runtime_included": False, "new_native_fitting": False, "created": now()}


def verify_archive(path, context):
    with zipfile.ZipFile(path) as archive:
        names = [item.filename for item in archive.infolist() if not item.is_dir()]
        need(len(set(names)) == len(names), "Duplicate member in completed snapshot ZIP")
        need(all(compact_name(name) for name in names), "Noncompact/unsafe member in snapshot ZIP")
        need("EXPORT_MANIFEST.json" in names, "Snapshot lacks portable export manifest")
        manifest = json.loads(archive.read("EXPORT_MANIFEST.json"))
        need(manifest.get("context") == context, "Snapshot ZIP belongs to different completed inputs")
        entries = manifest.get("files", {})
        need(set(entries) == set(names) - {"EXPORT_MANIFEST.json"}, "Snapshot ZIP and content manifest differ")
        need("Presentation/" + PDF_NAME in entries and "Macro/report.py" in entries and "Native_Suite/Suite.json" in entries,
             "Snapshot lacks its presentation, renderer or suite context")
        for name, expected in entries.items():
            digest, length = hashlib.sha256(), 0
            with archive.open(name) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                    length += len(block)
            need(length == expected["bytes"] and digest.hexdigest() == expected["sha256"], "Snapshot member checksum differs: " + name)
    return manifest


def publish_archive(temporary, destination):
    # Both are in the same export directory. link() publishes atomically and
    # refuses to overwrite any independently created destination.
    os.link(temporary, destination)
    Path(temporary).unlink()


def export_one(work, suite, method=None, iteration=None, package=None):
    work, suite, package = Path(work).resolve(), Path(suite).resolve(), Path(package or HERE).resolve()
    need(work.is_dir() and suite.is_dir(), "Work directory and suite must already exist")
    need(suite.is_relative_to(work), "Requested native suite is outside this work directory")
    label, selections, method, iteration = selection(method, iteration)
    checkpoint = receipt_path(work, method, iteration).parent
    need(not checkpoint.is_symlink(), "Export checkpoint must not be a symbolic link")
    checkpoint.mkdir(parents=True, exist_ok=True)
    with (checkpoint / "Export.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "IN_PROGRESS", "label": label, "method": method, "iteration": iteration}
        context, stages, package_manifest = input_context(work, suite, package, method, iteration)
        destination = destination_path(work, method, iteration)
        destination.parent.mkdir(parents=True, exist_ok=True)
        complete, sealed = checkpoint / "COMPLETE.json", checkpoint / "SEALED.json"

        def result_from_seal(saved):
            need(saved.get("context") == context, "Existing snapshot belongs to different immutable completed inputs")
            need(saved.get("results_zip") == str(destination), "Snapshot destination identity changed")
            candidate = destination if destination.is_file() else Path(saved["temporary_zip"])
            need(candidate.parent == destination.parent and candidate.is_file() and not candidate.is_symlink(),
                 "Verified snapshot archive is missing or unsafe")
            need(candidate.stat().st_size == saved["results_zip_bytes"] and sha(candidate) == saved["results_zip_sha256"],
                 "Completed snapshot archive changed")
            verify_archive(candidate, context)
            if candidate != destination:
                need(not destination.exists(), "Unrecognized snapshot destination already exists")
                publish_archive(candidate, destination)
            return {"status": "COMPLETE", "version": VERSION, "label": label, "method": method, "iteration": iteration,
                    "selections": selections, "context": context, "results_zip": str(destination),
                    "results_zip_sha256": saved["results_zip_sha256"], "results_zip_bytes": saved["results_zip_bytes"],
                    "completed": saved.get("completed", now()), "presentation": "Presentation/" + PDF_NAME}

        if complete.is_file():
            saved = read_json(complete)
            need(saved.get("status") == "COMPLETE" and destination.is_file(), "Completed snapshot ZIP is missing")
            result_from_seal(saved)
            return {**saved, "reused": True}
        if sealed.is_file():
            saved = read_json(sealed)
            need(saved.get("status") == "SNAPSHOT_ARCHIVE_VERIFIED", "Malformed sealed snapshot receipt")
            need(saved.get("context") == context, "Sealed snapshot belongs to different immutable completed inputs")
            if destination.is_file() or Path(saved.get("temporary_zip", "")).is_file():
                done = result_from_seal(saved)
                atomic_json(complete, done)
                return {**done, "recovered": True}
        need(not destination.exists(), "Unrecognized snapshot ZIP already exists; preserve it and inspect provenance")
        attempts = [int(p.name.split("_")[1]) for p in checkpoint.iterdir()
                    if p.is_dir() and re.fullmatch(r"attempt_[0-9]+", p.name)]
        attempt = checkpoint / f"attempt_{max(attempts, default=0) + 1:03d}"
        attempt.mkdir()
        payload = attempt / "Payload"
        payload.mkdir()
        temporary = destination.with_name(destination.name + ".pending." + uuid.uuid4().hex)
        try:
            print("Preparing completed snapshot: " + label, flush=True)
            atomic_json(attempt / "Request.json", context)
            files = collect_inputs(work, suite, package, context, stages, package_manifest)
            manifest_files = copy_verified(files, payload)
            # The preliminary manifest enables checked relocation of receipt paths
            # before the report reads the frozen evidence rather than the live suite.
            atomic_json(payload / "EXPORT_MANIFEST.json", archive_manifest(context, manifest_files))
            render_manifest = payload / "Evidence/Render_Input_Manifest.json"
            render_manifest.parent.mkdir(parents=True, exist_ok=True)
            render_manifest.write_bytes((payload / "EXPORT_MANIFEST.json").read_bytes())
            manifest_files["Evidence/Render_Input_Manifest.json"] = {"sha256": sha(render_manifest), "bytes": render_manifest.stat().st_size}
            print("Rendering saved selected-hit evidence: " + label, flush=True)
            study, summary = render_report(payload / "Macro", payload / "Native_Suite", selections, payload / "Presentation")
            need(study.selections == selections, "Report loaded a different recook selection")
            need(set(study.selected_stage_directories) == set(stage_names(selections)), "Report consumed an unrequested stage")
            for relative, identity in study.evidence.items():
                need(manifest_files.get("Native_Suite/" + relative) == identity, "Report consumed evidence outside the frozen input closure")
            report_marker = read_json(payload / "Presentation/REPORT_COMPLETE.json")
            need(report_marker.get("status") == "REPORT_COMPLETE", "Snapshot presentation did not complete")
            for name, identity in report_marker["files"].items():
                path = inside_file(payload / "Presentation", name)
                need(sha(path) == identity["sha256"] and path.stat().st_size == identity["bytes"], "Snapshot report output changed")
                manifest_files["Presentation/" + name] = identity
            marker = payload / "Presentation/REPORT_COMPLETE.json"
            manifest_files["Presentation/REPORT_COMPLETE.json"] = {"sha256": sha(marker), "bytes": marker.stat().st_size}
            readme = payload / "README_SNAPSHOT.md"
            args = "--baseline-only" if method is None else f"--method {method} --iteration {iteration}"
            selected_file = payload / "selection.json"
            atomic_json(selected_file, {"t0_file": T0_FILE, "t0_file_role": "verification_only", "t0_source": "production_ccdb", "study_id": STUDY_ID, "distance": "doca - residual", "label": label, "method": method, "iteration": iteration,
                        "version": VERSION, "source_records_used": context["source_records_used"],
                        "source_file": context["source_file"], "wire_skim": SKIM_NAME,
                        "source_records_total": context["source_records_total"], "source_bytes": context["source_bytes"],
                        "selections": selections, "original_suite": str(suite),
                        "portable_rerender_command": f"python3 Macro/report.py --suite Native_Suite --output Presentation_Rerender {args}",
                        "native_fits_run_by_export": 0, "uncompleted_stages_included": False})
            manifest_files[selected_file.name] = {"sha256": sha(selected_file), "bytes": selected_file.stat().st_size}
            readme.write_text(
                "# Test 6 D  /  T0 default\n\n"
                + f"Run 022522 uses the first {SOURCE_RECORDS:,} of {context['source_records_total']:,} input records from `{context['source_file']}` in source order.\n\n"
                + f"This immutable bundle contains {label}, the common baseline, and the immediately preceding recook when available. "
                + "Only the named completed stages are included. Other branches and later cycles can continue independently.\n\n"
                + "Open `Presentation/" + PDF_NAME + "`. Numerical tables are beside it. `Native_Suite` contains the selected completed evidence, native fits, applied calibration tables and t0 provenance.\n\n"
                + "All 576 wire offsets come from production CCDB for run 022522, variation rgl_spring2025, at the historical production time. "
                + f"`Macro/inputs/{T0_FILE}` is included only for verification.\n\n"
                + "Run the following commands from the extracted ZIP folder to render a new presentation.\n\n```sh\n"
                + "python3 -m pip install -r Macro/requirements-presentation.txt\n"
                + f"python3 Macro/report.py --suite Native_Suite --output Presentation_Rerender {args}\n```\n\n"
                + "Rendering performs analysis of the saved selected-hit tables only. It performs no new calibration fit, reconstruction, HIPO read or CCDB access. "
                + "Original absolute receipt paths are remapped only within the verified exported suite. `EXPORT_MANIFEST.json` records all archived file hashes. "
                + "The original source HIPO, SQLite databases, runtime JARs and uncompleted stages remain on the farm.\n",
                encoding="utf-8")
            manifest_files[readme.name] = {"sha256": sha(readme), "bytes": readme.stat().st_size}
            atomic_json(payload / "EXPORT_MANIFEST.json", archive_manifest(context, manifest_files))
            # Only COMPLETE/source/code anchors are reread; active branches are not.
            again, _, _ = input_context(work, suite, package, method, iteration)
            need(again == context, "Completed input identity changed during snapshot construction")
            with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
                for name in sorted(manifest_files) + ["EXPORT_MANIFEST.json"]:
                    info = zipfile.ZipInfo(name)
                    info.compress_type = zipfile.ZIP_STORED if name.lower().endswith((".gz", ".png", ".pdf")) else zipfile.ZIP_DEFLATED
                    with (payload / name).open("rb") as source, archive.open(info, "w", force_zip64=True) as output:
                        for block in iter(lambda: source.read(1024 * 1024), b""):
                            output.write(block)
            verify_archive(temporary, context)
            temporary.chmod(0o444)
            saved = {"status": "SNAPSHOT_ARCHIVE_VERIFIED", "context": context, "temporary_zip": str(temporary),
                     "results_zip": str(destination), "results_zip_sha256": sha(temporary),
                     "results_zip_bytes": temporary.stat().st_size, "completed": now(), "pages": summary.get("pages")}
            atomic_json(sealed, saved)
            publish_archive(temporary, destination)
            done = result_from_seal(saved)
            atomic_json(complete, done)
            return done
        except Exception as error:
            atomic_json(checkpoint / "FAILED.json", {"status": "FAILED", "label": label, "context": context,
                        "attempt": str(attempt), "error": type(error).__name__ + ": " + str(error), "time": now(),
                        "native_worker_untouched": True})
            if temporary.exists() and not sealed.is_file():
                temporary.unlink()
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--suite", required=True, type=Path)
    parser.add_argument("--package", type=Path, default=HERE)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--method", choices=MODELS)
    group.add_argument("--baseline-only", action="store_true")
    group.add_argument("--completed", action="store_true")
    parser.add_argument("--iteration", type=int)
    args = parser.parse_args(argv)
    need(args.method is not None or args.iteration is None, "--iteration requires --method")
    if args.completed:
        requests = available_exports(args.suite)
    else:
        requests = [{"method": args.method, "iteration": args.iteration}]
    failures = []
    for request in requests:
        try:
            result = export_one(args.work, args.suite, request["method"], request["iteration"], args.package)
            if result["status"] == "COMPLETE":
                print("Snapshot ready: " + result["results_zip"], flush=True)
            else:
                print("Snapshot already in progress: " + result["label"], flush=True)
        except Exception as error:
            failures.append(str(error))
            print("SNAPSHOT FAILED: " + str(error), file=sys.stderr, flush=True)
    if not requests:
        print("No completed recook is available yet. Native jobs are unchanged.", flush=True)
    return 2 if failures else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        print("SNAPSHOT FAILED: " + str(error), file=sys.stderr)
        raise SystemExit(2)
