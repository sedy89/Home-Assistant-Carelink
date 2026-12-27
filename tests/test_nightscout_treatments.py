"""Nightscout uploads cover manual boluses and other CareLink treatments."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    module.__path__ = []
    return module


_module("httpx")

from custom_components.carelink.nightscout_uploader import (  # noqa: E402
    NightscoutUploader,
)

ZONE = ZoneInfo("Europe/Berlin")


def _uploader():
    return NightscoutUploader("https://nightscout.example", "secret")


def _insulin(
    timestamp,
    amount,
    activation="MANUAL",
    *,
    completed=True,
    bolus_type="FAST",
    extended=None,
    duration=None,
):
    values = {
        "insulinType": "UNKNOWN",
        "programmedFastAmount": str(amount),
        "deliveredFastAmount": str(amount),
        "activationType": activation,
        "completed": completed,
        "bolusType": bolus_type,
    }
    if extended is not None:
        values["deliveredExtendedAmount"] = str(extended)
        values["programmedExtendedAmount"] = str(extended)
    if duration is not None:
        values["programmedDuration"] = duration
        values["effectiveDuration"] = duration
    return {
        "type": "INSULIN",
        "timestamp": timestamp,
        "data": {"dataValues": values},
    }


def _meal(timestamp, carbs):
    return {
        "type": "MEAL",
        "timestamp": timestamp,
        "data": {"dataValues": {"amount": carbs}},
    }


def _calibration(timestamp, value, success=True):
    return {
        "type": "CALIBRATION",
        "timestamp": timestamp,
        "data": {"dataValues": {"value": value, "calibrationSuccess": success}},
    }


def _additional(markers):
    return _uploader()._NightscoutUploader__getAdditionalTreatments(markers, ZONE)


def _meals(markers):
    return _uploader()._NightscoutUploader__getBolus(markers, ZONE)


def _auto(markers):
    return _uploader()._NightscoutUploader__getAutoBolus(markers, ZONE)


class _Response:
    status_code = 200


def _recording_uploader():
    posts = []
    uploader = NightscoutUploader("https://nightscout.example", "secret")

    async def post_async(url, headers, data=None, params=None):
        posts.append({"url": url, "body": json.loads(data)})
        return _Response()

    uploader.post_async = post_async
    return uploader, posts


def test_recommended_meal_bolus_keeps_the_existing_meal_shape():
    stamp = "2026-12-24T18:33:16"
    entries = _meals([_meal(stamp, 12.0), _insulin(stamp, "1.05", "RECOMMENDED")])

    assert len(entries) == 1
    assert entries[0]["eventType"] == "Meal"
    assert entries[0]["carbs"] == 12.0
    assert entries[0]["insulin"] == "1.05"
    assert "identifier" not in entries[0]
    paired = [_meal(stamp, 12.0), _insulin(stamp, "1.05", "RECOMMENDED")]
    assert _additional(paired) == []


def test_manual_bolus_is_uploaded_as_a_correction():
    stamp = "2026-12-27T21:54:15"
    entries = _additional([_insulin(stamp, "0.1")])

    assert len(entries) == 1
    entry = entries[0]
    assert entry["eventType"] == "Correction Bolus"
    assert entry["insulin"] == 0.1
    assert entry["enteredBy"] == "Home Assistant Carelink"
    assert entry["identifier"] == f"carelink:bolus:{stamp}:0.1"
    assert "carbs" not in entry
    assert _meals([_insulin(stamp, "0.1")]) == []


def test_recommended_bolus_without_a_meal_is_uploaded():
    stamp = "2026-12-24T06:21:43"
    entries = _additional([_insulin(stamp, "0.75", "RECOMMENDED")])

    assert len(entries) == 1
    assert entries[0]["eventType"] == "Correction Bolus"
    assert entries[0]["insulin"] == 0.75
    assert _meals([_insulin(stamp, "0.75", "RECOMMENDED")]) == []


def test_manual_bolus_with_matching_meal_keeps_carbs():
    stamp = "2026-12-27T12:00:00"
    entries = _additional([_meal(stamp, 20), _insulin(stamp, "1.5")])

    assert len(entries) == 1
    assert entries[0]["eventType"] == "Meal"
    assert entries[0]["carbs"] == 20
    assert entries[0]["insulin"] == 1.5


def test_unpaired_meal_is_a_carb_correction():
    stamp = "2026-12-27T12:05:00"
    entries = _additional([_meal(stamp, 15)])

    assert len(entries) == 1
    assert entries[0]["eventType"] == "Carb Correction"
    assert entries[0]["carbs"] == 15
    assert "insulin" not in entries[0]


def test_square_bolus_is_a_combo_bolus():
    stamp = "2026-12-27T13:00:00"
    entries = _additional(
        [_insulin(stamp, "0.0", bolus_type="SQUARE", extended="1.2", duration=30)]
    )

    assert len(entries) == 1
    assert entries[0]["eventType"] == "Combo Bolus"
    assert entries[0]["insulin"] == 1.2
    assert entries[0]["duration"] == 30


def test_incomplete_and_zero_boluses_are_skipped():
    markers = [
        _insulin("2026-12-25T12:00:21", "0.0", completed=False),
        _insulin("2026-12-25T12:10:00", "0.0"),
        _meal("2026-12-25T12:20:00", 0),
        _insulin("2026-12-25T12:30:00", "0.4", "AUTOCORRECTION", completed=False),
        _insulin("2026-12-25T12:40:00", "0.0", "AUTOCORRECTION"),
    ]

    assert _additional(markers) == []
    assert _auto(markers) == []


def test_completed_manual_bolus_after_an_incomplete_marker_is_uploaded():
    stamp = "2026-12-25T12:00:21"
    entries = _additional([_insulin(stamp, "0.6")])

    assert len(entries) == 1
    assert entries[0]["insulin"] == 0.6


def test_successful_calibration_is_a_bg_check():
    stamp = "2026-12-27T08:00:00"
    entries = _additional(
        [
            _calibration(stamp, 112),
            _calibration("2026-12-27T08:05:00", 140, success=False),
        ]
    )

    assert len(entries) == 1
    assert entries[0]["eventType"] == "BG Check"
    assert entries[0]["glucose"] == 112
    assert entries[0]["glucoseType"] == "Finger"


def test_autocorrection_stays_on_the_existing_correction_path():
    stamp = "2026-12-27T09:00:00"
    marker = _insulin(stamp, "0.3", "AUTOCORRECTION")

    auto = _auto([marker])
    assert len(auto) == 1
    assert auto[0]["eventType"] == "Correction Bolus"
    assert auto[0]["insulin"] == "0.3"
    assert "identifier" not in auto[0]
    assert _additional([marker]) == []


def test_additional_treatments_are_not_backfilled_from_carelink_history():
    async def scenario():
        uploader, posts = _recording_uploader()
        historical = "2026-12-25T10:23:52"
        future = "2026-12-28T12:00:00"
        uploader._future_cutoff_ms = int(
            datetime(2026, 12, 27, tzinfo=timezone.utc).timestamp() * 1000
        )
        payload = {
            "markers": [
                _insulin(historical, "1.0"),
                _insulin(future, "0.4"),
                _meal("2026-12-24T18:33:16", 12.0),
                _insulin("2026-12-24T18:33:16", "1.05", "RECOMMENDED"),
            ]
        }

        await uploader.send_recent_data(payload, ZONE)
        treatments = [
            item["body"] for item in posts if item["url"].endswith("/treatments")
        ]
        manuals = [
            item
            for item in treatments
            if item.get("identifier", "").startswith("carelink:bolus:")
        ]
        meals = [item for item in treatments if item.get("eventType") == "Meal"]

        assert [item["insulin"] for item in manuals] == [0.4]
        assert len(meals) == 1
        assert meals[0]["insulin"] == "1.05"
        assert meals[0]["carbs"] == 12.0

        posts.clear()
        await uploader.send_recent_data(payload, ZONE)
        treatments = [
            item["body"] for item in posts if item["url"].endswith("/treatments")
        ]
        manuals = [
            item
            for item in treatments
            if item.get("identifier", "").startswith("carelink:bolus:")
        ]
        assert [item["identifier"] for item in manuals] == [
            f"carelink:bolus:{future}:0.4"
        ]

    asyncio.run(scenario())


def test_future_cutoff_survives_a_new_uploader_instance(tmp_path):
    async def scenario():
        path = str(tmp_path)
        first = NightscoutUploader(
            "https://nightscout.example",
            "secret",
            config_path=path,
            entry_id="entry",
        )
        first._ensure_future_cutoff()
        cutoff = first._future_cutoff_ms

        second = NightscoutUploader(
            "https://nightscout.example",
            "secret",
            config_path=path,
            entry_id="entry",
        )
        second._ensure_future_cutoff()
        assert second._future_cutoff_ms == cutoff

    asyncio.run(scenario())
