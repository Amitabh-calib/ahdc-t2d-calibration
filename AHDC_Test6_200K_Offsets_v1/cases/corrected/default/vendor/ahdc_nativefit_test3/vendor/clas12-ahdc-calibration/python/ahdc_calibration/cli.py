"""Install and control a frozen native workflow in an isolated run workspace.

Preparation freezes a validated study and changes reviewed runtime locations.
Selection, histogramming and native fit functions remain in the backend files.
"""

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .config import (
    ConfigurationError, MODE_INFO,
    canonical_digest, config_from_dict, file_sha256, load_config,
    verify_execution_runtime, verify_runtime, work_root,
)
from .study import load_study, study_digest, validate_study


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_ROOT = REPOSITORY_ROOT / "suites/alert/ahdc/src/main/resources/workflows"
STUDY_MODULE = Path(__file__).with_name("study.py")
INSTALL_NAME = "ahdc_three_branches_ordinary"
RUN_ROOT_NAME = "NativeFit_Test6_200K_Corrected_T0_Default"
RECEIPT_NAME = "PreparedInstallation.json"
MODELS = ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT", "CAUCHY")
OLD_JAVA = "/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/almalinux9-gcc11/jdk/21.0.2/bin/java"
OLD_GROOVY = "/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/noarch/groovy/4.0.20/lib"
OLD_RUNTIME = "/scigroup/cvmfs/hallb/clas12/sw/noarch/clara/5.0.2_14.2.0/plugins/clas12"
OLD_EXPORTER = "/group/clas12/packages/local/bin/clas12-ccdb-mysql2sqlite.py"
OLD_CCDB = "/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/almalinux9-gcc11/local/ccdb/1.99.7/bin/ccdb"
OLD_CCDB_SHA = "321bbd29fe15e4cdf8fce097218b5be923309b5231bde76c8414a53649393e74"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def locations(work_dir, mode):
    base = work_root(str(work_dir))
    mode_root = base / MODE_INFO[mode]["directory"]
    run_root = mode_root / RUN_ROOT_NAME
    if mode_root.is_symlink() or run_root.is_symlink():
        raise ConfigurationError("A prepared mode/run directory must not be a symbolic link")
    return mode_root, run_root, run_root / INSTALL_NAME


def verify_manifest(directory):
    directory = Path(directory).resolve()
    manifest = read_json(directory / "SHA256.json")
    if not isinstance(manifest, dict) or not manifest:
        raise ConfigurationError("Empty or invalid workflow manifest")
    required = {"controller.py", "Count.groovy", "FitStage.groovy", "counts.py",
                "DistanceAudit.py", "VerifyUnchangedCuts.py", "Reconstruct.groovy",
                "CalibrationCCDB.py", "Clone_Fresh_CCDB.py", "run.sh", "Study.json", "StudyConfig.py"}
    if not required.issubset(manifest):
        raise ConfigurationError("Workflow manifest is missing required source files")
    for name, digest in manifest.items():
        relative = Path(name)
        target = directory / relative
        if (relative.is_absolute() or ".." in relative.parts or target.is_symlink()
                or directory not in target.resolve().parents):
            raise ConfigurationError("Unsafe workflow manifest path: " + name)
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ConfigurationError("Invalid workflow checksum: " + name)
        if not target.is_file() or file_sha256(target) != digest:
            raise ConfigurationError("Workflow file is missing or changed: " + name)
    return manifest


