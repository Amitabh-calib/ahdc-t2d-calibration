"""Validated, immutable per-run study description for the supported AHDC workflow.

This module is standalone: byte-identical copies are frozen as StudyConfig.py
beside each workflow. Iterations are bounded to 1..100 as an operational guard;
this bound does not imply physics validation or recommended resource use.
"""

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SCHEMA_VERSION = 2
MAX_ITERATIONS = 100
MAX_INT32 = 2**31 - 1
MAX_INT64 = 2**63 - 1
SELECTION_PROFILE = "ahdc-eight-layer-strict-v1"
FIT_PROFILE = "native-three-model-width10-v1"
STUDY_FIELDS = frozenset({
    "schema_version", "study_id", "residual_mode", "run", "source_records",
    "input_filename", "input_bytes", "input_sha256", "iterations_per_branch",
    "selection_profile", "fit_profile", "ccdb_variation",
    "production_time_literal", "calibration_timezone",
})


class StudyError(ValueError):
    """The requested study is incomplete, unsupported or internally ambiguous."""


def _integer(value, name, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise StudyError(name + " must be an integer from 1 through " + str(maximum))


def validate_study(raw):
    """Return a normalized copy, accepting exactly the declared schema fields."""
    if not isinstance(raw, dict) or set(raw) != STUDY_FIELDS:
        actual = set(raw) if isinstance(raw, dict) else set()
        missing = ", ".join(sorted(STUDY_FIELDS - actual)) or "none"
        extra = ", ".join(sorted(actual - STUDY_FIELDS)) or "none"
        raise StudyError("Study fields differ; missing: " + missing + "; unsupported: " + extra)
    study = dict(raw)
    if type(study["schema_version"]) is not int or study["schema_version"] != SCHEMA_VERSION:
        raise StudyError("Study schema_version must be 2")
    for name in ("study_id", "residual_mode", "input_filename", "input_sha256",
                 "selection_profile", "fit_profile", "ccdb_variation",
                 "production_time_literal", "calibration_timezone"):
        if not isinstance(study[name], str) or not study[name]:
            raise StudyError(name + " must be a nonempty string")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", study["study_id"]):
        raise StudyError("study_id must be a simple safe token of at most 96 characters")
    if study["residual_mode"] != "ordinary":
        raise StudyError("residual_mode must be ordinary")
    _integer(study["run"], "run", MAX_INT32)
    _integer(study["source_records"], "source_records", MAX_INT32)
    _integer(study["input_bytes"], "input_bytes", MAX_INT64)
    _integer(study["iterations_per_branch"], "iterations_per_branch", MAX_ITERATIONS)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,248}\.hipo", study["input_filename"]):
        raise StudyError("input_filename must be a safe .hipo basename, without directories")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", study["input_sha256"]):
        raise StudyError("input_sha256 must contain exactly 64 hexadecimal characters")
    study["input_sha256"] = study["input_sha256"].lower()
    if study["selection_profile"] != SELECTION_PROFILE:
        raise StudyError("Unsupported selection_profile; scientific cuts are fixed in this version")
    if study["fit_profile"] != FIT_PROFILE:
        raise StudyError("Unsupported fit_profile; native fit policy is fixed in this version")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}", study["ccdb_variation"]):
        raise StudyError("ccdb_variation must be a simple safe token")
    literal = study["production_time_literal"]
    if not re.fullmatch(r"\d{2}/\d{2}/\d{4}-\d{2}:\d{2}:\d{2}", literal):
        raise StudyError("production_time_literal must use MM/dd/yyyy-HH:mm:ss")
    try:
        wall_time = datetime.strptime(literal, "%m/%d/%Y-%H:%M:%S")
    except ValueError as error:
        raise StudyError("production_time_literal is not a valid calendar time") from error
    try:
        zone = ZoneInfo(study["calibration_timezone"])
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise StudyError("calibration_timezone must identify an installed IANA timezone") from error
    # A wall-clock time alone cannot identify an assignment during a repeated
    # DST hour. Reject gaps/ambiguities rather than silently choosing an offset.
    instants = set()
    for fold in (0, 1):
        candidate = wall_time.replace(tzinfo=zone, fold=fold)
        utc = candidate.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == wall_time:
            instants.add(utc)
    if len(instants) != 1:
        raise StudyError("production_time_literal is nonexistent or ambiguous in calibration_timezone")
    return study


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise StudyError("Duplicate study field: " + key)
        result[key] = value
    return result


def load_study(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    except (OSError, ValueError) as error:
        raise StudyError("Cannot load study: " + str(error)) from error
    return validate_study(raw)


def study_digest(study):
    normalized = validate_study(study)
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
