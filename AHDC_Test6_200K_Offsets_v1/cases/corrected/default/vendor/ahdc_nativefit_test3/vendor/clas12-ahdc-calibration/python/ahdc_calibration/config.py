"""Machine configuration, kept separate from the fixed scientific profile."""

import hashlib
import json
import os
import re
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

from .dependencies import (
    COATJAVA_JAR_NAME, COATJAVA_JAR_SHA256, COATJAVA_FARM_JAR_SHA256, COATJAVA_VERSION,
    GROOVY_JARS, GROOVY_VERSION, JAVA_MAJOR,
)
from .study import validate_study


MODE_INFO = {
    "ordinary": {
        "directory": "ordinary",
        "field": "AHDC::hits.residual",
        "distance": "doca - residual",
        "native_distance": "doca - residual",
    },
}
PATH_FIELDS = ("java", "groovy_lib", "coatjava", "ccdb", "exporter", "input_hipo")
CONFIG_FIELDS = frozenset(PATH_FIELDS + ("ccdb_sha256", "ccdb_user"))


class ConfigurationError(ValueError):
    """A configuration or prepared workspace does not match its contract."""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_digest(value) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RuntimeConfig:
    java: Path
    groovy_lib: Path
    coatjava: Path
    ccdb: Path
    ccdb_sha256: str
    ccdb_user: str
    exporter: Path
    input_hipo: Path

    def as_dict(self) -> Dict[str, str]:
        return {name: str(getattr(self, name)) for name in sorted(CONFIG_FIELDS)}