def engine_identity(directory, mode):
    """Validate the frozen study and AST bindings without executing a controller."""
    directory = Path(directory)
    study = selected_study(load_study(directory / "Study.json"), mode)
    if file_sha256(directory / "StudyConfig.py") != file_sha256(STUDY_MODULE):
        raise ConfigurationError("Workflow StudyConfig.py differs from the canonical study validator")
    tree = ast.parse((directory / "controller.py").read_text(encoding="utf-8"))
    literals = {"VERSION", "MODE", "INSTALL_NAME", "ROOT_NAME", "MODELS",
                "FIT_DISTANCE", "SELECTION_DISTANCE", "RESIDUAL_FIELD"}
    bindings = {"ITERATIONS": "iterations_per_branch", "RUN": "run", "SOURCE_RECORDS": "source_records",
                "WIRE_SKIM": "input_filename", "WIRE_SKIM_BYTES": "input_bytes", "WIRE_SKIM_SHA256": "input_sha256",
                "CCDB_VARIATION": "ccdb_variation", "PRODUCTION_TIME_LITERAL": "production_time_literal",
                "CALIBRATION_TIMEZONE": "calibration_timezone"}
    wanted = literals | set(bindings) | {"STUDY"}
    nodes = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in wanted:
                if target.id in nodes:
                    raise ConfigurationError("Repeated workflow policy constant: " + target.id)
                nodes[target.id] = node.value
    if set(nodes) != wanted:
        raise ConfigurationError("Workflow is missing required study policy bindings")
    values = {name: ast.literal_eval(nodes[name]) for name in literals}
    expected = {
        "INSTALL_NAME": INSTALL_NAME, "ROOT_NAME": RUN_ROOT_NAME, "MODELS": MODELS, "MODE": mode,
        "FIT_DISTANCE": MODE_INFO[mode]["distance"],
        "SELECTION_DISTANCE": MODE_INFO[mode]["distance"],
        "RESIDUAL_FIELD": MODE_INFO[mode]["field"],
    }
    if any(values.get(key) != value for key, value in expected.items()):
        raise ConfigurationError("Workflow policy differs from the selected residual mode")
    expected_loader = ast.parse("load_study(HERE / 'Study.json')", mode="eval").body
    if ast.dump(nodes["STUDY"]) != ast.dump(expected_loader):
        raise ConfigurationError("Workflow must load its adjacent validated Study.json")
    for name, key in bindings.items():
        expected_node = ast.parse("STUDY[" + repr(key) + "]", mode="eval").body
        if ast.dump(nodes[name]) != ast.dump(expected_node):
            raise ConfigurationError("Workflow setting must derive from its study: " + name)
        values[name] = study[key]
    values["STUDY"] = study
    values["STUDY_SHA256"] = study_digest(study)
    version = values.get("VERSION")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9_]+", version):
        raise ConfigurationError("Invalid workflow version")
    return values


def selected_study(study, mode):
    study = validate_study(study)
    if study["residual_mode"] != mode:
        raise ConfigurationError("Study residual_mode differs from --mode")
    return study


def replace_once(text, old, new, label):
    if text.count(old) != 1:
        raise ConfigurationError("Expected exactly one reviewed runtime setting: " + label)
    return text.replace(old, new, 1)


