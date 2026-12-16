"""Nightscout device status sends active insulin as pump.iob."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone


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


def _status(payload):
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    records = uploader._NightscoutUploader__getDeviceStatus(payload)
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
