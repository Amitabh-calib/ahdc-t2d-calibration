"""Operational helpers for the baseline-only diagnostic packages.

No reconstruction, selection or calibration coefficients are changed here.
The cutoff remains an ordinary native CCDB timestamp in the declared zone.
Only UTC arithmetic is used when selecting a future, unambiguous wall time.
"""
from datetime import datetime, timedelta, timezone
import os
from zoneinfo import ZoneInfo


def valid_instants(wall, zone):
    """Return all UTC instants represented by a naive local wall time."""
    if wall.tzinfo is not None:
        raise ValueError("Expected a naive local wall time")
    zone = ZoneInfo(zone) if isinstance(zone, str) else zone
    values = set()
    for fold in (0, 1):
        instant = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None) == wall:
            values.add(instant)
    return values


def safe_future_cutoff(zone, now_utc=None, margin_seconds=120):
    """Choose a native-readable cutoff after assignment, without a DST fold.

    Advancing the *query cutoff* does not wait or change assignment times.
    Every candidate is still subjected to official and native table readback.
    """
    if type(margin_seconds) is not int or margin_seconds < 1:
        raise ValueError("A positive whole-second cutoff margin is required")
    moment = datetime.now(timezone.utc) if now_utc is None else now_utc
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("An aware assignment-completion instant is required")
    zone = ZoneInfo(zone) if isinstance(zone, str) else zone
    candidate = moment.astimezone(timezone.utc) + timedelta(seconds=margin_seconds)
    if candidate.microsecond:
        candidate = candidate.replace(microsecond=0) + timedelta(seconds=1)
    # The configured production timezone is America/New_York. The bounded
    # general check also handles larger historical offset transitions.
    for _ in range(2881):
        local = candidate.astimezone(zone).replace(microsecond=0)
        instants = valid_instants(local.replace(tzinfo=None), zone)
        if len(instants) == 1 and next(iter(instants)) > moment.astimezone(timezone.utc):
            return local
        candidate += timedelta(minutes=1)
    raise RuntimeError("No unique future calibration cutoff found in 48 hours")


def inherited_fds(extra=None):
    """Keep resource leases and the shared producer lock held by descendants."""
    values = []
    for name in ("T2D_DIAGNOSTIC_RESOURCE_FDS", "T2D_DIAGNOSTIC_BASELINE_LOCK_FD"):
        raw = os.environ.get(name, "")
        if raw:
            for token in raw.split(","):
                if not token.isdigit() or int(token) < 3:
                    raise RuntimeError("Invalid inherited descriptor in " + name)
                values.append(int(token))
    if extra is not None:
        values.append(int(extra))
    result = tuple(sorted(set(values)))
    for descriptor in result:
        os.fstat(descriptor)
    return result
