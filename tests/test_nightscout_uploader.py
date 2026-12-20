"""Nightscout device status sends active insulin as pump.iob."""
from __future__ import annotations

import asyncio
import json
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


def _battery(payload):
    record = _status(payload)
    return record.get("pump", {}).get("battery", {})


def test_device_status_battery_percent_uses_pump_level_as_int():
    for level in (100, 75, 1, "75"):
        battery = _battery(
            {
                "pumpBatteryLevelPercent": level,
                "medicalDeviceBatteryLevelPercent": 10,
                "conduitBatteryStatus": "normal",
                "conduitBatteryLevel": 90,
            }
        )
        expected = int(level)
        assert battery["percent"] == expected
        assert isinstance(battery["percent"], int)
        assert battery["status"] == "normal"
        assert battery["voltage"] == 90
        assert "uploaderBattery" not in battery


def test_device_status_battery_percent_falls_back_when_pump_is_zero_or_missing():
    zero = _battery(
        {
            "pumpBatteryLevelPercent": 0,
            "medicalDeviceBatteryLevelPercent": 40,
            "conduitBatteryStatus": "normal",
            "conduitBatteryLevel": 90,
        }
    )
    assert zero["percent"] == 40
    assert isinstance(zero["percent"], int)
    assert zero["status"] == "normal"
    assert zero["voltage"] == 90

    missing = _battery(
        {
            "medicalDeviceBatteryLevelPercent": 55,
            "conduitBatteryStatus": "low",
            "conduitBatteryLevel": 20,
        }
    )
    assert missing["percent"] == 55
    assert isinstance(missing["percent"], int)
    assert missing["status"] == "low"
    assert missing["voltage"] == 20

    blank = _battery({"pumpBatteryLevelPercent": "  ", "medicalDeviceBatteryLevelPercent": 33})
    assert blank["percent"] == 33
    assert isinstance(blank["percent"], int)


def test_device_status_omits_invalid_battery_percent():
    cases = [
        {"pumpBatteryLevelPercent": -1, "medicalDeviceBatteryLevelPercent": 80},
        {"pumpBatteryLevelPercent": 0, "medicalDeviceBatteryLevelPercent": 0},
        {"pumpBatteryLevelPercent": 0, "medicalDeviceBatteryLevelPercent": -1},
        {"pumpBatteryLevelPercent": 0},
        {"medicalDeviceBatteryLevelPercent": -1},
        {"medicalDeviceBatteryLevelPercent": 0},
        {},
        {"pumpBatteryLevelPercent": None, "medicalDeviceBatteryLevelPercent": None},
        {"pumpBatteryLevelPercent": "nope", "medicalDeviceBatteryLevelPercent": 80},
        {"pumpBatteryLevelPercent": 0, "medicalDeviceBatteryLevelPercent": "bad"},
        {"pumpBatteryLevelPercent": 101},
        {"pumpBatteryLevelPercent": 75.5},
        {"medicalDeviceBatteryLevelPercent": "bad"},
    ]
    for payload in cases:
        battery = _battery(
            {
                **payload,
                "conduitBatteryStatus": "normal",
                "conduitBatteryLevel": 50,
            }
        )
        assert "percent" not in battery
        assert battery["status"] == "normal"
        assert battery["voltage"] == 50
        assert "uploaderBattery" not in battery

    assert "battery" not in _status({}).get("pump", {})
    assert "uploaderBattery" not in _status({"pumpBatteryLevelPercent": 80})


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


def test_fallback_sgv_entry_uses_integer_glucose_and_nightscout_directions():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    when = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    entry = uploader.build_fallback_sgv_entry(142, when, "UP", timezone.utc, 4)

    assert entry["device"] == "Home Assistant Carelink"
    assert entry["type"] == "sgv"
    assert entry["sgv"] == 142
    assert isinstance(entry["sgv"], int)
    assert entry["direction"] == "SingleUp"
    assert entry["date"] == int(when.timestamp() * 1000)
    assert isinstance(entry["date"], int)
    assert entry["dateString"] == when.isoformat()
    assert datetime.fromisoformat(entry["dateString"]) == when
    assert entry["delta"] == 4
    assert entry["noise"] == 1

    expected = {
        "NONE": "Flat",
        "UP": "SingleUp",
        "UP_DOUBLE": "DoubleUp",
        "UP_TRIPLE": "TripleUp",
        "DOWN": "SingleDown",
        "DOWN_DOUBLE": "DoubleDown",
        "DOWN_TRIPLE": "TripleDown",
        " up ": "SingleUp",
    }
    for trend, direction in expected.items():
        built = uploader.build_fallback_sgv_entry(120, when, trend, timezone.utc)
        assert built["direction"] == direction
        assert "delta" not in built
    assert uploader.build_fallback_sgv_entry(120, when, None, timezone.utc)["direction"] == "null"
    assert (
        uploader.build_fallback_sgv_entry(120, when, "sideways", timezone.utc)["direction"]
        == "null"
    )
    unknown = uploader.build_fallback_sgv_entry(120, when, "UP", timezone.utc)
    assert "delta" not in unknown
    assert isinstance(unknown["sgv"], int)
    assert isinstance(unknown["date"], int)
    assert isinstance(unknown["noise"], int)


