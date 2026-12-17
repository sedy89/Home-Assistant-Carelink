"""Nightscout device status sends active insulin as pump.iob."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    module.__path__ = []
    return module


_module("httpx")

from custom_components.carelink.const import CARELINK_CODE_MAP  # noqa: E402
from custom_components.carelink.nightscout_uploader import (  # noqa: E402
    NightscoutUploader,
)


def _status(payload, local_tz=None):
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    records = uploader._NightscoutUploader__getDeviceStatus(payload, local_tz)
    assert len(records) == 1
    return records[0]


def _assert_utc_iso(value):
    assert isinstance(value, str)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0)
    return parsed


def test_carelink_device_status_uses_native_iob_and_reservoir():
    record = _status(
        {
            "medicalDeviceInformation": {"modelNumber": "780G"},
            "conduitBatteryStatus": "normal",
            "conduitBatteryLevel": 90,
            "activeInsulin": {
                "amount": 1.25,
                "datetime": "2026-06-01T11:50:00Z",
            },
            "reservoirRemainingUnits": 85.5,
            "systemStatusMessage": "OK",
            "pumpSuspended": False,
            "lastSG": {"timestamp": "2026-06-01T11:55:00Z"},
            "lastMedicalDeviceDataUpdateServerTime": 1780311600000,
        }
    )

    assert record["device"] == "780G"
    assert record["pump"]["iob"] == {"bolusiob": 1.25}
    assert record["pump"]["reservoir"] == 85.5
    assert record["pump"]["battery"] == {"status": "normal", "voltage": 90}
    assert record["pump"]["status"] == {"status": "OK", "suspended": False}
    assert _assert_utc_iso(record["created_at"]) == datetime(
        2026, 6, 1, 11, 50, tzinfo=timezone.utc
    )


def test_phone_fallback_device_status_sends_iob_without_reservoir():
    record = _status(
        {
            "activeInsulin": {
                "amount": "0,80",
                "datetime": "2026-06-01T10:15:00+00:00",
            },
            "data_source": "phone_fallback",
        }
    )

    assert record["device"] == "CareLink"
    assert record["pump"]["iob"] == {"bolusiob": 0.8}
    assert "reservoir" not in record["pump"]
    assert "battery" not in record["pump"]
    assert "status" not in record["pump"]
    assert _assert_utc_iso(record["created_at"]) == datetime(
        2026, 6, 1, 10, 15, tzinfo=timezone.utc
    )


def test_device_status_without_active_insulin_omits_iob():
    record = _status(
        {
            "medicalDeviceInformation": {"modelNumber": "780G"},
            "reservoirRemainingUnits": 40,
            "activeInsulin": {},
            "lastSG": {"timestamp": "2026-06-01T09:00:00Z"},
        }
    )

    assert "iob" not in record["pump"]
    assert record["pump"]["reservoir"] == 40
    assert _assert_utc_iso(record["created_at"]) == datetime(
        2026, 6, 1, 9, 0, tzinfo=timezone.utc
    )


def test_missing_pump_fields_do_not_raise():
    record = _status({"active_insulin": 2, "last_sg_timestamp": None})

    assert record["pump"]["iob"] == {"bolusiob": 2.0}
    assert "reservoir" not in record["pump"]
    assert _assert_utc_iso(record["created_at"])
    assert _status(None)["device"] == "CareLink"

    invalid = _status(
        {"reservoirRemainingUnits": None, "activeInsulin": {"amount": -1}}
    )
    assert "iob" not in invalid.get("pump", {})
    assert "reservoir" not in invalid.get("pump", {})
    assert _assert_utc_iso(invalid["created_at"])


def test_carelink_local_suffix_is_converted_with_the_pump_timezone():
    berlin = ZoneInfo("Europe/Berlin")
    record = _status(
        {
            "activeInsulin": {
                "amount": 0.30000001192092896,
                "datetime": "2026-12-16T23:52:44.000-00:00",
            },
            "reservoirRemainingUnits": 105.5,
            "lastSG": {"timestamp": "2026-12-16T23:52:44.000-00:00"},
        },
        berlin,
    )

    assert record["pump"]["iob"] == {"bolusiob": 0.3}
    assert record["pump"]["reservoir"] == 105.5
    assert record["created_at"].startswith("2026-12-16T22:52:44")
    assert _assert_utc_iso(record["created_at"]) == datetime(
        2026, 12, 16, 22, 52, 44, tzinfo=timezone.utc
    )


def test_real_offset_and_zulu_timestamps_stay_utc():
    berlin = ZoneInfo("Europe/Berlin")
    offset = _status(
        {"lastSG": {"timestamp": "2026-12-16T23:52:44+01:00"}},
        berlin,
    )
    zulu = _status(
        {"lastSG": {"timestamp": "2026-12-16T22:52:44Z"}},
        berlin,
    )

    assert _assert_utc_iso(offset["created_at"]) == datetime(
        2026, 12, 16, 22, 52, 44, tzinfo=timezone.utc
    )
    assert _assert_utc_iso(zulu["created_at"]) == datetime(
        2026, 12, 16, 22, 52, 44, tzinfo=timezone.utc
    )


def test_alarm_notes_use_the_same_message_ids_as_home_assistant():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    entries = uploader._NightscoutUploader__getMsgEntries(
        [
            {"dateTime": "2026-06-01T12:00:00+00:00", "faultId": 794},
            {"dateTime": "2026-06-01T12:01:00+00:00", "faultId": "831"},
            {"dateTime": "2026-06-01T12:02:00+00:00", "faultId": 816},
            {"dateTime": "2026-06-01T12:03:00+00:00", "faultId": 999},
            {
                "dateTime": "2026-06-01T12:04:00+00:00",
                "faultId": "alert.sg.threshold.low",
                "additionalInfo": {"sg": 180},
            },
            {"dateTime": "2026-06-01T12:05:00+00:00"},
        ],
        ZoneInfo("UTC"),
    )

    assert [entry["notes"] for entry in entries] == [
        "SENSOR_EXPIRED_CHANGE_SENSOR",
        "BG_REQUIRED",
        "HIGH_SG_CHECK_BG",
        "UNKNOWN_999",
        "alert.sg.threshold.low",
        "UNKNOWN",
    ]
    assert entries[4]["glucose"] == 180.0
    assert entries[4]["glucoseType"] == "sensor"
    assert "glucose" not in entries[0]
    assert 999 not in CARELINK_CODE_MAP
