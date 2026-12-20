"""Compact 6-hour glucose history for Home Assistant chart attributes.

Points are ``[epoch_ms, value]`` pairs. CareLink ``sgs`` stay the source of
truth. Phone readings fill live gaps and are dropped once a CareLink point
covers the same slot.
"""
from __future__ import annotations

from datetime import datetime, timezone

# CareLink reports sensor glucose in mg/dL and derives mmol/L with this factor.
MGDL_TO_MMOL = 0.0555
GLUCOSE_HISTORY_HOURS = 6
GLUCOSE_HISTORY_WINDOW_MS = GLUCOSE_HISTORY_HOURS * 60 * 60 * 1000
# A phone point is already represented when a CareLink point sits this close.
GLUCOSE_HISTORY_COVER_MS = 180 * 1000
# Six hours of 5-minute pump readings is about 72 points. Keep a little room
# for live phone points while staying well under Home Assistant's 16 KB limit.
GLUCOSE_HISTORY_MAX_POINTS = 120


def epoch_ms(moment: datetime) -> int:
    """UTC epoch milliseconds for a datetime."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def mgdl_to_mmol(mgdl: int | float) -> float:
    """Convert mg/dL to mmol/L rounded to 1 decimal, matching chart history."""
    return float(round(float(mgdl) * MGDL_TO_MMOL, 1))


def positive_mgdl(value) -> int | None:
    """Return a positive integer mg/dL, or None when the reading is unusable."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    mgdl = int(round(number))
    if mgdl <= 0:
        return None
    return mgdl


def prune_points(
    points: list[tuple[int, int]], now_ms: int, window_ms: int = GLUCOSE_HISTORY_WINDOW_MS
) -> list[tuple[int, int]]:
    """Keep points inside the rolling window, oldest first, unique timestamps."""
    cutoff = now_ms - window_ms
    by_ts: dict[int, int] = {}
    for stamp, value in points:
        try:
            ts_ms = int(stamp)
            mgdl = int(value)
        except (TypeError, ValueError):
            continue
        if ts_ms < cutoff or mgdl <= 0:
            continue
        by_ts[ts_ms] = mgdl
    return [(ts_ms, by_ts[ts_ms]) for ts_ms in sorted(by_ts)]


def merge_points(
    existing: list[tuple[int, int]], incoming: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Merge incoming points onto a buffer. Later values win for the same timestamp."""
    by_ts = {int(stamp): int(value) for stamp, value in existing}
    for stamp, value in incoming:
        by_ts[int(stamp)] = int(value)
    return [(ts_ms, by_ts[ts_ms]) for ts_ms in sorted(by_ts)]


def extract_carelink_sgs(sgs, epoch_ms_for_timestamp) -> list[tuple[int, int]]:
    """Return valid CareLink ``sgs`` points as ``(epoch_ms, mgdl)`` pairs."""
    if not isinstance(sgs, list):
        return []
    points: list[tuple[int, int]] = []
    for sg in sgs:
        if not isinstance(sg, dict):
            continue
        ts_ms = epoch_ms_for_timestamp(sg.get("timestamp"))
        if ts_ms is None:
            continue
        mgdl = positive_mgdl(sg.get("sg"))
        if mgdl is None:
            continue
        points.append((int(ts_ms), mgdl))
    return points


def _covered_by_carelink(phone_ms: int, carelink_times: list[int]) -> bool:
    for carelink_ms in carelink_times:
        if abs(phone_ms - carelink_ms) <= GLUCOSE_HISTORY_COVER_MS:
            return True
    return False


def merge_glucose_history(
    carelink_points: list[tuple[int, int]],
    phone_points: list[tuple[int, int]],
    now_ms: int,
) -> list[list[int]]:
    """Merge CareLink history with uncovered phone points.

    All CareLink points in the window are kept. A phone point is kept when it
    is strictly newer than CareLink's newest ``sg``, or when no CareLink point
    sits within ±180 seconds of it. Duplicate timestamps keep the CareLink
    value. The result is sorted oldest to newest and capped for attribute size.
    """
    carelink = prune_points(carelink_points, now_ms)
    phone = prune_points(phone_points, now_ms)
    newest_carelink = carelink[-1][0] if carelink else None
    carelink_times = [stamp for stamp, _value in carelink]
    merged: dict[int, int] = {stamp: value for stamp, value in carelink}

    for stamp, value in phone:
        if stamp in merged:
            continue
        newer_than_carelink = newest_carelink is None or stamp > newest_carelink
        if newer_than_carelink or not _covered_by_carelink(stamp, carelink_times):
            merged[stamp] = value

    history = [[stamp, merged[stamp]] for stamp in sorted(merged)]
    if len(history) > GLUCOSE_HISTORY_MAX_POINTS:
        history = history[-GLUCOSE_HISTORY_MAX_POINTS:]
    return history


def history_as_mmol(history_mgdl: list[list[int]]) -> list[list[int | float]]:
    """Convert an mg/dL history list to mmol/L rounded to 1 decimal."""
    converted: list[list[int | float]] = []
    for stamp, mgdl in history_mgdl:
        converted.append([int(stamp), mgdl_to_mmol(mgdl)])
    return converted