def test_fallback_bolus_is_a_correction_without_carbs():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    when = datetime(2026, 6, 1, 12, 4, tzinfo=timezone.utc)
    entry = uploader.build_fallback_bolus_entry(1.35, when, timezone.utc)

    assert entry["eventType"] == "Correction Bolus"
    assert entry["insulin"] == 1.35
    assert entry["enteredBy"] == "Home Assistant Carelink"
    assert entry["device"] == "Home Assistant Carelink"
    assert entry["created_at"] == when.isoformat()
    assert entry["timestamp"] == int(when.timestamp() * 1000)
    assert entry["notes"] == (
        "Estimated bolus from active insulin increase (phone fallback)"
    )
    assert "carbs" not in entry
    assert all("carb" not in key.lower() for key in entry)


def test_empty_carelink_payload_is_not_uploaded_and_fallback_skips_device_status():
    async def scenario():
        uploader, posts = _recording_uploader()
        await uploader.send_recent_data(None, timezone.utc)
        await uploader.send_recent_data({}, timezone.utc)
        assert posts == []

        when = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        entry = uploader.build_fallback_sgv_entry(154, when, "UP", timezone.utc)
        bolus = uploader.build_fallback_bolus_entry(1.35, when, timezone.utc)
        assert await uploader.send_fallback_reading(entry, bolus) == (True, True)
        assert [item["url"].rsplit("/", 1)[-1] for item in posts] == [
            "entries",
            "treatments",
        ]
        assert posts[0]["body"]["sgv"] == 154
        assert isinstance(posts[0]["body"]["sgv"], int)
        assert posts[1]["body"]["insulin"] == 1.35
        assert "carbs" not in posts[1]["body"]

        await uploader.send_recent_data(
            {
                "activeInsulin": {"amount": 1, "datetime": "2026-06-01T12:00:00Z"},
                "reservoirRemainingUnits": 40,
            },
            timezone.utc,
        )
        assert any(item["url"].endswith("/devicestatus") for item in posts)
        status = next(item["body"] for item in posts if item["url"].endswith("/devicestatus"))
        assert status["pump"]["iob"] == {"bolusiob": 1.0}
        assert status["pump"]["reservoir"] == 40

    asyncio.run(scenario())


def test_fallback_device_status_matches_carelink_iob_format_without_pump_levels():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    when = datetime(2026, 6, 1, 12, 15, tzinfo=timezone.utc)
    berlin = ZoneInfo("Europe/Berlin")

    assert uploader.build_fallback_device_status(None, when, timezone.utc) is None
    assert uploader.build_fallback_device_status(-0.1, when, timezone.utc) is None

    carried = uploader.build_fallback_device_status(
        1.2,
        when,
        timezone.utc,
        battery={"percent": 80, "status": "normal"},
        reservoir=40,
    )
    assert carried["pump"]["battery"] == {"percent": 80, "status": "normal"}
    assert carried["pump"]["reservoir"] == 40
    omitted_zero = uploader.build_fallback_device_status(
        1.2, when, timezone.utc, battery={"percent": 0}, reservoir=None
    )
    assert "battery" not in omitted_zero["pump"]
    assert "reservoir" not in omitted_zero["pump"]

    for amount in (1.2, 0, 0.0, "1,20"):
        record = uploader.build_fallback_device_status(amount, when, timezone.utc)
        reference = uploader._NightscoutUploader__getDeviceStatus(
            {"active_insulin": amount, "last_sg_timestamp": when.isoformat()},
            timezone.utc,
        )[0]
        expected = 1.2 if isinstance(amount, str) else round(float(amount), 2)
        assert record["device"] == "Home Assistant Carelink"
        assert record["created_at"] == reference["created_at"]
        assert record["created_at"] == "2026-06-01T12:15:00.000Z"
        assert record["pump"]["iob"]["bolusiob"] == expected
        assert record["pump"]["iob"]["bolusiob"] == reference["pump"]["iob"]["bolusiob"]
        assert record["pump"]["iob"]["timestamp"] == record["created_at"]
        assert set(record["pump"].keys()) == {"iob"}
        assert "battery" not in record["pump"]
        assert "reservoir" not in record["pump"]

    local = datetime(2026, 6, 1, 14, 15)
    zoned = uploader.build_fallback_device_status(0.5, local, berlin)
    assert zoned["created_at"] == "2026-06-01T12:15:00.000Z"
    assert zoned["pump"]["iob"]["timestamp"] == zoned["created_at"]
    assert "battery" not in zoned["pump"]
    assert "reservoir" not in zoned["pump"]


