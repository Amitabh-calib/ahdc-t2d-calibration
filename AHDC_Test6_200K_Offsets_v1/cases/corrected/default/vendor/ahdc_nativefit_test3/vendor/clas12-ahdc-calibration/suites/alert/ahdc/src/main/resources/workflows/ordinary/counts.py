#!/usr/bin/env python3
"""Count the same strict track sample in successive prefixes of one native export.

No fits, HIPO changes, reconstruction, raw-wire skim, or calibration writes are
performed here. Original NaN/Infinity text is retained in row evidence. A count
increase is reported as a count increase, not a statistical-significance claim.
"""
import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

GROUPS = ((1, 1), (2, 1), (2, 2), (3, 1), (3, 2), (4, 1), (4, 2), (5, 1))
GROUP_INDEX = {g: i for i, g in enumerate(GROUPS)}
SOURCE_RECORDS = 637047
WINDOWS = (200000, 300000, 400000, 500000, 600000, SOURCE_RECORDS)
TOTAL_ADC = 12500
HIT_ADC = 500
RUN = 22522
HIT_REQUIRED = ("source_record", "run", "event", "hitrow", "hit_id", "trackid",
                "superlayer", "layer", "adc", "time", "doca", "residual", "distance")
TRACK_REQUIRED = ("source_record", "kfrow", "id", "n_hits", "sum_adc")
EVENT_REQUIRED = ("source_record", "run", "RUN_rows", "hit_rows", "kftrack_rows")
REFERENCE_CHECKS = ()


class CountAuditError(RuntimeError):
    pass


def text_open(path, mode="rt"):
    path = Path(path)
    if path.suffix == ".gz":
        return gzip.open(path, mode, encoding="utf-8", newline="", compresslevel=1)
    return open(path, mode, encoding="utf-8", newline="")


def read_rows(path, required):
    with text_open(path) as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        if not rows.fieldnames or not set(required).issubset(rows.fieldnames):
            raise CountAuditError("Missing TSV columns in %s: %s" %
                                (path, sorted(set(required) - set(rows.fieldnames or ()))))
        if len(rows.fieldnames) != len(set(rows.fieldnames)):
            raise CountAuditError("Duplicate TSV header in " + str(path))
        for number, row in enumerate(rows, 2):
            if None in row or any(v is None for v in row.values()):
                raise CountAuditError("Malformed TSV row %s:%d" % (path, number))
            yield row


def fields(path, required):
    with text_open(path) as stream:
        names = next(csv.reader(stream, delimiter="\t"), [])
    if not set(required).issubset(names):
        raise CountAuditError("Missing TSV columns in " + str(path))
    return names


def integer(value):
    try:
        return int(value)
    except ValueError:
        number = float(value)
        if not math.isfinite(number) or not number.is_integer():
            raise ValueError("Not a finite integer: " + str(value))
        return int(number)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def finite(value):
    return value is not None and math.isfinite(value)


def safe_json(value):
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, dict):
        return {str(k): safe_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_json(v) for v in value]
    return value


def write_json(path, data):
    Path(path).write_text(json.dumps(safe_json(data), indent=2, allow_nan=False) + "\n", encoding="utf-8")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            digest.update(block)
    return digest.hexdigest()


def output_writer(stack, path, names, delimiter="\t"):
    stream = stack.enter_context(text_open(path, "wt"))
    writer = csv.DictWriter(stream, fieldnames=names, delimiter=delimiter, extrasaction="ignore")
    writer.writeheader()
    return writer


def write_table(path, rows, names):
    with ExitStack() as stack:
        writer = output_writer(stack, path, names, ",")
        writer.writerows(rows)


class EventRows:
    """Read at most one event's rows ahead; native row order is checked."""

    def __init__(self, path, required, row_key):
        self.rows = iter(read_rows(path, required))
        self.row_key = row_key
        self.previous = None
        self.next_row = None
        self.advance()

    def advance(self):
        self.next_row = next(self.rows, None)
        if self.next_row is None:
            return
        key = (integer(self.next_row["source_record"]), integer(self.next_row[self.row_key]))
        if self.previous is not None and key <= self.previous:
            raise CountAuditError("Duplicate/out-of-order native row: %s" % (key,))
        self.previous = key

    def take(self, source_record):
        result = []
        while self.next_row is not None:
            source = integer(self.next_row["source_record"])
            if source < source_record:
                raise CountAuditError("Native row has no matching event ordinal: %d" % source)
            if source > source_record:
                break
            result.append(self.next_row)
            self.advance()
        return result