def configure_copy(directory, config):
    controller_path = directory / "controller.py"
    text = controller_path.read_text(encoding="utf-8")
    for name, old, new in (
        ("JAVA", OLD_JAVA, config.java), ("GROOVY_LIB", OLD_GROOVY, config.groovy_lib),
        ("RUNTIME", OLD_RUNTIME, config.coatjava),
    ):
        text = replace_once(text, name + "=Path(" + repr(old) + ")",
                            name + "=Path(" + repr(str(new)) + ")", name)
    text = replace_once(text, "EXPORTER=" + repr(OLD_EXPORTER),
                        "EXPORTER=" + repr(str(config.exporter)), "EXPORTER")
    ast.parse(text)
    controller_path.write_text(text, encoding="utf-8")
    ccdb_path = directory / "CalibrationCCDB.py"
    text = ccdb_path.read_text(encoding="utf-8")
    text = replace_once(text, "CCDB = Path(" + repr(OLD_CCDB) + ")",
                        "CCDB = Path(" + repr(str(config.ccdb)) + ")", "CCDB")
    text = replace_once(text, "CLI_HASH = " + repr(OLD_CCDB_SHA),
                        "CLI_HASH = " + repr(config.ccdb_sha256), "CLI_HASH")
    text = replace_once(text, "CCDB_USER='amitabh'", "CCDB_USER=" + repr(config.ccdb_user), "CCDB_USER")
    text = replace_once(text, "['user','--create','amitabh']",
                        "['user','--create'," + repr(config.ccdb_user) + "]", "local CCDB user creation")
    text = replace_once(text, "'amitabh was created.' in message",
                        repr(config.ccdb_user + " was created.") + " in message", "local CCDB author readback")
    ast.parse(text)
    ccdb_path.write_text(text, encoding="utf-8")
    import importlib.util
    spec = importlib.util.spec_from_file_location("test6_bind_execution_policy", directory / "RuntimePolicy.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    policy.bind_execution_policy(directory)


def installed_identity(run_root, mode):
    install = run_root / INSTALL_NAME
    if install.is_symlink() or not install.is_dir():
        raise ConfigurationError("No prepared installation; run prepare for this mode first")
    receipt = read_json(run_root / RECEIPT_NAME)
    if receipt.get("schema_version") != 2 or receipt.get("mode") != mode:
        raise ConfigurationError("Prepared installation mode/version differs")
    if Path(receipt.get("run_root", "")).resolve() != run_root.resolve():
        raise ConfigurationError("Prepared installation was moved; prepare a separate workspace")
    if file_sha256(install / "SHA256.json") != receipt.get("installed_manifest_sha256"):
        raise ConfigurationError("Prepared installation manifest changed")
    verify_manifest(install)
    identity = engine_identity(install, mode)
    if identity["VERSION"] != receipt.get("engine_version"):
        raise ConfigurationError("Prepared engine version changed")
    if (identity["STUDY_SHA256"] != receipt.get("study_sha256")
            or selected_study(receipt.get("study"), mode) != identity["STUDY"]):
        raise ConfigurationError("Prepared study identity changed")
    return receipt, identity


def plan(config, work_dir, mode, study):
    study = selected_study(study, mode)
    _, run_root, install = locations(work_dir, mode)
    return {
        "mode": mode, "native_residual_field": MODE_INFO[mode]["field"],
        "distance": MODE_INFO[mode]["native_distance"], "iterations_per_branch": study["iterations_per_branch"],
        "study_id": study["study_id"], "study_sha256": study_digest(study),
        "models": list(MODELS), "run": study["run"], "source_records": study["source_records"],
        "input_scope": "the entire declared input file, exactly source_records records",
        "input_hipo": str(config.input_hipo), "required_input_bytes": study["input_bytes"],
        "required_input_sha256": study["input_sha256"], "run_root": str(run_root),
        "installation": str(install),
        "steps": ["fresh private CCDB clone", "common 10 ns baseline",
                  str(study["iterations_per_branch"]) + " fit/calibration/recook cycles in each of three branches"],
        "native_work_started": False,
    }


def doctor(config, work_dir, mode, study):
    study = selected_study(study, mode)
    template = WORKFLOW_ROOT / MODE_INFO[mode]["directory"]
    verify_manifest(template)
    identity = engine_identity(template, mode)
    runtime_identity = verify_runtime(config, study)
    result = plan(config, work_dir, mode, study)
    result.update(status="CONFIGURATION_AND_SOURCE_CHECK_PASS", engine_version=identity["VERSION"],
                  runtime_identity=runtime_identity,
                  scope="Source/input byte/hash identity, pinned JARs, Java 21 and validated study; check adds native synthetic tests, while actual input record count and run are verified during reconstruction")
    return result


def prepare(config, work_dir, mode, study):
    study = selected_study(study, mode)
    result = doctor(config, work_dir, mode, study)
    mode_root, run_root, install = locations(work_dir, mode)
    template = WORKFLOW_ROOT / MODE_INFO[mode]["directory"]
    source_manifest = verify_manifest(template)
    source_digest = file_sha256(template / "SHA256.json")
    config_digest = canonical_digest(config.as_dict())
    if run_root.exists():
        receipt, _ = installed_identity(run_root, mode)
        if (receipt.get("source_manifest_sha256") != source_digest
                or receipt.get("runtime_configuration_sha256") != config_digest
                or receipt.get("runtime_identity_sha256") != canonical_digest(result["runtime_identity"])
                or receipt.get("study_sha256") != study_digest(study)):
            raise ConfigurationError("Existing installation uses different code/configuration/runtime/study; choose another --work-dir")
        link = run_root / study["input_filename"]
        if not link.is_symlink() or link.resolve() != config.input_hipo:
            raise ConfigurationError("Prepared input link differs from its verified source")
        result.update(status="ALREADY_PREPARED", installed_manifest_sha256=receipt["installed_manifest_sha256"])
        return result
    mode_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".prepare-", dir=str(mode_root)))
    try:
        staged_install = staging / INSTALL_NAME
        staged_install.mkdir()
        for relative in source_manifest:
            destination = staged_install / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(template / relative, destination)
        configure_copy(staged_install, config)
        write_json(staged_install / "Study.json", study)
        # Scientific sources are unchanged. Study.json carries only the validated
        # per-run settings; selection and fit-profile choices remain fixed.
        new_manifest = {name: file_sha256(staged_install / name) for name in sorted(source_manifest)}
        changed = {name for name in source_manifest if source_manifest[name] != new_manifest[name]}
        if not changed.issubset({"controller.py", "CalibrationCCDB.py", "Study.json", "Execution_Policy.json", "Bound_Setup.json"}):
            raise ConfigurationError("Preparation altered an unapproved workflow file")
        write_json(staged_install / "SHA256.json", new_manifest)
        verify_manifest(staged_install)
        installed = engine_identity(staged_install, mode)
        if installed["STUDY_SHA256"] != study_digest(study):
            raise ConfigurationError("Prepared backend study differs from the requested study")
        (staging / study["input_filename"]).symlink_to(config.input_hipo)
        receipt = {
            "schema_version": 2, "mode": mode, "run_root": str(run_root),
            "engine_version": result["engine_version"],
            "source_manifest_sha256": source_digest,
            "runtime_configuration_sha256": config_digest,
            "runtime_configuration": config.as_dict(),
            "runtime_identity": result["runtime_identity"],
            "runtime_identity_sha256": canonical_digest(result["runtime_identity"]),
            "installed_manifest_sha256": file_sha256(staged_install / "SHA256.json"),
            "changed_runtime_files": sorted(changed - {"Study.json"}),
            "changed_files": sorted(changed), "study": study, "study_sha256": study_digest(study),
            "input_sha256": study["input_sha256"], "input_bytes": study["input_bytes"],
            "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        write_json(staging / RECEIPT_NAME, receipt)
        # A concurrent prepare cannot replace an existing nonempty run directory.
        os.rename(staging, run_root)
        result.update(status="PREPARED", installed_manifest_sha256=receipt["installed_manifest_sha256"])
        return result
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def selected_suite(run_root, identity, argument=None):
    if argument:
        suite = Path(argument).expanduser().resolve()
    else:
        last_path = run_root / (identity["VERSION"] + "_Last.json")
        if not last_path.is_file():
            raise ConfigurationError("No suite has been started in this prepared mode/workspace")
        last = read_json(last_path)
        if last.get("version") != identity["VERSION"]:
            raise ConfigurationError("Last-suite record belongs to a different backend version")
        suite = Path(last["suite"]).resolve()
    if (suite.parent != run_root.resolve() or not suite.is_dir()
            or not suite.name.startswith(identity["VERSION"] + "_")):
        raise ConfigurationError("Suite must belong to this prepared mode/workspace")
    return suite


def delegate(action, work_dir, mode, suite_argument=None, branch=None):
    _, run_root, install = locations(work_dir, mode)
    receipt, identity = installed_identity(run_root, mode)
    suite = selected_suite(run_root, identity, suite_argument) if action in ("status", "resume", "package") else None
    if action in ("run", "check", "resume"):
        configuration = receipt.get("runtime_configuration")
        if canonical_digest(configuration) != receipt.get("runtime_configuration_sha256"):
            raise ConfigurationError("Prepared runtime configuration changed")
        previous = receipt.get("runtime_identity")
        if not isinstance(previous, dict) or canonical_digest(previous) != receipt.get("runtime_identity_sha256"):
            raise ConfigurationError("Prepared runtime identity receipt changed or is missing")
        actual = verify_execution_runtime(config_from_dict(configuration))
        expected = {key: value for key, value in previous.items() if key != "input"}
        if actual != expected:
            raise ConfigurationError("Prepared native runtime identity differs; choose another --work-dir")
    command = [sys.executable, "-u", str(install / "controller.py"), "--" + action]
    if suite is not None:
        command.extend(["--suite", str(suite)])
    if branch:
        command.extend(["--branch", branch])
    return subprocess.run(command, cwd=str(run_root), check=False).returncode


def parser():
    result = argparse.ArgumentParser(description="AHDC ordinary D native calibration with a frozen per-run study")
    sub = result.add_subparsers(dest="action", required=True)
    for name in ("plan", "doctor", "prepare", "run", "check", "status", "resume", "package"):
        command = sub.add_parser(name)
        command.add_argument("--mode", required=True, choices=tuple(MODE_INFO))
        command.add_argument("--work-dir", required=True, help="Absolute parent of isolated mode workspaces")
        if name in ("plan", "doctor", "prepare"):
            command.add_argument("--config", required=True, type=Path)
            command.add_argument("--study", required=True, type=Path)
        if name in ("status", "resume", "package"):
            command.add_argument("--suite", help="A suite inside this prepared mode workspace")
        if name == "resume":
            command.add_argument("--branch", choices=MODELS)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.action in ("plan", "doctor", "prepare"):
            config = load_config(args.config)
            operation = {"plan": plan, "doctor": doctor, "prepare": prepare}[args.action]
            result = operation(config, args.work_dir, args.mode, load_study(args.study))
            print(json.dumps(result, indent=2, allow_nan=False))
            return 0
        return delegate(args.action, args.work_dir, args.mode,
                        getattr(args, "suite", None), getattr(args, "branch", None))
    except (ConfigurationError, OSError, ValueError, KeyError) as error:
        print("ERROR: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