def test_send_fallback_reading_posts_iob_and_carried_pump_levels():
    async def scenario():
        uploader, posts = _recording_uploader()
        when = datetime(2026, 6, 1, 12, 15, tzinfo=timezone.utc)
        entry = uploader.build_fallback_sgv_entry(150, when, "UP", timezone.utc)
        status = uploader.build_fallback_device_status(
            1.2,
            when,
            timezone.utc,
            battery={"percent": 80, "status": "normal", "voltage": 1.5},
            reservoir=40,
        )
        status["pump"]["status"] = {"status": "OK"}

        assert await uploader.send_fallback_reading(entry, None, status) == (True, True)
        assert [item["url"].rsplit("/", 1)[-1] for item in posts] == [
            "entries",
            "devicestatus",
        ]
        posted = posts[1]["body"]
        assert posted["device"] == "Home Assistant Carelink"
        assert posted["pump"]["iob"] == {
            "bolusiob": 1.2,
            "timestamp": "2026-06-01T12:15:00.000Z",
        }
        assert posted["pump"]["battery"] == {
            "percent": 80,
            "status": "normal",
            "voltage": 1.5,
        }
        assert posted["pump"]["reservoir"] == 40
        assert "status" not in posted["pump"]
        assert status["pump"]["battery"]["percent"] == 80

        posts.clear()
        zero = uploader.build_fallback_device_status(0, when, timezone.utc)
        assert await uploader.send_fallback_reading(entry, None, zero) == (True, True)
        assert posts[1]["body"]["pump"]["iob"]["bolusiob"] == 0.0
        assert "battery" not in posts[1]["body"]["pump"]
        assert "reservoir" not in posts[1]["body"]["pump"]

        posts.clear()
        assert await uploader.send_fallback_reading(entry, None, None) == (True, True)
        assert [item["url"].rsplit("/", 1)[-1] for item in posts] == ["entries"]

        posts.clear()
        assert await uploader.send_fallback_reading(entry, None, {"device": "x"}) == (
            False,
            False,
        )
        assert [item["url"].rsplit("/", 1)[-1] for item in posts] == ["entries"]

        posts.clear()
        bolus = uploader.build_fallback_bolus_entry(0.4, when, timezone.utc)
        status = uploader.build_fallback_device_status(1.4, when, timezone.utc)
        assert await uploader.send_fallback_reading(None, bolus, status) == (True, True)
        assert [item["url"].rsplit("/", 1)[-1] for item in posts] == [
            "devicestatus",
            "treatments",
        ]
        assert posts[0]["body"]["pump"]["iob"]["bolusiob"] == 1.4
        assert posts[1]["body"]["insulin"] == 0.4
        assert all(item["url"].endswith("/entries") is False for item in posts)

        posts.clear()
        assert await uploader.send_fallback_reading(None, None, None) == (True, True)
        assert posts == []

    asyncio.run(scenario())


_NUMERIC_SGV_FIELDS = ("sgv", "date", "delta", "noise", "filtered", "unfiltered", "rssi")


def _assert_numeric_sgv_fields(entry):
    """Nightscout numeric fields are numbers, and delta is never a null string."""
    encoded = json.dumps(entry)
    assert '"delta": "null"' not in encoded
    assert '"delta": null' not in encoded
    for key in _NUMERIC_SGV_FIELDS:
        if key not in entry:
            continue
        value = entry[key]
        assert type(value) in (int, float), key
        if isinstance(value, float):
            assert value == value
            assert value not in (float("inf"), float("-inf"))


def test_fallback_sgv_omits_delta_when_it_cannot_be_calculated():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    when = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    unknown = (
        None,
        "null",
        "NULL",
        " null ",
        "",
        "   ",
        "nope",
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
    )
    for value in unknown:
        entry = uploader.build_fallback_sgv_entry(142, when, "UP", timezone.utc, value)
        assert "delta" not in entry, value
        assert entry["direction"] == "SingleUp"
        assert entry["sgv"] == 142
        _assert_numeric_sgv_fields(entry)


def test_fallback_sgv_delta_stays_a_number_when_it_can_be_calculated():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    when = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    cases = (
        (4, 4.0),
        (0, 0.0),
        (-3, -3.0),
        (2.5, 2.5),
        ("4", 4.0),
        ("  -2.5 ", -2.5),
    )
    for value, expected in cases:
        entry = uploader.build_fallback_sgv_entry(142, when, "DOWN", timezone.utc, value)
        assert entry["delta"] == expected
        assert isinstance(entry["delta"], float)
        assert entry["direction"] == "SingleDown"
        _assert_numeric_sgv_fields(entry)
        posted = json.loads(json.dumps(entry))
        assert posted["delta"] == expected
        assert isinstance(posted["delta"], (int, float))