class Totals:
    def __init__(self):
        self.tracks = self.events = self.hits = 0
        self.layers = [0] * len(GROUPS)
        self.bins = [[0] * 68 for _ in GROUPS]

    def add(self, accepted, eligible):
        self.tracks += len(accepted)
        self.events += bool(accepted)
        for trackid, group, time_bin, row in eligible:
            if trackid in accepted:
                self.hits += 1
                self.layers[group] += 1
                self.bins[group][time_bin] += 1

    def snapshot(self):
        return dict(tracks=self.tracks, events=self.events, hits=self.hits,
                    layers=list(self.layers), bins=[list(b) for b in self.bins])


def audit(hits_tsv, tracks_tsv, events_tsv, output_dir, source_records=SOURCE_RECORDS,
          *, verify_reference=True, windows=None, progress=None, expected_run=RUN):
    """Stream the three native exports and return the complete count report.

    Historical standalone defaults retain the completed-study prefix windows.
    Controllers pass the immutable study run, source count and one full window. Missing
    or repeated RUN rows are recorded, and affected fitting rows are excluded.
    A malformed identity is never guessed. Numerical/row accounting failures
    raise after preserving the report; bad metadata alone completes with issues.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    if any((out / name).exists() for name in ("Counts.json", "Counts.csv", "selected_hits.tsv.gz")):
        raise CountAuditError("Count output already exists: " + str(out))
    if type(expected_run) is not int or not 1 <= expected_run <= 2147483647:
        raise CountAuditError("Expected run must be a positive signed 32-bit integer")
    if source_records <= 0:
        raise CountAuditError("Positive source record count required")
    requested_windows = tuple(windows) if windows is not None else tuple(n for n in WINDOWS if n < source_records) + (source_records,)
    if (not requested_windows or sorted(set(requested_windows)) != list(requested_windows)
            or requested_windows[-1] != source_records or requested_windows[0] <= 0):
        raise CountAuditError("Windows must be distinct, increasing, and end at source_records")
    hit_fields = fields(hits_tsv, HIT_REQUIRED)
    track_fields = fields(tracks_tsv, TRACK_REQUIRED)
    event_fields = fields(events_tsv, EVENT_REQUIRED)
    hit_stream = EventRows(hits_tsv, HIT_REQUIRED, "hitrow")
    track_stream = EventRows(tracks_tsv, TRACK_REQUIRED, "kfrow")
    totals = {name: Totals() for name in ("old", "loose", "strict")}
    snapshots, reference_snapshots = {}, {}
    row_counts = Counter()
    rejection_counts = Counter()
    metadata_counts = Counter()
    issue_counts = Counter()
    window_metadata = {}
    selected_track_associations = 0
    maximum_hits_in_event = maximum_tracks_in_event = 0
    seen = 0

    with ExitStack() as stack:
        selected_hits = output_writer(stack, out / "selected_hits.tsv.gz", hit_fields)
        selected_tracks = output_writer(stack, out / "selected_tracks.tsv.gz", track_fields)
        selected_indices = output_writer(stack, out / "selected_hit_indices.tsv.gz",
                                         ["source_record", "hitrow", "hit_id", "trackid", "superlayer", "layer"])
        selected_associated = output_writer(stack, out / "selected_track_associated_hits.tsv.gz", hit_fields + ["fit_eligible"])
        excluded_hits = output_writer(stack, out / "excluded_hits.tsv.gz", ["reason"] + hit_fields)
        excluded_tracks = output_writer(stack, out / "excluded_tracks.tsv.gz", ["reason"] + track_fields)
        invalid_hits = output_writer(stack, out / "invalid_hits.tsv.gz", ["reason"] + hit_fields)
        invalid_tracks = output_writer(stack, out / "invalid_tracks.tsv.gz", ["reason"] + track_fields)
        metadata_issues = output_writer(stack, out / "MetadataIssues.csv", ["reason"] + event_fields, ",")
        accounting = output_writer(stack, out / "AccountingIssues.csv",
                                   ["source_record", "row_kind", "row_id", "reason", "native", "replayed"], ",")

        def issue(source, kind, row_id, reason, native="", replayed=""):
            issue_counts[reason] += 1
            accounting.writerow(dict(source_record=source, row_kind=kind, row_id=row_id,
                                     reason=reason, native=native, replayed=replayed))

        for event in read_rows(events_tsv, EVENT_REQUIRED):
            source = integer(event["source_record"])
            if source != seen or source >= source_records:
                raise CountAuditError("Unexpected event ordinal %d; expected %d within %d records" % (source, seen, source_records))
            hits = hit_stream.take(source)
            track_rows = track_stream.take(source)
            maximum_hits_in_event = max(maximum_hits_in_event, len(hits))
            maximum_tracks_in_event = max(maximum_tracks_in_event, len(track_rows))
            row_counts["hits"] += len(hits)
            row_counts["tracks"] += len(track_rows)
            for label, observed, field in (("HIT", len(hits), "hit_rows"), ("KF_TRACK", len(track_rows), "kftrack_rows")):
                if integer(event[field]) != observed:
                    issue(source, "event", "", label + "_ROW_COUNT_MISMATCH", event[field], observed)

            run_rows = integer(event["RUN_rows"])
            run_value = number(event["run"])
            metadata_reason = ("MISSING_RUN_ROW" if run_rows == 0 else "REPEATED_RUN_ROWS" if run_rows != 1 else
                               "INVALID_RUN_NUMBER" if not finite(run_value) or not run_value.is_integer() else
                               "OTHER_RUN" if int(run_value) != expected_run else "")
            metadata_ok = not metadata_reason
            if metadata_reason:
                metadata_counts[metadata_reason] += 1
                detector_rows = len(hits) + len(track_rows) + sum(integer(event.get(k, "0") or "0") for k in ("adc_rows", "wf_rows"))
                metadata_counts["records_with_detector_rows" if detector_rows else "records_without_detector_rows"] += 1
                metadata_counts["excluded_hit_rows"] += len(hits)
                metadata_counts["excluded_track_rows"] += len(track_rows)
                metadata_issues.writerow(dict(event, reason=metadata_reason))

            tracks = {}
            for row in track_rows:
                trackid = integer(row["id"])
                if trackid in tracks:
                    raise CountAuditError("Ambiguous KF track ID %d in source record %d" % (trackid, source))
                adc, n_hits = number(row["sum_adc"]), number(row["n_hits"])
                bad = [name for name in ("sum_adc", "n_hits", "chi2", "sum_residuals")
                       if name in row and not finite(number(row[name]))]
                if bad:
                    invalid_tracks.writerow(dict(row, reason="NONFINITE_OR_UNPARSEABLE_" + ";".join(bad)))
                    row_counts["invalid_tracks"] += 1
                if metadata_ok and "run" in row and number(row["run"]) != run_value:
                    issue(source, "track", row["kfrow"], "ROW_RUN_DIFFERS_FROM_EVENT", row.get("run", ""), event["run"])
                tracks[trackid] = dict(row=row, adc=adc, n_hits=n_hits, coverage=0, associated=0,
                                       linked_sum=0.0, nonfinite_adc=0, every_gt500=True)

            eligible, hit_reasons = [], {}
            for row in hits:
                hitrow, trackid = integer(row["hitrow"]), integer(row["trackid"])
                track = tracks.get(trackid) if trackid > 0 else None
                values = {name: number(row[name]) for name in ("adc", "time", "doca", "residual", "distance")}
                bad = [name for name, value in values.items() if not finite(value)]
                if bad:
                    invalid_hits.writerow(dict(row, reason="NONFINITE_OR_UNPARSEABLE_" + ";".join(bad)))
                    row_counts["invalid_hits"] += 1
                if track is not None:
                    track["associated"] += 1
                    if finite(values["adc"]):
                        track["linked_sum"] += values["adc"]
                        track["every_gt500"] &= values["adc"] > HIT_ADC
                    else:
                        track["nonfinite_adc"] += 1
                        track["every_gt500"] = False
                reason = []
                if not metadata_ok:
                    reason.append(metadata_reason)
                if trackid <= 0:
                    reason.append("NO_POSITIVE_TRACK_ASSOCIATION")
                elif track is None:
                    reason.append("NO_MATCHING_NATIVE_KF_TRACK")
                if bad:
                    reason.append("NONFINITE_OR_UNPARSEABLE_" + ";".join(bad))
                group = (integer(row["superlayer"]), integer(row["layer"]))
                if group not in GROUP_INDEX:
                    reason.append("UNKNOWN_SL_LAYER")
                if finite(values["doca"]) and finite(values["residual"]):
                    derived = values["doca"] - values["residual"]
                    if not math.isfinite(derived):
                        reason.append("NONFINITE_DOCA_MINUS_RESIDUAL")
                    elif finite(values["distance"]) and not math.isclose(derived, values["distance"], rel_tol=1e-12, abs_tol=1e-12):
                        reason.append("EXPORTED_DISTANCE_MISMATCH")
                        issue(source, "hit", hitrow, "EXPORTED_DISTANCE_MISMATCH", row["distance"], derived)
                if finite(values["residual"]) and values["residual"] == 0:
                    reason.append("EXACT_ZERO_RESIDUAL")
                if finite(values["time"]) and not 0 <= values["time"] < 340:
                    reason.append("TIME_OUTSIDE_0_TO_340_NS")
                # This historical >=500 condition is needed for exact replay of
                # the two old references. Primary tracks additionally require
                # EVERY associated ADC >500, including unplotted extra hits.
                if finite(values["adc"]) and values["adc"] < HIT_ADC:
                    reason.append("HIT_ADC_BELOW_500")
                if metadata_ok and number(row["run"]) != run_value:
                    issue(source, "hit", hitrow, "ROW_RUN_DIFFERS_FROM_EVENT", row["run"], event["run"])
                if reason:
                    hit_reasons[hitrow] = ";".join(reason)
                else:
                    group_index = GROUP_INDEX[group]
                    track["coverage"] |= 1 << group_index
                    eligible.append((trackid, group_index, int(values["time"] // 5), row))

            usable = set()
            rejected_tracks = {}
            for trackid, track in tracks.items():
                row = track["row"]
                if not finite(track["n_hits"]) or track["n_hits"] != track["associated"]:
                    issue(source, "track", trackid, "NATIVE_NHITS_VS_LINKED_ROWS", row["n_hits"], track["associated"])
                if finite(track["adc"]) and track["nonfinite_adc"] == 0 and not math.isclose(track["adc"], track["linked_sum"], rel_tol=1e-12, abs_tol=1e-6):
                    issue(source, "track", trackid, "NATIVE_SUM_ADC_VS_LINKED_HITS", row["sum_adc"], track["linked_sum"])
                if metadata_ok and trackid > 0 and track["coverage"] == 255 and finite(track["adc"]):
                    usable.add(trackid)
                reason = []
                if not metadata_ok:
                    reason.append(metadata_reason)
                if trackid <= 0:
                    reason.append("NO_POSITIVE_TRACK_ID")
                if track["coverage"] != 255:
                    reason.append("NOT_ALL_EIGHT_LAYERS_AFTER_HIT_CUTS")
                if not finite(track["adc"]):
                    reason.append("NONFINITE_OR_UNPARSEABLE_SUM_ADC")
                elif track["adc"] < TOTAL_ADC:
                    reason.append("TOTAL_ADC_BELOW_12500")
                if not track["every_gt500"]:
                    reason.append("NOT_EVERY_ASSOCIATED_HIT_ADC_GT500")
                if reason:
                    rejected_tracks[trackid] = ";".join(reason)
            accepted = {
                "old": {t for t in usable if tracks[t]["adc"] >= 9500},
                "loose": {t for t in usable if tracks[t]["adc"] >= 12000},
                "strict": {t for t in usable if tracks[t]["adc"] >= TOTAL_ADC and tracks[t]["every_gt500"]},
            }
            for name in totals:
                totals[name].add(accepted[name], eligible)
            chosen = accepted["strict"]
            for trackid, track in tracks.items():
                if trackid in chosen:
                    selected_tracks.writerow(track["row"])
                    row_counts["selected_tracks"] += 1
                    selected_track_associations += track["associated"]
                else:
                    reason = rejected_tracks[trackid]
                    excluded_tracks.writerow(dict(track["row"], reason=reason))
                    rejection_counts[("track", reason)] += 1
                    row_counts["excluded_tracks"] += 1
            eligible_ids = {integer(row["hitrow"]) for trackid, group, time_bin, row in eligible}
            for row in hits:
                hitrow, trackid = integer(row["hitrow"]), integer(row["trackid"])
                selected = trackid in chosen and hitrow in eligible_ids
                if trackid in chosen:
                    selected_associated.writerow(dict(row, fit_eligible="true" if selected else "false"))
                    row_counts["selected_associated_hits"] += 1
                if selected:
                    selected_hits.writerow(row)
                    selected_indices.writerow(row)
                    row_counts["selected_hits"] += 1
                else:
                    reason = hit_reasons.get(hitrow) or rejected_tracks[trackid]
                    excluded_hits.writerow(dict(row, reason=reason))
                    rejection_counts[("hit", reason)] += 1
                    row_counts["excluded_hits"] += 1

            seen += 1
            if seen in requested_windows:
                snapshots[seen] = totals["strict"].snapshot()
                window_metadata[seen] = dict(metadata_counts)
            for name, prefix, rule, expected in REFERENCE_CHECKS:
                if seen == prefix:
                    reference_snapshots[name] = totals[rule].snapshot()
            if seen % 10000 == 0 or seen == source_records:
                message = "COUNT %d / %d original records; strict selected tracks %d; hits %d" % (seen, source_records, totals["strict"].tracks, totals["strict"].hits)
                if progress is None:
                    print(message, flush=True)
                else:
                    progress(message)

        if seen != source_records or hit_stream.next_row is not None or track_stream.next_row is not None:
            raise CountAuditError("Export does not cover exactly the requested event window")

    fatal_failures = []
    reference_checks = []
    for name, prefix, rule, expected in REFERENCE_CHECKS:
        required = verify_reference and source_records >= prefix
        observed = ({k: reference_snapshots[name][k] for k in expected} if name in reference_snapshots else None)
        passed = observed == expected if required else None
        reference_checks.append(dict(name=name, source_records=prefix, required=required, expected=expected, observed=observed, passed=passed))
        if required and not passed:
            fatal_failures.append(name + "_REFERENCE_COUNTS_MISMATCH")
    if issue_counts:
        fatal_failures.append("NATIVE_ROW_OR_ASSOCIATION_ACCOUNTING_FAILURE")
    for kind in ("hits", "tracks"):
        if row_counts["selected_" + kind] + row_counts["excluded_" + kind] != row_counts[kind]:
            fatal_failures.append(kind.upper() + "_SELECTION_ACCOUNTING_MISMATCH")
    if row_counts["selected_associated_hits"] != selected_track_associations:
        fatal_failures.append("SELECTED_ASSOCIATED_HIT_ACCOUNTING_MISMATCH")
    if row_counts["selected_hits"] != totals["strict"].hits or row_counts["selected_tracks"] != totals["strict"].tracks:
        fatal_failures.append("PREFIX_VS_ROW_COUNT_MISMATCH")

    counts, per_layer, time_bins, comparison = [], [], [], []
    for prefix in requested_windows:
        total = snapshots[prefix]
        label = "ALL" if prefix == source_records else "%dk" % (prefix // 1000) if prefix % 1000 == 0 else str(prefix)
        counts.append(dict(sample=label, source_records=prefix, selected_events=total["events"],
                           selected_tracks=total["tracks"], selected_hits=total["hits"],
                           total_ADC_min=TOTAL_ADC, every_associated_hit_ADC_gt=HIT_ADC,
                           excluded_bad_metadata_hit_rows=window_metadata[prefix].get("excluded_hit_rows", 0),
                           excluded_bad_metadata_track_rows=window_metadata[prefix].get("excluded_track_rows", 0)))
        for index, (sl, layer) in enumerate(GROUPS):
            group = "SL%d_L%d" % (sl, layer)
            bins = total["bins"][index]
            per_layer.append(dict(sample=label, source_records=prefix, group=group, selected_hits=total["layers"][index],
                                  nonempty_5ns_bins=sum(n > 0 for n in bins), empty_5ns_bins=sum(n == 0 for n in bins),
                                  bins_with_1_to_10_hits=sum(0 < n <= 10 for n in bins), hits_t_ge300ns=sum(bins[60:])))
            time_bins.extend(dict(sample=label, source_records=prefix, group=group, low_ns=5*b, high_ns=5*(b+1), hits=n)
                             for b, n in enumerate(bins))
        for name, base_prefix, rule, expected in REFERENCE_CHECKS:
            baseline = reference_snapshots.get(name)
            if baseline is None:
                continue
            for metric in ("tracks", "events", "hits"):
                comparison.append(dict(sample=label, source_records=prefix, reference=name, metric=metric,
                                       baseline=baseline[metric], current=total[metric], change=total[metric]-baseline[metric],
                                       percent_change=100.0*(total[metric]-baseline[metric])/baseline[metric] if baseline[metric] else ""))
    write_table(out / "Counts.csv", counts, list(counts[0]))
    write_table(out / "PerLayer.csv", per_layer, list(per_layer[0]))
    write_table(out / "TimeBins_5ns.csv", time_bins, list(time_bins[0]))
    write_table(out / "Comparison.csv", comparison,
                ["sample", "source_records", "reference", "metric", "baseline", "current", "change", "percent_change"])
    write_table(out / "Rejections.csv", [dict(kind=kind, reason=reason, rows=n) for (kind, reason), n in sorted(rejection_counts.items())],
                ["kind", "reason", "rows"])
    selection = dict(total_track_adc_min=TOTAL_ADC, total_track_adc_comparison=">=", total_track_adc_field="AHDC::kftrack.sum_adc",
                     every_associated_hit_adc_threshold=HIT_ADC, every_associated_hit_adc_comparison=">", hit_adc_field="AHDC::hits.adc (calibrated)",
                     check_all_associated_hits_before_plotted_hit_cuts=True, all_eight_distinct_layers_after_hit_cuts=True,
                     time_low_ns=0, time_high_exclusive_ns=340, residual_exact_zero_excluded=True, distance="doca - residual",
                     require_exactly_one_hit_per_layer=False, new_chi2_or_dEdx_cut=False,
                     invalid_and_nonfinite_rows_retained=True, nonfinite_replacements=0,
                     old_reference_used_hit_adc_comparison=">=500 (references only)", raw_ADC_threshold_adopted=False)
    write_json(out / "Selection.json", selection)
    warnings = ["RUN_METADATA_ISSUES_RETAINED"] if metadata_counts else []
    report = dict(status="COUNT_FAILED" if fatal_failures else "COUNT_COMPLETE_WITH_ISSUES" if warnings else "COUNT_COMPLETE",
                  complete=True, accounting_pass=not fatal_failures, failures=fatal_failures, fatal_failures=fatal_failures, warnings=warnings,
                  source_records=seen, expected_run=expected_run, windows=counts, selection=selection,
                  reference_checks=reference_checks, row_counts=dict(row_counts), association_issue_counts=dict(issue_counts),
                  native_metadata_failures=dict(metadata_counts), metadata_rule=f"Only an unambiguous RUN row for run{expected_run} permits the event's fitting rows. Other rows are retained with exclusion reasons; metadata-only records remain counted as source records.",
                  memory_scope=dict(streaming=True, maximum_hit_rows_in_one_event=maximum_hits_in_event, maximum_track_rows_in_one_event=maximum_tracks_in_event),
                  no_native_fits=True, no_reconstruction=True, no_calibration_write=True, no_wire_skim=True,
                  interpretation="These are actual selected counts from existing cooked data. An increase is not a test of statistical significance, fit quality, or the yield after reconstructing a wire skim.")
    write_json(out / "Checks.json", dict(complete=True, accounting_pass=not fatal_failures, fatal_failures=fatal_failures,
                                        reference_checks=reference_checks, native_metadata_failures=dict(metadata_counts),
                                        retained_nonfinite_values=True, nonfinite_replacements=0))
    write_json(out / "Counts.json", report)
    if fatal_failures:
        raise CountAuditError("; ".join(fatal_failures) + "; evidence retained in " + str(out))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hits", required=True)
    parser.add_argument("--tracks", required=True)
    parser.add_argument("--events", required=True, help="Native Events.tsv.gz export")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        report = audit(args.hits, args.tracks, args.events, args.out)
    except Exception as error:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        write_json(out / "FAILED.json", dict(status="FAILED", exception=type(error).__name__, message=str(error), partial_evidence_retained=True))
        raise
    print(report["status"] + ": " + str(report["source_records"]) + " original source records; no fit, wire skim or recook.")


if __name__ == "__main__":
    main()


