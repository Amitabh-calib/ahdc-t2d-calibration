#!/usr/bin/env python3
"""Render completed Test 6 D stages for the first 200K events in the selected input.

Only COMPLETE-selected attempts are read. All statistics use the existing
selected-hit population. Nonfinite plotting values are accounted for, not
replaced. The actual HIPO and database files are not reread by this report.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import sys
from pathlib import Path

import numpy as np

GROUPS = ("SL1_L1", "SL2_L1", "SL2_L2", "SL3_L1", "SL3_L2", "SL4_L1", "SL4_L2", "SL5_L1")
PACKED = dict(zip(GROUPS, (11, 21, 22, 31, 32, 41, 42, 51)))
MODELS = ("GAUSSIAN_PSF", "GAUSSIAN_DIRECT", "CAUCHY")
MAX_CYCLES = 5
LABELS = {"GAUSSIAN_PSF": "PSF Gaussian", "GAUSSIAN_DIRECT": "Direct Gaussian", "CAUCHY": "Direct Cauchy"}
PARS = ("p1_int", "p1_slope", "p2_int", "p2_slope", "p3_int", "p3_slope", "t1_x0", "t1_width", "t2_x0", "t2_width")
COLORS = ("#555F70", "#007F9E", "#D56D18")
TIME_EDGES = np.arange(0.0, 350.0, 10.0)
VERSION = "AHDC_Test6_200K_Corrected_T0_Default_v1"
STUDY_ID = "run022522-test6-200k-v1-corrected-ordinary-t0-default-5cycles"
SOURCE_RECORDS = 200_000
SKIM_NAME = "Run022522_Test6_200K_Offsets_v1_Wires_ADCgt500.hipo"
PDF_NAME = VERSION + "_Results.pdf"
T0_FILE = 'T0_Default_Reference.tsv'
T0_SHA256 = '2985862f81008840c07af91db8896619ece5ce51195b1ddd187a3bde5d740973'


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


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


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def read_rows(path, delimiter=","):
    with Path(path).open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream, delimiter=delimiter))


def write_rows(path, rows, fields):
    with Path(path).open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def finite_or_none(value):
    value = number(value)
    return value if math.isfinite(value) else None


def yes(value):
    return value is True or (isinstance(value, str) and value.lower() == "true")


def summary_stats(values):
    """Population summaries; scale first to avoid avoidable square overflow."""
    values = np.asarray(values, dtype=float)
    finite = values[np.isfinite(values)]
    result = {"n_rows": int(values.size), "n_finite": int(finite.size),
              "n_nonfinite": int(values.size - finite.size), "mean_mm": None, "sd_mm": None, "rms_mm": None,
              "min_mm": None, "max_mm": None}
    if not finite.size:
        return result
    scale = float(np.max(np.abs(finite)))
    normalized = finite / scale if scale else finite
    result.update(mean_mm=float(np.mean(normalized)) * scale,
                  sd_mm=float(np.std(normalized, ddof=0)) * scale,
                  rms_mm=float(np.sqrt(np.mean(normalized * normalized))) * scale,
                  min_mm=float(np.min(finite)), max_mm=float(np.max(finite)))
    return result


def percentage(current, baseline):
    """Signed relative change with the literal baseline as denominator."""
    if current is None or baseline is None or baseline == 0:
        return None
    value = 100.0 * ((current / baseline) - 1.0)
    return value if math.isfinite(value) else None


def t2d_curve(row, x, prefix=""):
    """Display evaluation of the recorded native expression; no new fit."""
    values = {name: number(row.get(prefix + name)) for name in PARS}
    if not all(math.isfinite(v) for v in values.values()) or values["t1_width"] == 0 or values["t2_width"] == 0:
        return None
    x = np.asarray(x, dtype=float)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        # This is the unchanged native expression, including S2*P3.
        s1 = 1.0 / (1.0 + np.exp(-(x - values["t1_x0"]) / values["t1_width"]))
        s2 = 1.0 / (1.0 + np.exp(-(x - values["t2_x0"]) / values["t2_width"]))
        p1 = values["p1_int"] + values["p1_slope"] * x
        p2 = values["p2_int"] + values["p2_slope"] * x
        p3 = values["p3_int"] + values["p3_slope"] * x
        y = p1 * (1.0 - s1) + s1 * p2 * (1.0 - s2) + s2 * p3
    return y


def check_slice_width(point):
    """Require the native slice width used as the vertical T2D error. Never substitute a centroid error."""
    width = abs(number(point.get("width_signed_mm")))
    need(math.isfinite(width) and width > 0 and
         width == number(point.get("width_abs_mm")) == number(point.get("t2d_error_mm")),
         "T2D vertical error differs from fitted |sigma| or |gamma|")


class Study:
    def __init__(self, suite, selections=None):
        self.suite = Path(suite).resolve()
        self.evidence = {}
        self.selected_stage_directories = []
        self.warnings = []
        self.export_origin = None
        self.export_context = None
        need((self.suite / "Suite.json").resolve().is_relative_to(self.suite),
             "Suite.json resolves outside the selected suite")
        manifest_path = self.suite.parent / "EXPORT_MANIFEST.json"
        if manifest_path.is_file():
            need(not manifest_path.is_symlink(), "Export manifest must not be a symbolic link")
            manifest = read_json(manifest_path)
            origin = manifest.get("original_suite")
            need(isinstance(origin, str) and Path(origin).is_absolute() and ".." not in Path(origin).parts,
                 "Portable report requires original_suite in EXPORT_MANIFEST.json; older exports without this origin are unsupported")
            entry = manifest.get("files", {}).get("Native_Suite/Suite.json", {})
            need(isinstance(entry, dict) and entry.get("sha256") == sha256(self.suite / "Suite.json"),
                 "Export manifest does not verify the supplied Native_Suite/Suite.json")
            self.export_origin = Path(origin)
            self.export_context = {"original_suite": origin, "manifest_sha256": sha256(manifest_path),
                                   "suite_json_sha256": entry["sha256"], "path_remapping_only": True}
            source_key = "Evidence/Source_Identity.json"
            source_entry = manifest.get("files", {}).get(source_key)
            source_path = self.suite.parent / source_key
            need(isinstance(source_entry, dict) and source_path.is_file() and not source_path.is_symlink()
                 and source_path.resolve().is_relative_to(self.suite.parent)
                 and sha256(source_path) == source_entry.get("sha256"),
                 "Exported source identity is missing or changed")
        else:
            work = next((p for p in self.suite.parents if p.name == VERSION + "_work"), self.suite.parent)
            source_path = work / "Source_Identity.json"
            need(source_path.is_file() and not source_path.is_symlink(), "Missing Test 6 source identity")
        self.source = source_description(read_json(source_path))
        self.state = self.json(self.suite / "Suite.json")
        self.synthetic = self.state.get("synthetic_only") is True
        self.config = self.state.get("study", {})
        self.records = self.state.get("source_prefix_records", self.config.get("source_records"))
        need(self.records == SOURCE_RECORDS and self.config.get("source_records") == SOURCE_RECORDS,
             "Test 6 D requires the first 200,000 records of the selected input")
        need(self.config.get("input_filename") == SKIM_NAME, "Test 6 D requires the 200K wire skim")
        need(self.state.get("fit_distance") == "doca - residual", "Report accepts only the native D study")
        policy = self.state.get("policy", {})
        need(policy.get("fit_residual_field") == "AHDC::hits.residual" and
             policy.get("fit_distance") == "doca - residual" and
             policy.get("selection_validation_distance") == "doca - residual",
             "Report requires ordinary D for both selection and fitting")
        need(self.state.get("t0_input_sha256") == T0_SHA256, "Suite uses a different t0 reference table")
        need(self.config.get("study_id") == STUDY_ID and self.state.get("run") == 22522 and
             self.state.get("variation") == "rgl_spring2025" and self.state.get("production_time_literal") == "09/11/2026-10:00:00",
             "Expected the Test 6 D T0 default study for run 022522 at the production timestamp")
        need(policy.get("iterations") == MAX_CYCLES and policy.get("models") == list(MODELS),
             "Report requires the configured three-branch, five-cycle study")
        if selections is None:
            selections = {model: list(range(1, MAX_CYCLES + 1)) for model in MODELS}
        need(isinstance(selections, dict) and set(selections).issubset(MODELS), "Unknown report method selection")
        self.selections = {}
        for model in MODELS:
            if model not in selections:
                continue
            iterations = selections[model]
            need(isinstance(iterations, (list, tuple)) and all(type(n) is int and 1 <= n <= MAX_CYCLES for n in iterations),
                 "Selected iterations must be integers from 1 through 5")
            if iterations:
                self.selections[model] = sorted(set(iterations))
        self.models = tuple(self.selections)
        self.full_study = self.selections == {model: list(range(1, MAX_CYCLES + 1)) for model in MODELS}
        self.context = {key: self.state.get(key) for key in ("study_sha256", "run", "variation", "t0_input_sha256", "t0_config_sha256")}
        self.start = self.complete(self.suite / "StartingCalibration")
        need(self.start.get("t0_payload_verified") is True, "Starting calibration did not verify t0")
        provenance_path = self.path(self.start["t0_provenance"])
        self.verify(provenance_path, self.start["t0_provenance_sha256"])
        self.t0 = self.json(provenance_path)
        self.t0_rows = self.t0.get("row_provenance", [])
        need(len(self.t0_rows) == 576, "t0 provenance must identify all 576 wire offsets")
        keys = [(int(r["sector"]), int(r["layer"]), int(r["component"])) for r in self.t0_rows]
        need(len(set(keys)) == 576, "Duplicate t0 provenance key")
        need(self.t0.get("rows") == 576 and all(self.t0.get(k) == 0 for k in
             ("supplied_rows", "missing_rows", "changed_t0_rows_vs_production")),
             "T0 default requires 576 production offsets with zero overrides or missing values")
        need(all(r.get("source") == "production_ccdb" for r in self.t0_rows),
             "Every T0 default wire must come from production CCDB")
        reference = Path(__file__).resolve().parent / "inputs" / T0_FILE
        need(reference.is_file() and sha256(reference) == T0_SHA256, "The T0 default verification reference is missing or changed")
        archived = read_rows(reference, "\t")
        by_wire = {(int(r["sector"]), int(r["layer"]), int(r["component"])): number(r["t0"]) for r in archived}
        need(len(archived) == len(by_wire) == 576 and set(keys) == set(by_wire), "T0 default wire identities differ from the reference")
        for key, row in zip(keys, self.t0_rows):
            value = number(row.get("applied_t0"))
            need(math.isfinite(value) and value == number(row.get("production_t0")) == by_wire[key],
                 "T0 default offset differs from production or the reference for wire " + str(key))
        self.start_table = self.table(self.start, "table", "table_sha256")
        self.data = {"BASELINE": self.load_data(self.suite / "CommonBaseline", "BASELINE", "Baseline")}
        self.fits = {}
        for model in self.models:
            for iteration in self.selections[model]:
                base = self.suite / model / f"Iter{iteration}"
                fit = self.complete(base / "Fit")
                calibration = self.complete(base / "Calibration")
                t2path = self.path(fit["t2d_csv"])
                slicepath = self.path(fit["slices_csv"])
                self.verify(t2path, fit["t2d_sha256"])
                self.verify(slicepath, fit["slices_sha256"])
                t2rows, slices = read_rows(t2path), read_rows(slicepath)
                need(len(t2rows) == 8 and {r["group"] for r in t2rows} == set(GROUPS), "Native T2D result must contain all eight layers")
                need(all(r.get("model") == model for r in t2rows + slices), "Native fit rows belong to a different selected method")
                for point in slices:
                    if yes(point.get("usable_for_t2d")):
                        need(yes(point.get("native_valid")), "Slice without native VALID entered a T2D curve")
                        check_slice_width(point)
                table = self.table(calibration, "table", "table_sha256")
                planpath = self.path(calibration["status_csv"])
                self.record(planpath)
                plans = read_rows(planpath)
                actions = {}
                for group in GROUPS:
                    group_plans = [r for r in plans if r["group"] == group]
                    need(group_plans, "Missing layer action in native calibration plan")
                    group_actions = {r["action"] for r in group_plans}
                    need(len(group_actions) == 1, "Inconsistent layer actions in native calibration plan")
                    actions[group] = group_actions.pop()
                    row = next(r for r in t2rows if r["group"] == group)
                    need(not yes(row.get("usable_for_recook")) or yes(row.get("native_valid")), "Applied curve lacks native VALID")
                    expected = "APPLY_NATIVE_VALID_FINITE" if yes(row["usable_for_recook"]) else "RETAIN_PREVIOUS_CALIBRATION"
                    need(actions[group] == expected, "Calibration action disagrees with recorded native fit usability")
                key = f"{model}:{iteration}"
                self.fits[key] = {"model": model, "iteration": iteration, "t2d": {r["group"]: r for r in t2rows},
                                  "slices": slices, "actions": actions, "table": table, "receipt": fit}
                self.data[key] = self.load_data(base / "Recook", key, f"Recook {iteration}")
        self.layer_rows, self.time_rows, self.count_rows, self.fit_rows = [], [], [], []
        self.make_summaries()
        self.selected_evidence_files = sorted(self.evidence)

    def path(self, value):
        path = Path(value)
        if path.is_absolute():
            if not path.is_relative_to(self.suite) and self.export_origin is not None:
                need(path.is_relative_to(self.export_origin),
                     "Absolute report input is outside the verified original exported suite: " + str(path))
                path = self.suite / path.relative_to(self.export_origin)
        else:
            path = self.suite / path
        path = path.resolve()
        need(path.is_relative_to(self.suite), "Report input is outside the selected suite: " + str(path))
        need(path.is_file() or path.is_dir(), "Missing report input: " + str(path))
        return path

    def record(self, path):
        path = Path(path).resolve()
        need(path.is_relative_to(self.suite), "Report evidence resolves outside the selected suite: " + str(path))
        self.evidence[str(path.relative_to(self.suite))] = {"sha256": sha256(path), "bytes": path.stat().st_size}

    def verify(self, path, expected):
        self.record(path)
        actual = self.evidence[str(Path(path).resolve().relative_to(self.suite))]["sha256"]
        need(actual == expected, "Completed report input changed: " + str(path))

    def json(self, path):
        self.record(path)
        return read_json(path)

    def complete(self, directory):
        path = Path(directory) / "COMPLETE.json"
        need(path.is_file(), "Stage incomplete; report will not read an uncompleted attempt: " + str(directory))
        value = self.json(path)
        need(value.get("status") == "COMPLETE", "Stage is not COMPLETE: " + str(directory))
        for key, expected in self.context.items():
            need(value.get(key) == expected, "Stage context mismatch: " + key + " in " + str(directory))
        seals = value.get("compact_evidence_sha256")
        need(isinstance(seals, dict) and seals, "Completed v2 stage lacks compact evidence seals: " + str(directory))
        need(isinstance(value.get("attempt"), str), "Completed stage does not name its immutable attempt: " + str(directory))
        attempt = self.path(value["attempt"])
        need(attempt.is_dir() and attempt.is_relative_to(Path(directory).resolve()),
             "Completed attempt is outside its selected stage: " + str(directory))
        for name, digest in seals.items():
            member = Path(name)
            need(isinstance(name, str) and not member.is_absolute() and ".." not in member.parts,
                 "Unsafe completed evidence member: " + str(name))
            need(member.suffix.lower() not in (".hipo", ".sqlite", ".sqlite3", ".db", ".jar", ".class"),
                 "Report will not read noncompact reconstruction/database evidence: " + str(name))
            target = (attempt / member).resolve()
            need(target.is_relative_to(attempt) and target.is_file(),
                 "Completed evidence is missing or resolves outside its selected attempt: " + str(name))
            self.verify(target, digest)
        relative = str(Path(directory).resolve().relative_to(self.suite))
        if relative not in self.selected_stage_directories:
            self.selected_stage_directories.append(relative)
        return value

    def table(self, receipt, pathkey, hashkey):
        path = self.path(receipt[pathkey])
        self.verify(path, receipt[hashkey])
        rows = read_rows(path, "\t")
        need(len(rows) == 576, "Native calibration table must contain 576 rows")
        return rows

    def load_data(self, stage, key, label):
        receipt = self.complete(stage)
        directory = self.path(receipt["analysis_dir"])
        hashes = receipt.get("analysis_sha256", {})
        for name in ("selected_hits.tsv.gz", "Counts.json"):
            need(name in hashes, "Completed analysis lacks content seal: " + name)
            self.verify(directory / name, hashes[name])
        counts = self.json(directory / "Counts.json")
        need(counts.get("complete") is True and counts.get("accounting_pass") is True, "Count accounting did not complete")
        need(counts.get("source_records") == self.records, "Count source coverage differs")
        windows = [r for r in counts.get("windows", []) if r.get("source_records") == self.records]
        need(len(windows) == 1, "Expected exactly one count window covering the first 200,000 input records")
        totals = windows[0]
        values = {g: {"time": [], "residual": []} for g in GROUPS}
        events, tracks, n = set(), set(), 0
        with gzip.open(directory / "selected_hits.tsv.gz", "rt", encoding="utf-8", newline="") as stream:
            rows = csv.DictReader(stream, delimiter="\t")
            required = {"source_record", "trackid", "superlayer", "layer", "time", "residual"}
            need(required.issubset(rows.fieldnames or ()), "Selected-hit schema differs")
            for row in rows:
                group = f"SL{int(row['superlayer'])}_L{int(row['layer'])}"
                need(group in values, "Unexpected physical layer in selected-hit input")
                record, track = int(row["source_record"]), int(row["trackid"])
                need(0 <= record < self.records, "Selected source ordinal outside the 200,000-record study window")
                values[group]["time"].append(number(row["time"]))
                values[group]["residual"].append(number(row["residual"]))
                events.add(record)
                tracks.add((record, track))
                n += 1
        need(n == totals["selected_hits"] and len(events) == totals["selected_events"] and len(tracks) == totals["selected_tracks"],
             "Selected-hit identities/counts disagree with completed Counts.json")
        for group in GROUPS:
            for column in values[group]:
                values[group][column] = np.asarray(values[group][column], dtype=float)
        return {"key": key, "label": label, "values": values, "counts": totals, "events": events,
                "warnings": counts.get("warnings", []), "source_records": self.records}

    def make_summaries(self):
        baseline = self.data["BASELINE"]
        for key, data in self.data.items():
            model, iteration = ("COMMON", 0) if key == "BASELINE" else (key.split(":")[0], int(key.split(":")[1]))
            count = {"dataset": key, "model": model, "iteration": iteration, "source_records": self.records}
            for metric in ("selected_events", "selected_tracks", "selected_hits"):
                count[metric] = int(data["counts"][metric])
                count[metric + "_pct_vs_baseline"] = percentage(count[metric], baseline["counts"][metric])
            count.update(selected_events_shared_with_baseline=len(data["events"] & baseline["events"]),
                         selected_events_new_vs_baseline=len(data["events"] - baseline["events"]),
                         selected_events_lost_vs_baseline=len(baseline["events"] - data["events"]))
            self.count_rows.append(count)
            for group in GROUPS:
                values = data["values"][group]
                stats = summary_stats(values["residual"])
                ref = summary_stats(baseline["values"][group]["residual"])
                row = {"dataset": key, "model": model, "iteration": iteration, "group": group, **stats}
                for metric in ("mean_mm", "sd_mm", "rms_mm"):
                    row[metric + "_baseline"] = ref[metric]
                    row[metric + "_change"] = stats[metric] - ref[metric] if stats[metric] is not None and ref[metric] is not None else None
                    row[metric + "_pct_vs_baseline"] = percentage(stats[metric], ref[metric])
                row["time_nonfinite_rows"] = int(np.count_nonzero(~np.isfinite(values["time"])))
                row["time_outside_0_340_rows"] = int(np.count_nonzero(np.isfinite(values["time"]) & ((values["time"] < 0) | (values["time"] >= 340))))
                self.layer_rows.append(row)
                if stats["n_nonfinite"] or row["time_nonfinite_rows"] or row["time_outside_0_340_rows"]:
                    self.warnings.append(f"{key} {group}: nonfinite residual/time or out-of-window time accounted for in summaries")
                for lo, hi in zip(TIME_EDGES[:-1], TIME_EDGES[1:]):
                    membership = np.isfinite(values["time"]) & (values["time"] >= lo) & (values["time"] < hi)
                    # Only a displayed time-bin assignment; no new population cut.
                    self.time_rows.append({"dataset": key, "model": model, "iteration": iteration, "group": group,
                                           "time_low_ns": float(lo), "time_high_exclusive_ns": float(hi),
                                           **summary_stats(values["residual"][membership])})
        for key, fit in self.fits.items():
            for group in GROUPS:
                row = fit["t2d"][group]
                ndf, chi2 = finite_or_none(row.get("native_ndf")), finite_or_none(row.get("native_chi2"))
                point_count = finite_or_none(row.get("points"))
                slices = [r for r in fit["slices"] if r["group"] == group]
                self.fit_rows.append({"model": fit["model"], "iteration": fit["iteration"], "group": group,
                                      "native_valid": yes(row.get("native_valid")), "native_attempted": yes(row.get("attempted")),
                                      "usable_for_recook": yes(row.get("usable_for_recook")), "action": fit["actions"][group],
                                      "t2d_points": int(point_count) if point_count is not None else None,
                                      "points_minus_five_free": int(point_count) - 5 if point_count is not None else None,
                                      "native_ndf": ndf, "native_chi2": chi2,
                                      "native_chi2_over_native_ndf": chi2 / ndf if chi2 is not None and ndf is not None and ndf > 0 else None,
                                      "usable_slices": sum(yes(r.get("usable_for_t2d")) for r in slices),
                                      "slice_rows": len(slices), "exception": row.get("exception", "")})

    def series(self, model=None, iterations=None):
        if model is None:
            return [self.data["BASELINE"]]
        chosen = self.selections[model] if iterations is None else iterations
        need(all(n in self.selections[model] for n in chosen), "Plot refers to an unselected iteration")
        return [self.data["BASELINE"]] + [self.data[f"{model}:{n}"] for n in chosen]

    def comparison_windows(self, model):
        chosen = self.selections[model]
        return [chosen[index:index + 2] for index in range(0, len(chosen), 2)]


def formatted(value, digits=3):
    return "unavailable" if value is None or not math.isfinite(number(value)) else f"{float(value):.{digits}g}"


def group_label(group):
    return group.replace("_", "/")


class Presentation:
    def __init__(self, path, synthetic=False):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from reportlab.pdfgen import canvas
        self.plt = plt
        plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 12,
                             "axes.labelsize": 10, "legend.fontsize": 9, "xtick.labelsize": 9, "ytick.labelsize": 9,
                             "axes.spines.top": False, "axes.spines.right": False})
        self.canvas = canvas.Canvas(str(path), pagesize=(1152, 648))
        self.canvas.setTitle("NativeFit Test 6  /  Corrected  /  D  /  T0 default  /  First 200K input records")
        self.canvas.setAuthor("")
        self.synthetic, self.pages = synthetic, []

    def page(self, title, goal, figure=None, note="", body=None):
        from reportlab.lib.utils import ImageReader
        c = self.canvas
        page = len(self.pages) + 1
        c.setFillColorRGB(0.04, 0.16, 0.24)
        c.rect(0, 570, 1152, 78, fill=1, stroke=0)
        c.setFillColorRGB(1, 1, 1)
        c.setFont("Helvetica-Bold", 24)
        c.drawString(38, 610, title)
        c.setFont("Helvetica", 14)
        c.drawString(39, 584, goal)
        if figure is not None:
            buf = io.BytesIO()
            figure.savefig(buf, format="png", dpi=150, facecolor="white")
            buf.seek(0)
            c.drawImage(ImageReader(buf), 32, 75, width=1088, height=475, preserveAspectRatio=True, anchor="c")
            self.plt.close(figure)
        if body:
            body(c)
        c.setFillColorRGB(0.25, 0.29, 0.34)
        c.setFont("Helvetica", 10)
        for index, line in enumerate(note.split("\n")):
            c.drawString(39, 54 - 13 * index, line)
        if self.synthetic:
            c.setFillColorRGB(0.75, 0.11, 0.13)
            c.setFont("Helvetica-Bold", 11)
            c.drawRightString(1110, 555, "SYNTHETIC QA - NOT DETECTOR RESULTS")
        c.setFillColorRGB(0.25, 0.29, 0.34)
        c.setFont("Helvetica", 11)
        c.drawString(39, 18, "Run 022522   /   NativeFit Test 6   /   Corrected   /   200K   /   D = doca - residual   /   T0 default   /   " + T0_FILE)
        c.drawRightString(1110, 18, str(page))
        c.showPage()
        self.pages.append({"page": page, "title": title, "goal": goal, "note": note})

    def figure(self, rows=1, cols=1):
        figure, axes = self.plt.subplots(rows, cols, figsize=(13.6, 5.94), squeeze=False)
        figure.subplots_adjust(left=0.065, right=0.98, bottom=0.13, top=0.90, hspace=0.44, wspace=0.27)
        return figure, axes

    def save(self):
        self.canvas.save()


def legend_stages(figure, series):
    from matplotlib.lines import Line2D
    need(len(series) <= 3, "A comparison panel can contain at most three sample curves")
    figure.legend([Line2D([], [], color=COLORS[n], lw=2) for n in range(len(series))], [d["label"] for d in series],
                  loc="upper center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 1.01))


def unavailable(ax, text="No finite selected values"):
    ax.text(0.5, 0.5, text, ha="center", va="center", transform=ax.transAxes, color="#7A3D30")


def draw_intro(deck, study):
    if not study.models:
        title = "Native T2D common baseline  /  T0 default"
        goal = "Inspect the completed baseline before any branch comparison."
        headline = "Measure the baseline residuals and track counts."
        scope = "Completed common baseline only. No branch fit or recook is needed by this report."
        block = ("Baseline", "completed reconstruction")
        middle = "Show the applied starting T2D calibration."
    elif study.full_study:
        title = "Native T2D fits for D  /  T0 default"
        goal = "Compare all five completed calibration cycles for each method."
        headline = "Measure how the residuals and track counts change."
        scope = "One common baseline, then five successive updates in each independent branch."
        block = ("3 x 5", "native branches x cycles")
        middle = "Inspect the completed native calibration fits."
    else:
        title = "Completed native T2D recook  /  T0 default"
        goal = "Compare only the selected completed recooks with the common baseline."
        headline = "Measure the changes in the completed stages."
        scope = "; ".join(LABELS[m] + ": Recook " + ", ".join(map(str, study.selections[m])) for m in study.models)
        block = (str(len(study.fits)), "selected completed recooks")
        middle = "Inspect the completed native calibration fits."
    def body(c):
        c.setFillColorRGB(0.08, 0.21, 0.28)
        c.setFont("Helvetica-Bold", 30)
        c.drawString(50, 495, "Keep all 576 production wire offsets unchanged.")
        c.drawString(50, 452, middle)
        c.drawString(50, 409, headline)
        blocks = [(50, f"{study.records:,}", f"first records of {study.source['source_records_total']:,}"), (420, "576", "production T0 values"),
                  (790, block[0], block[1])]
        for x, value, label in blocks:
            c.setFillColorRGB(0.93, 0.96, 0.97)
            c.roundRect(x, 235, 310, 125, 10, fill=1, stroke=0)
            c.setFillColorRGB(0.01, 0.43, 0.53)
            c.setFont("Helvetica-Bold", 32)
            c.drawString(x + 20, 305, value)
            c.setFont("Helvetica", 16)
            c.drawString(x + 20, 267, label)
        c.setFillColorRGB(0.22, 0.27, 0.32)
        filename = study.source["source_file"]
        if len(filename) > 116:
            filename = filename[:55] + "..." + filename[-55:]
        c.setFont("Helvetica", 14)
        c.drawString(50, 205, "Input HIPO   /   " + filename)
        c.setFont("Helvetica", 17)
        c.drawString(50, 180, "COATJAVA 14.2.0 with the Test6 correction set.  D = doca - residual.")
        c.setFont("Helvetica", 14 if len(scope) > 95 else 17)
        if len(scope) > 140:
            for index, part in enumerate(scope.split("; ")):
                c.drawString(50, 160 - 24 * index, part)
        else:
            c.drawString(50, 145, scope)
    deck.page(title, goal, body=body,
              note="These comparisons describe selected tracks. The true trajectories are unknown.")


def draw_t0(deck, study):
    by_layer = {group: sorted((r for r in study.t0_rows if int(r["layer"]) == PACKED[group]),
                              key=lambda r: int(r["component"])) for group in GROUPS}
    fig, axs = deck.figure(1, 2)
    ax = axs[0, 0]
    counts = [len(by_layer[g]) for g in GROUPS]
    ax.bar(range(8), counts, color=COLORS[1], width=0.72)
    for i, count in enumerate(counts):
        ax.text(i, count + 1.6, str(count), ha="center", fontsize=12)
    ax.set_ylim(0, 112)
    ax.set_ylabel("Number of wires")
    ax.set_xticks(range(8), [group_label(g) for g in GROUPS], rotation=32, ha="right")
    ax.set_title("All 576 wire offsets match the archived reference")
    ax = axs[0, 1]
    ax.axis("off")
    table_data = []
    for group in GROUPS:
        values = [number(r["applied_t0"]) for r in by_layer[group]]
        table_data.append([group_label(group), f"{min(values):.2f}", f"{np.median(values):.2f}", f"{max(values):.2f}"])
    table = ax.table(cellText=table_data, colLabels=["Layer", "Min (ns)", "Median (ns)", "Max (ns)"],
                     cellLoc="center", bbox=[0.01, 0.25, 0.98, 0.70])
    table.auto_set_font_size(False)
    table.set_fontsize(11)
    for (i, j), cell in table.get_celld().items():
        cell.set_edgecolor("#FFFFFF")
        cell.set_facecolor("#0A293E" if i == 0 else ("#E7F2F5" if i % 2 else "#F6F9FA"))
        if i == 0:
            cell.set_text_props(color="white", weight="bold")
    ax.text(0.01, 0.17, "Production CCDB for run 022522, variation rgl_spring2025\n"
            "September 11, 2026 at 10:00 AM in New York", transform=ax.transAxes, va="top", fontsize=11)
    deck.page("T0 default values by layer", "Verify that reconstruction preserves the production time offset for every wire.", fig,
              note="The fresh CCDB copy provides all 576 offsets. The archived table serves only as a check.")
    for half in range(2):
        fig, axs = deck.figure(2, 2)
        for group, ax in zip(GROUPS[4 * half:4 * half + 4], axs.flat):
            rows = by_layer[group]
            ax.scatter([int(r["component"]) for r in rows], [number(r["applied_t0"]) for r in rows],
                       s=21, color=COLORS[1], marker="o", zorder=3)
            ax.set_title(group_label(group))
            ax.set_xlabel("Wire number")
            ax.set_ylabel("T0 (ns)")
            ax.grid(alpha=0.2)
        deck.page(f"T0 default by wire - layers {4 * half + 1}-{4 * half + 4}",
                  "Inspect the production time offset of each wire.", fig,
                  note="Each dot shows one production CCDB value. All recooks use the same time offsets.")


def draw_scope_and_counts(deck, study):
    fig, axs = deck.figure(1, 2)
    texts = [("Before native reconstruction", [f"First {study.records:,} of {study.source['source_records_total']:,} input records.", "Keep metadata and empty-wire records in that window.", "Keep wires with native calibrated integer ADC > 500.", "Use the same wire skim and T0 values in every recook."]),
             ("Existing selected-track population", ["Native track association and stored sum_adc >= 12,500.", "Every associated hit passes ADC > 500.", "At least one qualifying hit in each of eight layers.", "0 <= time < 340 ns and residual != 0.", "Existing finite-value checks; extra layer hits allowed."])]
    for ax, (title, lines) in zip(axs.flat, texts):
        ax.axis("off")
        ax.text(0.0, 0.92, title, weight="bold", fontsize=17, transform=ax.transAxes)
        for n, text in enumerate(lines):
            ax.text(0.0, 0.76 - 0.12 * n, text, fontsize=12.5, transform=ax.transAxes)
    deck.page("Keep the comparison population explicit", "Use the completed selection exactly as it was exported.", fig,
              note="All stages use the same source records. Reconstructed tracks and selected hits can change between stages.")
    fig, axs = deck.figure(1, 3)
    for ax, metric, title in zip(axs.flat, ("selected_events", "selected_tracks", "selected_hits"), ("Selected events", "Selected tracks", "Selected hits")):
        for index, model in enumerate(study.models):
            data = study.series(model)
            y = [d["counts"][metric] for d in data]
            ax.plot([0] + study.selections[model], y, marker=("o", "s", "^")[index], color=("#007F9E", "#8C5A9E", "#D56D18")[index], label=LABELS[model])
        if not study.models:
            ax.plot([0], [study.data["BASELINE"]["counts"][metric]], "o", color=COLORS[0], label="Baseline")
        ax.set_title(title)
        ticks = [0] + sorted({n for iterations in study.selections.values() for n in iterations})
        ax.set_xticks(ticks, ["Base" if n == 0 else str(n) for n in ticks])
        ax.set_xlabel("Completed recook iteration (0 = baseline)")
        ax.set_ylabel("Count")
        ax.grid(alpha=0.2)
        ax.ticklabel_format(axis="y", style="sci", scilimits=(-4, 5))
    handles, labels = axs[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=3, frameon=False)
    deck.page("How many events, tracks and hits remain?", "Show the population change alongside the residual comparisons.", fig,
              note="Only selected completed stages are shown. Exact counts are in Counts_Summary.tsv.\nPercentage change = 100 x (current - baseline) / baseline; zero denominator is unavailable.")


def draw_fit_status(deck, study):
    from matplotlib.colors import ListedColormap
    for model in study.models:
        iterations = study.selections[model]
        fig, axs = deck.figure(1, 2)
        matrix = np.zeros((8, len(iterations)), dtype=int)
        summaries = []
        for column, iteration in enumerate(iterations):
            fit = study.fits[f"{model}:{iteration}"]
            native_count = sum(yes(r.get("native_valid")) for r in fit["t2d"].values())
            applied = sum(action == "APPLY_NATIVE_VALID_FINITE" for action in fit["actions"].values())
            summaries.append([iteration, native_count, applied, 8 - applied])
            for row, group in enumerate(GROUPS):
                matrix[row, column] = fit["actions"][group] == "APPLY_NATIVE_VALID_FINITE"
        ax = axs[0, 0]
        ax.imshow(matrix, aspect="auto", cmap=ListedColormap(["#E1B277", "#91C6CF"]), vmin=0, vmax=1)
        ax.set_yticks(range(8), [group_label(g) for g in GROUPS])
        ax.set_xticks(range(len(iterations)), [f"Fit {n}" for n in iterations])
        ax.set_title("A = applied; R = previous layer retained")
        for row in range(8):
            for column in range(len(iterations)):
                ax.text(column, row, "A" if matrix[row, column] else "R", ha="center", va="center", weight="bold")
        ax = axs[0, 1]
        ax.axis("off")
        table = ax.table(cellText=summaries, colLabels=["Fit", "Native\nVALID", "Applied", "Retained"], cellLoc="center", loc="center")
        table.auto_set_font_size(False)
        table.set_fontsize(12)
        table.scale(1, 2.0)
        deck.page(LABELS[model] + ": which fits were applied?", "Separate native fit validity from the calibration actually used.", fig,
                  note="All methods require native VALID for slices and T2D curves. Unusable layers retain their previous calibration.\nNative NDF is preserved as returned. No chi2/NDF is reported when native NDF <= 0.")


def comparison_label(model, iterations):
    if model is None:
        return "Baseline"
    return LABELS[model] + " | recook " + ", ".join(map(str, iterations))


def draw_residuals(deck, study, model=None, iterations=None):
    iterations = [] if model is None else iterations
    series = study.series(model, iterations)
    label = comparison_label(model, iterations)
    for half in range(2):
        fig, axs = deck.figure(2, 2)
        legend_stages(fig, series)
        for group, ax in zip(GROUPS[half * 4:half * 4 + 4], axs.flat):
            arrays = [d["values"][group]["residual"] for d in series]
            arrays = [a[np.isfinite(a)] for a in arrays]
            finite = np.concatenate(arrays)
            if finite.size:
                lo, hi = float(np.min(finite)), float(np.max(finite))
                if lo == hi:
                    margin = max(abs(lo) * 0.01, 0.001)
                    lo, hi = lo - margin, hi + margin
                edges = np.linspace(lo, hi, 101)
                for index, array in enumerate(arrays):
                    if array.size:
                        counts, _ = np.histogram(array, edges)
                        ax.stairs(counts / array.size, edges, color=COLORS[index], linewidth=1.5)
                ax.set_xlim(lo, hi)
                ax.set_yscale("symlog", linthresh=1.0 / max(a.size for a in arrays))
            else:
                unavailable(ax)
            ax.set_title(group_label(group) + "  | N=" + "/".join(str(a.size) for a in arrays), fontsize=11)
            ax.set_xlabel("Signed residual [mm]")
            ax.set_ylabel("Fraction per common bin")
            ax.grid(alpha=0.2)
        deck.page(f"{label}: signed residuals {half + 1}/2", "Inspect the residual shapes and retain their full observed tails.", fig,
                  note="Displayed samples share each layer's full-range bin edges. N is finite hits in the legend's order.\nFraction is bin count / sample N. The y scale is linear near zero and logarithmic above it; no residual fit or clipping is applied.")


def draw_metrics(deck, study, model=None, iterations=None):
    iterations = [] if model is None else iterations
    series = study.series(model, iterations)
    label = comparison_label(model, iterations)
    fig, axs = deck.figure(1, 3)
    for ax, metric, title in zip(axs.flat, ("mean_mm", "sd_mm", "rms_mm"), ("Signed mean", "Population SD", "RMS about zero")):
        available = 0
        for index, data in enumerate(series):
            rows = [next(r for r in study.layer_rows if r["dataset"] == data["key"] and r["group"] == group) for group in GROUPS]
            values = [r[metric] if r[metric] is not None else np.nan for r in rows]
            available += sum(math.isfinite(v) for v in values)
            ax.plot(range(8), values, marker="o", ms=4, color=COLORS[index], label=data["label"])
        if not available:
            unavailable(ax)
        ax.set_title(title)
        ax.set_ylabel("mm")
        ax.set_xticks(range(8), [group_label(g) for g in GROUPS], rotation=60, ha="right")
        ax.grid(alpha=0.2)
        if metric == "mean_mm":
            ax.axhline(0, color="#333333", lw=0.5)
    fig.subplots_adjust(bottom=0.23)
    legend_stages(fig, series)
    deck.page(f"{label}: mean, spread and RMS", "Distinguish the signed mean from the residual spread.", fig,
              note="Mean = average residual. SD = sqrt[average((residual - mean)^2)]. RMS = sqrt[average(residual^2)].\nAll finite selected residuals contribute; missing points mean unavailable. These are descriptive spreads, not fit widths or uncertainties.")
    if not iterations:
        return
    fig, axs = deck.figure(1, 3)
    for ax, metric, title in zip(axs.flat, ("mean_mm_change", "sd_mm_pct_vs_baseline", "rms_mm_pct_vs_baseline"),
                                ("Mean change [mm]", "SD change [%]", "RMS change [%]")):
        available = 0
        for color_index, iteration in enumerate(iterations, 1):
            rows = [next(r for r in study.layer_rows if r["dataset"] == f"{model}:{iteration}" and r["group"] == group) for group in GROUPS]
            y = [r[metric] if r[metric] is not None else np.nan for r in rows]
            available += sum(math.isfinite(v) for v in y)
            ax.plot(range(8), y, marker="o", color=COLORS[color_index], label=f"Recook {iteration}")
        if not available:
            unavailable(ax, "Change unavailable")
        ax.set_title(title)
        ax.axhline(0, color="#444444", lw=0.8)
        ax.set_xticks(range(8), [group_label(g) for g in GROUPS], rotation=60, ha="right")
        ax.grid(alpha=0.2)
    fig.subplots_adjust(bottom=0.23)
    handles, labels = axs[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False)
    deck.page(f"{label}: changes from baseline", "Quantify each change using an explicit baseline denominator.", fig,
              note="SD/RMS change [%] = 100 x (current - baseline) / baseline for that layer. Negative means a smaller value; zero denominator is unavailable.\nMean change is shown in mm because a near-zero signed mean is an unstable percentage denominator. Numerical mean percentages are retained in the TSV.")


def draw_time_width(deck, study, model=None, iterations=None):
    iterations = [] if model is None else iterations
    series = study.series(model, iterations)
    label = comparison_label(model, iterations)
    for half in range(2):
        fig = deck.plt.figure(figsize=(13.6, 5.94))
        outer = fig.add_gridspec(2, 2, left=0.065, right=0.98, bottom=0.10, top=0.90, hspace=0.35, wspace=0.25)
        legend_stages(fig, series)
        for position, group in enumerate(GROUPS[4 * half:4 * half + 4]):
            inner = outer[position // 2, position % 2].subgridspec(2, 1, height_ratios=(2, 1), hspace=0.05)
            upper, lower = fig.add_subplot(inner[0]), fig.add_subplot(inner[1])
            available = 0
            for index, data in enumerate(series):
                rows = [r for r in study.time_rows if r["dataset"] == data["key"] and r["group"] == group]
                centers = [(r["time_low_ns"] + r["time_high_exclusive_ns"]) / 2 for r in rows]
                width = [r["sd_mm"] if r["sd_mm"] is not None else np.nan for r in rows]
                available += sum(math.isfinite(v) for v in width)
                upper.plot(centers, width, ".-", ms=3, lw=1, color=COLORS[index])
                lower.step(centers, [r["n_finite"] for r in rows], where="mid", color=COLORS[index], lw=1)
            if not available:
                unavailable(upper, "No finite residuals in these time bins")
            upper.set_title(group_label(group), fontsize=11)
            upper.set_ylabel("SD [mm]")
            upper.tick_params(labelbottom=False)
            lower.set_ylabel("N")
            lower.set_xlabel("Native hit time [ns]")
            for ax in (upper, lower):
                ax.set_xlim(0, 340)
                ax.grid(alpha=0.2)
        deck.page(f"{label}: time dependence {half + 1}/2", "Check residual spread together with the number of hits in every time bin.", fig,
                  note="Ten-ns bins [low, high); SD is the population spread of finite signed residuals. Empty bins are gaps; a one-hit bin has SD=0.\nThe lower panels show finite-hit counts. No error bars, fitted widths, smoothing, pooling or statistical significance are inferred.")


def draw_t2d(deck, study, model, iterations):
    label = comparison_label(model, iterations)
    for half in range(2):
        fig, axs = deck.figure(2, 2)
        for group, ax in zip(GROUPS[4 * half:4 * half + 4], axs.flat):
            statuses, displayed = [], 0
            for color_index, iteration in enumerate(iterations, 1):
                fit = study.fits[f"{model}:{iteration}"]
                row = fit["t2d"][group]
                slices = [r for r in fit["slices"] if r["group"] == group and yes(r.get("usable_for_t2d"))]
                points = [r for r in slices if all(math.isfinite(number(r.get(k))) for k in ("time_ns", "center_mm", "t2d_error_mm")) and number(r["t2d_error_mm"]) > 0]
                if points:
                    ax.errorbar([number(r["time_ns"]) for r in points], [number(r["center_mm"]) for r in points],
                                yerr=[number(r["t2d_error_mm"]) for r in points], fmt=".", ms=2.5, elinewidth=0.55,
                                alpha=0.7, color=COLORS[color_index], label=f"Fit {iteration}: centers + widths")
                    displayed += len(points)
                x = np.linspace(0, 340, 681)
                curve = t2d_curve(row, x)
                action = fit["actions"][group]
                applied = action == "APPLY_NATIVE_VALID_FINITE"
                if curve is not None and np.any(np.isfinite(curve)):
                    ax.plot(x, curve, color=COLORS[color_index], ls="-" if applied else ":", lw=1.5)
                    displayed += 1
                if not applied:
                    prior = t2d_curve(row, x, "seed_")
                    if prior is not None and np.any(np.isfinite(prior)):
                        ax.plot(x, prior, color=COLORS[color_index], ls="--", lw=1.2)
                        displayed += 1
                statuses.append(f"{iteration}: " + ("applied" if applied else "retained"))
            if not displayed:
                unavailable(ax, "No finite native fit curve or usable points")
            ax.set_title(group_label(group) + " | " + "; ".join(statuses), fontsize=10.5)
            ax.set_xlabel("Native hit time [ns]")
            ax.set_ylabel("D [mm]")
            ax.set_xlim(0, 340)
            ax.grid(alpha=0.2)
        from matplotlib.lines import Line2D
        fig.legend([Line2D([], [], color=COLORS[index], marker=".") for index in range(1, len(iterations) + 1)],
                   [f"Fit {n}" for n in iterations], loc="upper center", ncol=2, frameon=False)
        deck.page(f"{label}: native T2D results {half + 1}/2", "Show the recorded slice centers, width weights and fitted functions.", fig,
                  note="Both Gaussian methods use fitted |sigma|. Cauchy uses fitted |gamma|. The bars show these widths. No centroid errors are used.\nSolid curve: applied native result. Dotted: native result not applied. Dashed: retained preceding curve. This report performs no fit.")


def draw_baseline_t2d(deck, study):
    """Evaluate the complete applied baseline table; do not manufacture a fit."""
    x = np.linspace(0, 340, 681)
    for half in range(2):
        fig, axs = deck.figure(2, 2)
        for group, ax in zip(GROUPS[4 * half:4 * half + 4], axs.flat):
            rows = [r for r in study.start_table if int(r["layer"]) == PACKED[group]]
            unique = {}
            for row in rows:
                key = tuple(row.get(name) for name in PARS)
                unique.setdefault(key, row)
            shown = 0
            for row in unique.values():
                curve = t2d_curve(row, x)
                if curve is not None and np.any(np.isfinite(curve)):
                    ax.plot(x, curve, color=COLORS[0], lw=1.3, alpha=0.8)
                    shown += 1
            if not shown:
                unavailable(ax, "No finite evaluable baseline curve")
            ax.set_title(f"{group_label(group)} | {len(rows)} wires; {shown} distinct curves", fontsize=11)
            ax.set_xlabel("Native hit time [ns]")
            ax.set_ylabel("Applied T2D distance [mm]")
            ax.set_xlim(0, 340)
            ax.grid(alpha=0.2)
        deck.page(f"Baseline calibration curves {half + 1}/2", "Show the applied starting table before any branch fit.", fig,
                  note="The recorded 576-row baseline table supplies every wire's coefficients; identical curves are drawn once.\nThese are evaluations of the applied native expression, with t2_width=10 ns. No fitted slice points or new fit are invented.")


def draw_interpretation(deck, study):
    fig, axs = deck.figure(1, 2)
    ax = axs[0, 0]
    if study.models:
        final = [next(r for r in study.count_rows if r["dataset"] == f"{model}:{max(study.selections[model])}") for model in study.models]
        x = np.arange(len(final))
        ax.bar(x - 0.2, [r["selected_events_shared_with_baseline"] for r in final], width=0.2, color=COLORS[0], label="Selected in both")
        ax.bar(x, [r["selected_events_new_vs_baseline"] for r in final], width=0.2, color=COLORS[1], label="Newly selected")
        ax.bar(x + 0.2, [r["selected_events_lost_vs_baseline"] for r in final], width=0.2, color=COLORS[2], label="No longer selected")
        ax.set_xticks(x, [LABELS[m] + f"\nRecook {max(study.selections[m])}" for m in study.models])
        ax.set_ylabel("Selected event count")
        ax.set_title("Latest selected recook vs baseline")
        ax.legend(loc="best", fontsize=9)
        ax.grid(axis="y", alpha=0.2)
    else:
        ax.axis("off")
        ax.text(0, 0.86, "Completed common baseline only", transform=ax.transAxes, weight="bold", fontsize=17)
        ax.text(0, 0.66, "No branch fit or recook was read.\nNo claim about future changes is made.\nThe applied table is shown without a new fit.", transform=ax.transAxes, fontsize=13, linespacing=1.8)
    ax = axs[0, 1]
    ax.axis("off")
    lines = ["Same raw source events; selection can still change.", "Track identifiers are not paired across cooks here.", "A narrower distribution may reflect population changes.", "VALID is a numerical fit result, not a truth comparison.", "No known-momentum or known-trajectory test is included.", "All counts, tails, failures and denominators are exported."]
    for index, text in enumerate(lines):
        ax.text(0.0, 0.91 - index * 0.13, text, transform=ax.transAxes, fontsize=12)
    nonfinite = sum(r["n_nonfinite"] for r in study.layer_rows)
    if nonfinite:
        ax.text(0.0, 0.08, f"Nonfinite selected residual rows: {nonfinite}; none replaced.", transform=ax.transAxes, fontsize=11, color="#8D3D20")
    deck.page("Read the changes with their limits", "Separate measured population changes from claims about tracking accuracy.", fig,
              note="Event overlap uses source-record ordinals. It is not a matched-track residual comparison. Missing/nonfinite summaries are explicitly marked unavailable.")


def render(study, output):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    # An interrupted rerender must not leave a current completion marker.
    (output / "REPORT_COMPLETE.json").unlink(missing_ok=True)
    partial = output / (PDF_NAME + ".partial")
    deck = Presentation(partial, study.synthetic)
    draw_intro(deck, study)
    draw_t0(deck, study)
    draw_scope_and_counts(deck, study)
    draw_fit_status(deck, study)
    if not study.models:
        draw_residuals(deck, study)
        draw_metrics(deck, study)
        draw_time_width(deck, study)
        draw_baseline_t2d(deck, study)
    for model in study.models:
        for iterations in study.comparison_windows(model):
            draw_residuals(deck, study, model, iterations)
            draw_metrics(deck, study, model, iterations)
            draw_time_width(deck, study, model, iterations)
            draw_t2d(deck, study, model, iterations)
    draw_interpretation(deck, study)
    deck.save()
    partial.replace(output / PDF_NAME)
    tables = {"Counts_Summary.tsv": study.count_rows, "Residual_Summary.tsv": study.layer_rows,
              "Residual_TimeBins_10ns.tsv": study.time_rows, "Native_Fit_Status.tsv": study.fit_rows,
              "T0_Applied_Provenance.tsv": study.t0_rows, "Slide_Index.tsv": deck.pages}
    empty_fit_fields = ["model", "iteration", "group", "native_valid", "native_attempted", "usable_for_recook", "action",
                        "t2d_points", "points_minus_five_free", "native_ndf", "native_chi2", "native_chi2_over_native_ndf",
                        "usable_slices", "slice_rows", "exception"]
    for name, rows in tables.items():
        write_rows(output / name, rows, list(rows[0]) if rows else empty_fit_fields)
    summary = {"status": "REPORT_COMPLETE", "synthetic_only": study.synthetic, "suite": str(study.suite),
               "accepted_source_files": [study.source["source_file"]], "wire_skim": SKIM_NAME,
               "expected_source_file": study.source.get("source_file"), "expected_source_bytes": study.source.get("source_bytes"),
               "source_file": study.source.get("source_file"), "source_records_total": study.source.get("source_records_total"),
               "source_sha256": study.source.get("source_sha256"), "source_bytes": study.source.get("source_bytes"),
               "source_record_start": 0, "source_record_end_exclusive": study.records,
               "source_records": study.records, "run": study.state.get("run"), "t0_input_sha256": study.state.get("t0_input_sha256"),
               "models": list(study.models), "configured_models": list(MODELS), "cycles_per_branch": MAX_CYCLES,
               "selected_iterations": study.selections,
               "report_scope": "all_five_cycles" if study.full_study else "selected_recooks" if study.models else "baseline_only",
               "selected_stage_directories": study.selected_stage_directories, "selected_evidence_files": study.selected_evidence_files,
               "pages": len(deck.pages), "native_fit_invocations_by_report": 0,
               "source_population": "Completed selected_hits.tsv.gz; no new selection", "residual_field": "AHDC::hits.residual",
               "distance_definition": "doca - residual", "sd_definition": "Population standard deviation, ddof=0",
               "rms_definition": "sqrt(mean(residual^2)), about zero", "percentage_definition": "100*(current-baseline)/baseline",
               "zero_baseline_percentage": None, "nonfinite_policy": "Counted separately; never replaced; unavailable plot/statistic marked",
               "histogram_policy": "Per-layer common full finite range across each displayed baseline/recook comparison window; all tails retained",
               "native_ndf_policy": "Preserved as returned; chi2/ndf unavailable when native NDF<=0; points_minus_five_free is a separate descriptive count, never substituted for native NDF",
               "new_track_matching": False, "new_fits": False, "warnings": study.warnings,
               "portable_export_context": study.export_context,
               "t0_file": T0_FILE, "t0_file_role": "verification_only", "t0_source": "production_ccdb",
               "study_id": STUDY_ID, "version": VERSION, "t0_label": "T0 default", "residual_mode": "ordinary",
               "t2d_vertical_error": {"GAUSSIAN_PSF": "abs(sigma)", "GAUSSIAN_DIRECT": "abs(sigma)", "CAUCHY": "abs(gamma)"},
               "t0_provenance": study.t0, "counts": study.count_rows, "layer_residuals": study.layer_rows,
               "native_fit_status": study.fit_rows, "inputs": study.evidence}
    write_json(output / "Numerical_Summary.json", summary)
    write_json(output / "Slide_Index.json", deck.pages)
    files = {p.name: {"bytes": p.stat().st_size, "sha256": sha256(p)} for p in output.iterdir() if p.is_file() and p.name != "REPORT_COMPLETE.json"}
    write_json(output / "REPORT_COMPLETE.json", {"status": "REPORT_COMPLETE", "synthetic_only": study.synthetic,
                                                "selected_iterations": study.selections,
                                                "selected_stage_directories": study.selected_stage_directories,
                                                "pages": len(deck.pages), "files": files})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--method", choices=MODELS, help="Select one completed method/iteration with --iteration")
    parser.add_argument("--iteration", type=int, choices=range(1, MAX_CYCLES + 1), help="Compare baseline, previous recook if any, and this completed recook")
    parser.add_argument("--baseline-only", action="store_true", help="Read only the completed common baseline")
    args = parser.parse_args(argv)
    if args.baseline_only and (args.method is not None or args.iteration is not None):
        parser.error("--baseline-only cannot be combined with --method or --iteration")
    if (args.method is None) != (args.iteration is None):
        parser.error("--method and --iteration must be supplied together")
    selections = {} if args.baseline_only else None
    if args.method is not None:
        selections = {args.method: [args.iteration - 1, args.iteration] if args.iteration > 1 else [1]}
    study = Study(args.suite, selections=selections)
    summary = render(study, args.output)
    print(f"REPORT_COMPLETE: {summary['pages']} pages; " + str(args.output / PDF_NAME), flush=True)
    if study.synthetic:
        print("SYNTHETIC QA ONLY; not detector reconstruction results", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print("REPORT FAILED: " + str(error), file=sys.stderr)
        raise