def _carelink_sg(sg, stamp):
    return {
        "sg": sg,
        "timestamp": stamp,
        "sensorState": "NO_ERROR_MESSAGE",
    }


def test_carelink_sgv_omits_delta_when_sg_is_zero_or_previous_is_missing():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    zone = timezone.utc
    entries = uploader._NightscoutUploader__getSGSEntries(
        [
            _carelink_sg(150, "2026-06-01T12:10:00+00:00"),
            _carelink_sg(0, "2026-06-01T12:05:00+00:00"),
            _carelink_sg("140", "2026-06-01T12:00:00+00:00"),
        ],
        zone,
    )

    assert len(entries) == 3
    # The first sample is compared with the last one. A numeric string cannot
    # be subtracted, which is the same outcome as having no previous reading.
    assert "delta" not in entries[0]
    assert entries[0]["sgv"] == 150.0
    assert isinstance(entries[0]["sgv"], float)
    # sg == 0 cannot produce a delta. The key is omitted, not the string "null".
    assert "delta" not in entries[1]
    assert entries[1]["sgv"] == 0.0
    assert entries[1]["direction"] == "null"
    # The previous sample is 0, so this reading also omits delta.
    assert "delta" not in entries[2]
    assert entries[2]["sgv"] == 140.0
    for entry in entries:
        _assert_numeric_sgv_fields(entry)


def test_carelink_sgv_keeps_a_numeric_delta_when_the_previous_reading_exists():
    uploader = NightscoutUploader("https://nightscout.example", "secret")
    entries = uploader._NightscoutUploader__getSGSEntries(
        [
            _carelink_sg(130, "2026-06-01T12:05:00+00:00"),
            _carelink_sg(120, "2026-06-01T12:00:00+00:00"),
        ],
        timezone.utc,
    )

    assert entries[0]["delta"] == 10
    assert isinstance(entries[0]["delta"], int)
    assert entries[0]["direction"] == "SingleUp"
    assert entries[1]["delta"] == -10
    assert isinstance(entries[1]["delta"], int)
    assert entries[1]["direction"] == "SingleDown"
    for entry in entries:
        _assert_numeric_sgv_fields(entry)

    # One sample is compared with itself, so the existing delta is 0.
    lone = uploader._NightscoutUploader__getSGSEntries(
        [_carelink_sg(125, "2026-06-01T12:00:00+00:00")],
        timezone.utc,
    )
    assert lone[0]["delta"] == 0
    assert isinstance(lone[0]["delta"], int)
    assert lone[0]["direction"] == "Flat"
    _assert_numeric_sgv_fields(lone[0])


def test_uploaded_entries_never_send_a_string_null_delta():
    async def scenario():
        uploader, posts = _recording_uploader()
        when = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        unknown = uploader.build_fallback_sgv_entry(154, when, "UP", timezone.utc, None)
        known = uploader.build_fallback_sgv_entry(160, when, "UP", timezone.utc, 6)
        poisoned = dict(known)
        poisoned["delta"] = "null"
        poisoned["sgv"] = 161

        assert await uploader.send_fallback_reading(unknown) == (True, True)
        assert await uploader.send_fallback_reading(known) == (True, True)
        assert await uploader.send_fallback_reading(poisoned) == (True, True)
        assert poisoned["delta"] == "null"

        await uploader.send_recent_data(
            {
                "sgs": [
                    _carelink_sg(130, "2026-06-01T12:10:00+00:00"),
                    _carelink_sg(120, "2026-06-01T12:05:00+00:00"),
                    _carelink_sg(0, "2026-06-01T12:00:00+00:00"),
                ]
            },
            timezone.utc,
        )

        entry_posts = [item["body"] for item in posts if item["url"].endswith("/entries")]
        assert len(entry_posts) == 6
        assert "delta" not in entry_posts[0]
        assert entry_posts[1]["delta"] == 6.0
        assert isinstance(entry_posts[1]["delta"], float)
        assert "delta" not in entry_posts[2]
        assert entry_posts[2]["sgv"] == 161
        # 130 compared with sg 0: delta omitted. 120 compared with 130: numeric.
        assert "delta" not in entry_posts[3]
        assert entry_posts[3]["sgv"] == 130.0
        assert entry_posts[4]["delta"] == -10
        assert isinstance(entry_posts[4]["delta"], int)
        assert "delta" not in entry_posts[5]
        assert entry_posts[5]["sgv"] == 0.0
        for body in entry_posts:
            _assert_numeric_sgv_fields(body)
            assert '"delta": "null"' not in json.dumps(body)

    asyncio.run(scenario())