def load_config(path: Path) -> RuntimeConfig:
    """Read exactly the supported machine fields; never accept physics overrides."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigurationError("Cannot read runtime configuration: " + str(error)) from error
    return config_from_dict(raw)


def config_from_dict(raw) -> RuntimeConfig:
    """Validate the same machine fields from a file or preparation receipt."""
    if not isinstance(raw, dict) or set(raw) != CONFIG_FIELDS:
        actual = set(raw) if isinstance(raw, dict) else set()
        missing = ", ".join(sorted(CONFIG_FIELDS - actual)) or "none"
        extra = ", ".join(sorted(actual - CONFIG_FIELDS)) or "none"
        raise ConfigurationError("Runtime fields differ; missing: " + missing + "; unsupported: " + extra)
    if any(not isinstance(value, str) or not value.strip() for value in raw.values()):
        raise ConfigurationError("Every runtime setting must be a nonempty string")
    values = dict(raw)
    for name in PATH_FIELDS:
        candidate = Path(raw[name]).expanduser()
        if not candidate.is_absolute():
            raise ConfigurationError(name + " must be an absolute path")
        values[name] = candidate.resolve()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", raw["ccdb_sha256"]):
        raise ConfigurationError("ccdb_sha256 must contain exactly 64 hexadecimal characters")
    values["ccdb_sha256"] = raw["ccdb_sha256"].lower()
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", raw["ccdb_user"]):
        raise ConfigurationError("ccdb_user must be a simple local CCDB author name")
    return RuntimeConfig(**values)


def verify_file_identity(path: Path, expected_size: int, expected_sha: str, label: str) -> str:
    path = Path(path)
    if not path.is_file() or path.stat().st_size != expected_size:
        raise ConfigurationError(label + " is missing or its byte count differs")
    actual = file_sha256(path)
    if actual != expected_sha:
        raise ConfigurationError(label + " SHA256 differs")
    return actual


def verify_study_input(path: Path, study: dict) -> str:
    study = validate_study(study)
    return verify_file_identity(path, study["input_bytes"], study["input_sha256"], "Declared complete study input")


def manifest_attributes(raw: bytes) -> Dict[str, str]:
    """Read the main JAR manifest section, including folded header lines."""
    unfolded = []
    for line in raw.decode("utf-8").splitlines():
        if not line:
            break
        if line.startswith(" "):
            if not unfolded:
                raise ConfigurationError("Invalid folded JAR manifest")
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    attributes = {}
    for line in unfolded:
        if ": " not in line:
            raise ConfigurationError("Invalid JAR manifest header")
        key, value = line.split(": ", 1)
        if key in attributes:
            raise ConfigurationError("Repeated JAR manifest header: " + key)
        attributes[key] = value
    return attributes


def verify_pinned_jar(path: Path, expected_sha: str, expected_manifest: Dict[str, str],
                      required_class: str, label: str) -> dict:
    path = Path(path)
    if not path.is_file():
        raise ConfigurationError(label + " JAR is missing: " + str(path))
    actual_sha = file_sha256(path)
    if actual_sha != expected_sha:
        raise ConfigurationError(label + " JAR SHA256 differs from the pinned dependency")
    try:
        with zipfile.ZipFile(path) as archive:
            attributes = manifest_attributes(archive.read("META-INF/MANIFEST.MF"))
            if required_class not in archive.namelist():
                raise ConfigurationError(label + " JAR is missing its required native class")
    except (OSError, KeyError, UnicodeError, zipfile.BadZipFile) as error:
        raise ConfigurationError(label + " JAR metadata is unreadable") from error
    if any(attributes.get(key) != value for key, value in expected_manifest.items()):
        raise ConfigurationError(label + " JAR manifest identity differs from the supported version")
    return {"path": str(path.resolve()), "sha256": actual_sha,
            "bytes": path.stat().st_size, "manifest": expected_manifest}


def verify_coatjava_jar(path: Path) -> dict:
    """Admit only the two fully compared archives, retaining the actual hash.

    This is an exact-file allowlist, not a version-only or arbitrary content
    equivalence fallback. Preparation freezes whichever actual archive was
    selected, so changing between the two after preparation still fails.
    """
    path = Path(path)
    label = "COATJAVA " + COATJAVA_VERSION
    if not path.is_file():
        raise ConfigurationError(label + " JAR is missing: " + str(path))
    actual_sha = file_sha256(path)
    if actual_sha not in {COATJAVA_JAR_SHA256, COATJAVA_FARM_JAR_SHA256}:
        raise ConfigurationError(label + " JAR SHA256 differs from the verified archive pins")
    return verify_pinned_jar(
        path, actual_sha,
        {"Implementation-Version": COATJAVA_VERSION, "Implementation-Title": "coat-libs"},
        "org/jlab/groot/fitter/ParallelSliceFitter.class", label)


def verify_java(java: Path) -> dict:
    """Probe the configured Java executable without starting a native stage."""
    environment = os.environ.copy()
    for name in ("CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"):
        environment.pop(name, None)
    try:
        result = subprocess.run([str(java), "-version"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, check=False, timeout=15, env=environment,
                                pass_fds=tuple(sorted({int(token) for key in
                                    ("T2D_DIAGNOSTIC_BASELINE_LOCK_FD", "T2D_DIAGNOSTIC_RESOURCE_FDS")
                                    for token in os.environ.get(key, "").split(",") if token})))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConfigurationError("The configured Java -version probe failed") from error
    if result.returncode != 0:
        raise ConfigurationError("The configured Java -version probe returned a nonzero status")
    match = re.search(r'^\s*(?:openjdk|java) version "([^"]+)"', result.stdout, re.MULTILINE)
    if not match or not re.match(r"^\d+(?:\.|-|\+|$)", match.group(1)):
        raise ConfigurationError("Cannot determine the configured Java major version")
    version = match.group(1)
    parts = version.split(".")
    major = int(parts[1]) if version.startswith("1.") and len(parts) > 1 else int(re.match(r"\d+", version).group())
    if major != JAVA_MAJOR:
        raise ConfigurationError("Java major version must be " + str(JAVA_MAJOR) + "; found " + str(major))
    return {"executable": str(Path(java).resolve()), "major": major, "version": version,
            "executable_sha256": file_sha256(java)}


def verify_native_dependencies(config: RuntimeConfig) -> dict:
    """Check actual COATJAVA/Groovy bytes and the configured Java major version."""
    coatjava = verify_coatjava_jar(config.coatjava / "lib/clas" / COATJAVA_JAR_NAME)
    groovy = {}
    for name, identity in GROOVY_JARS.items():
        groovy[name] = verify_pinned_jar(
            config.groovy_lib / name, identity["sha256"],
            {"Implementation-Version": GROOVY_VERSION, "Bundle-SymbolicName": identity["symbolic_name"]},
            identity["required_class"], identity["symbolic_name"] + " " + GROOVY_VERSION)
    # Other Groovy modules and supporting libraries are legitimate. Reject an
    # additional provider of these core classes because wildcard classpaths
    # otherwise make the loaded core/json version depend on JAR ordering.
    protected_classes = {identity["required_class"] for identity in GROOVY_JARS.values()}
    extra_count = 0
    for candidate in sorted(config.groovy_lib.glob("*.jar")):
        if candidate.name in GROOVY_JARS:
            continue
        extra_count += 1
        try:
            with zipfile.ZipFile(candidate) as archive:
                if protected_classes.intersection(archive.namelist()):
                    raise ConfigurationError("Additional Groovy core/json class provider: " + candidate.name)
        except (OSError, zipfile.BadZipFile) as error:
            raise ConfigurationError("Unreadable extra Groovy runtime JAR: " + candidate.name) from error
    return {"java": verify_java(config.java), "coatjava": coatjava,
            "groovy_version": GROOVY_VERSION, "groovy_jars": groovy,
            "additional_groovy_directory_jars_checked": extra_count}


def verify_execution_runtime(config: RuntimeConfig) -> dict:
    """Verify native dependencies and CCDB without reading detector input."""
    for name in ("java", "ccdb"):
        path = getattr(config, name)
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ConfigurationError(name + " is not an executable file: " + str(path))
    for name in ("groovy_lib", "coatjava"):
        if not getattr(config, name).is_dir():
            raise ConfigurationError(name + " directory is missing: " + str(getattr(config, name)))
    if not config.exporter.is_file():
        raise ConfigurationError("The installed CCDB exporter file is missing")
    if file_sha256(config.ccdb) != config.ccdb_sha256:
        raise ConfigurationError("The configured CCDB executable does not match ccdb_sha256")
    identity = verify_native_dependencies(config)
    identity.update(ccdb={"path": str(config.ccdb), "sha256": config.ccdb_sha256})
    return identity


def verify_runtime(config: RuntimeConfig, study: dict) -> dict:
    study = validate_study(study)
    identity = verify_execution_runtime(config)
    verify_study_input(config.input_hipo, study)
    identity.update(input={"path": str(config.input_hipo), "sha256": study["input_sha256"], "bytes": study["input_bytes"]})
    return identity


def work_root(value: str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        raise ConfigurationError("--work-dir must be an absolute path")
    return candidate.resolve()
