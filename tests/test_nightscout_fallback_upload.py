"""Nightscout uploads follow the resolved CareLink or phone-fallback source."""
from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    module.__path__ = []
    return module


def _install_import_stubs() -> None:
    """Import the integration package without a Home Assistant install."""
    for name in ("httpx", "aiofiles"):
        _module(name)

    const = _module("homeassistant.const")
    if not hasattr(const, "Platform"):

        class Platform:
            SENSOR = "sensor"
            BINARY_SENSOR = "binary_sensor"

        const.Platform = Platform

    util_dt = _module("homeassistant.util.dt")
    if not getattr(util_dt, "DEFAULT_TIME_ZONE", None):
        util_dt.DEFAULT_TIME_ZONE = "UTC"

    core = _module("homeassistant.core")
    if not hasattr(core, "HomeAssistant"):
        core.HomeAssistant = object

    config_entries = _module("homeassistant.config_entries")
    if not hasattr(config_entries, "ConfigEntry"):

        class ConfigEntry:
            pass

        config_entries.ConfigEntry = ConfigEntry

    coordinator = _module("homeassistant.helpers.update_coordinator")
    if not hasattr(coordinator, "DataUpdateCoordinator"):

        class DataUpdateCoordinator:
            def __init__(self, hass, logger, *, name, update_interval=None, **kwargs):
                self.hass = hass
                self.logger = logger
                self.name = name
                self.update_interval = update_interval
                self.data = None

        class UpdateFailed(Exception):
            pass

        coordinator.DataUpdateCoordinator = DataUpdateCoordinator
        coordinator.UpdateFailed = UpdateFailed


def _load_integration():
    package = sys.modules.get("custom_components.carelink")
    if package is not None and hasattr(package, "CarelinkCoordinator"):
        return package
    _install_import_stubs()
    init_path = (
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "carelink"
        / "__init__.py"
    )
    if package is None:
        package = types.ModuleType("custom_components.carelink")
        package.__path__ = [str(init_path.parent)]
        package.__package__ = "custom_components.carelink"
        sys.modules["custom_components.carelink"] = package
    package.__file__ = str(init_path)
    package.__package__ = "custom_components.carelink"
    spec = importlib.util.spec_from_file_location(
        "custom_components.carelink",
        init_path,
        submodule_search_locations=list(package.__path__),
    )
    spec.loader.exec_module(package)
    return package


_install_import_stubs()
_INTEGRATION = _load_integration()
CarelinkCoordinator = _INTEGRATION.CarelinkCoordinator

from custom_components.carelink.const import (  # noqa: E402
    CLIENT,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY,
    CONF_PHONE_HYBRID_MODE,
    CONF_PHONE_NOTIFICATION_ENTITY,
    DATA_SOURCE_CARELINK,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    DOMAIN,
    SENSOR_KEY_ACTIVE_INSULIN,
    SENSOR_KEY_DATA_SOURCE,
    SENSOR_KEY_LASTSG_MGDL,
    SENSOR_KEY_LASTSG_TIMESTAMP,
    SENSOR_KEY_LASTSG_TREND,
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
    SENSOR_KEY_SG_DELTA,
    UPLOADER,
)
from custom_components.carelink.nightscout_uploader import (  # noqa: E402
    NightscoutUploader,
)

PHONE_ENTITY = "sensor.phone_last_notification"
ACTIVE_ENTITY = "sensor.phone_active_notification_count"
PACKAGE = "com.medtronic.diabetes.minimedmobile.eu"
BOLUS_NOTE = "Estimated bolus from active insulin increase (phone fallback)"


class _Response:
    status_code = 200


class _State:
    def __init__(self, state, attributes):
        self.state = state
        self.attributes = attributes
        self.last_updated = None


class _States:
    def __init__(self):
        self._states = {}

    def get(self, entity_id):
        return self._states.get(entity_id)


class _Client:
    def __init__(self):
        self.payload = None
        self.login_error = None
        self.fetch_error = None

    async def login(self):
        if self.login_error:
            raise self.login_error

    async def get_recent_data(self):
        if self.fetch_error:
            raise self.fetch_error
        return self.payload


class _Entry:
    def __init__(self, data):
        self.entry_id = "test-entry"
        self.data = data
        self.options = {}


class Harness:
    def __init__(self, *, fallback=True, hybrid=False, post_error=None):
        self.posts = []
        self.sent_recent = []
        self.post_error = post_error
        self.client = _Client()
        self.states = _States()
        self.uploader = NightscoutUploader("https://nightscout.example", "secret")
        real_send = self.uploader.send_recent_data

        async def post_async(url, headers, data=None, params=None):
            body = json.loads(data) if isinstance(data, str) else data
            self.posts.append({"url": url, "body": body})
            if self.post_error is not None:
                raise self.post_error
            return _Response()

        async def send_recent_data(recent_data, tz):
            self.sent_recent.append(copy.deepcopy(recent_data))
            return await real_send(recent_data, tz)

        self.uploader.post_async = post_async
        self.uploader.send_recent_data = send_recent_data

        data = {}
        if fallback:
            data = {
                CONF_PHONE_NOTIFICATION_ENTITY: PHONE_ENTITY,
                CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY: ACTIVE_ENTITY,
                CONF_FALLBACK_STALE_MINUTES: 12,
                CONF_PHONE_HYBRID_MODE: hybrid,
            }
        entry = _Entry(data)

        class _Config:
            time_zone = "UTC"

        class _Hass:
            def __init__(self, states, client, uploader):
                self.config = _Config()
                self.states = states
                self.data = {
                    DOMAIN: {
                        entry.entry_id: {
                            CLIENT: client,
                            UPLOADER: uploader,
                        }
                    }
                }

        hass = _Hass(self.states, self.client, self.uploader)
        self.coordinator = CarelinkCoordinator(
            hass, entry, update_interval=timedelta(seconds=60)
        )

    def set_phone(self, title, text, when, channel="STATUS_CHANNEL_ID_1"):
        self.states._states[PHONE_ENTITY] = _State(
            text or title,
            {
                "package": PACKAGE,
                "android.title": title,
                "android.text": text,
                "channel_id": channel,
                "is_ongoing": True,
                "post_time": int(when.timestamp() * 1000),
            },
        )

    def set_active(self, title, text, when):
        prefix = f"{PACKAGE}_100"
        self.states._states[ACTIVE_ENTITY] = _State(
            "1",
            {
                f"android.title_{prefix}": title,
                f"android.text_{prefix}": text,
                f"{prefix}_post_time": int(when.timestamp() * 1000),
                f"{prefix}_channel_id": "STATUS_CHANNEL_ID_1",
                f"{prefix}_is_ongoing": True,
            },
        )

    async def update(self):
        return await self.coordinator._async_update_data()


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000-00:00")


def _carelink(mgdl, when, iob=1.0, **extra):
    payload = {
        "clientTimeZoneName": "UTC",
        "lastConduitDateTime": _stamp(when),
        "sgs": [
            {
                "sensorState": "NO_ERROR_MESSAGE",
                "timestamp": _stamp(when),
                "sg": mgdl,
            }
        ],
        "activeInsulin": {"amount": iob, "datetime": _stamp(when)},
        "lastSGTrend": "NONE",
        "pumpBatteryLevelPercent": 80,
        "reservoirRemainingUnits": 40,
        "medicalDeviceInformation": {"modelNumber": "780G"},
        "systemStatusMessage": "OK",
        "pumpSuspended": False,
        "markers": [
            {
                "type": "MEAL",
                "timestamp": _stamp(when),
                "version": 1,
                "kind": "marker",
                "index": 0,
                "views": ["overview"],
            }
        ],
    }
    payload.update(extra)
    return payload


def _urls(harness, suffix):
    return [item for item in harness.posts if item["url"].endswith(suffix)]


def _fallback_entries(harness, sgv):
    return [
        item["body"]
        for item in _urls(harness, "/entries")
        if item["body"].get("sgv") == sgv and isinstance(item["body"].get("sgv"), int)
    ]


def _estimated_boluses(harness):
    return [
        item["body"]
        for item in _urls(harness, "/treatments")
        if item["body"].get("notes") == BOLUS_NOTE
    ]


def _assert_fallback_iob(body, amount, when, battery=None, reservoir=None):
    expected = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert set(body.keys()) == {"device", "created_at", "pump"}
    assert body["device"] == "Home Assistant Carelink"
    assert body["created_at"] == expected
    expected_keys = {"iob"}
    iob = body["pump"]["iob"]
    assert set(iob.keys()) == {"bolusiob", "timestamp"}
    assert iob["bolusiob"] == amount
    assert iob["timestamp"] == expected
    if battery is None:
        assert "battery" not in body["pump"]
    else:
        expected_keys.add("battery")
        assert body["pump"]["battery"] == battery
    if reservoir is None:
        assert "reservoir" not in body["pump"]
    else:
        expected_keys.add("reservoir")
        assert body["pump"]["reservoir"] == reservoir
    assert set(body["pump"].keys()) == expected_keys


def _assert_sgv(entry, sgv, when, direction):
    assert entry["type"] == "sgv"
    assert entry["sgv"] == sgv
    assert isinstance(entry["sgv"], int)
    assert entry["device"] == "Home Assistant Carelink"
    assert entry["direction"] == direction
    assert entry["date"] == int(when.timestamp() * 1000)
    assert isinstance(entry["date"], int)
    parsed = datetime.fromisoformat(entry["dateString"])
    assert int(parsed.timestamp() * 1000) == int(when.timestamp() * 1000)
    assert "pump" not in entry


def test_carelink_upload_keeps_the_payload_from_before_parsing():
    async def scenario():
        now = _now()
        when = now - timedelta(minutes=2)
        harness = Harness(fallback=True)
        harness.set_phone("↑ 200 mg/dL", "Active Insulin 9 U", now - timedelta(minutes=1))
        inner = _carelink(121, when, iob=1.25)
        harness.client.payload = {"patientData": inner}

        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert data[SENSOR_KEY_LASTSG_MGDL] == 121
        assert data[SENSOR_KEY_ACTIVE_INSULIN] == 1.25
        assert len(harness.sent_recent) == 1
        uploaded = harness.sent_recent[0]
        assert "patientData" not in uploaded
        assert uploaded["markers"][0]["version"] == 1
        assert "version" not in inner["markers"][0]
        status = _urls(harness, "/devicestatus")
        assert len(status) == 1
        assert status[0]["body"]["device"] == "780G"
        assert status[0]["body"]["pump"]["iob"] == {"bolusiob": 1.25}
        assert status[0]["body"]["pump"]["reservoir"] == 40
        assert status[0]["body"]["pump"]["battery"]["percent"] == 80
        assert _estimated_boluses(harness) == []
        assert _fallback_entries(harness, 200) == []

    asyncio.run(scenario())


def test_empty_or_failed_carelink_without_fallback_uploads_nothing():
    async def empty_cases():
        for payload in (None, {}):
            harness = Harness(fallback=False)
            harness.client.payload = payload
            data = await harness.update()
            assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
            assert SENSOR_KEY_LASTSG_MGDL not in data
            assert harness.posts == []
            assert harness.sent_recent == []

    async def error_cases():
        for attr in ("login_error", "fetch_error"):
            harness = Harness(fallback=False)
            setattr(harness.client, attr, RuntimeError("carelink unavailable"))
            with pytest.raises(RuntimeError, match="carelink unavailable"):
                await harness.update()
            assert harness.posts == []
            assert harness.sent_recent == []

    asyncio.run(empty_cases())
    asyncio.run(error_cases())


def test_stale_carelink_without_fallback_still_uploads():
    async def scenario():
        harness = Harness(fallback=False)
        harness.client.payload = _carelink(100, _now() - timedelta(minutes=30), iob=0.4)

        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert data[SENSOR_KEY_LASTSG_MGDL] == 100
        assert len(harness.sent_recent) == 1
        assert _urls(harness, "/devicestatus")

    asyncio.run(scenario())


def test_phone_fallback_uploads_sgv_and_skips_device_status():
    async def scenario():
        now = _now()
        phone_at = now - timedelta(minutes=1)
        cases = ("none", "empty", "login", "fetch", "stale")
        for kind in cases:
            harness = Harness(fallback=True)
            harness.set_phone("↑ 154 mg/dL", "", phone_at)
            if kind == "none":
                harness.client.payload = None
            elif kind == "empty":
                harness.client.payload = {}
            elif kind == "login":
                harness.client.login_error = RuntimeError("carelink unavailable")
            elif kind == "fetch":
                harness.client.fetch_error = RuntimeError("carelink unavailable")
            else:
                harness.client.payload = _carelink(
                    90, now - timedelta(minutes=30), iob=3
                )

            data = await harness.update()
            if kind == "stale":
                assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK, kind
                data = await harness.update()

            assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK, kind
            assert data[SENSOR_KEY_LASTSG_MGDL] == 154, kind
            if kind == "stale":
                assert harness.sent_recent, kind
            else:
                assert harness.sent_recent == [], kind
                assert _urls(harness, "/devicestatus") == [], kind
            entries = _fallback_entries(harness, 154)
            assert len(entries) == 1, kind
            _assert_sgv(entries[0], 154, phone_at, "SingleUp")
            assert _estimated_boluses(harness) == [], kind

    asyncio.run(scenario())


def test_phone_fallback_deduplicates_the_same_timestamp():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=6)
        second = now - timedelta(minutes=1)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↓ 99 mg/dL", "", first)

        await harness.update()
        await harness.update()
        assert len(_fallback_entries(harness, 99)) == 1
        assert _urls(harness, "/devicestatus") == []

        harness.set_phone("↑↑ 130 mg/dL", "", second)
        await harness.update()

        assert len(_fallback_entries(harness, 99)) == 1
        entries = _fallback_entries(harness, 130)
        assert len(entries) == 1
        _assert_sgv(entries[0], 130, second, "DoubleUp")
        assert _urls(harness, "/devicestatus") == []

    asyncio.run(scenario())


def test_phone_fallback_upload_failure_is_retried_without_breaking_sensors():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=6)
        phone_at = now - timedelta(minutes=1)
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(110, carelink_at, iob=1.0)
        first = await harness.update()
        assert first[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert harness.coordinator._last_iob == 1.0

        harness.client.payload = None
        harness.post_error = RuntimeError("nightscout unavailable")
        harness.set_phone("↑ 180 mg/dL", "Active Insulin 2.35 U", phone_at)
        failed = await harness.update()
        assert failed[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert failed[SENSOR_KEY_LASTSG_MGDL] == 180
        assert harness.coordinator._last_iob == 1.0
        carelink_ms = int(first[SENSOR_KEY_LASTSG_TIMESTAMP].timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == carelink_ms
        assert _estimated_boluses(harness) == []
        failed_attempts = len(_fallback_entries(harness, 180))
        assert failed_attempts == 1

        harness.post_error = None
        recovered = await harness.update()
        assert recovered[SENSOR_KEY_LASTSG_MGDL] == 180
        assert len(_fallback_entries(harness, 180)) == failed_attempts + 1
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_iob == 2.35

    asyncio.run(scenario())


def test_recovery_uploads_carelink_again_after_phone_fallback():
    async def scenario():
        now = _now()
        phone_at = now - timedelta(minutes=2)
        carelink_at = now - timedelta(minutes=1)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 154 mg/dL", "Active Insulin 1.5 U", phone_at)

        outage = await harness.update()
        assert outage[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert len(_fallback_entries(harness, 154)) == 1
        fallback_status = _urls(harness, "/devicestatus")
        assert len(fallback_status) == 1
        _assert_fallback_iob(fallback_status[0]["body"], 1.5, phone_at)

        fresh = _carelink(121, carelink_at, iob=0.4)
        harness.client.payload = fresh
        recovered = await harness.update()

        assert recovered[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert recovered[SENSOR_KEY_LASTSG_MGDL] == 121
        assert recovered[SENSOR_KEY_ACTIVE_INSULIN] == 0.4
        assert len(harness.sent_recent) == 1
        assert harness.sent_recent[0]["markers"][0]["version"] == 1
        assert "version" not in fresh["markers"][0]
        statuses = _urls(harness, "/devicestatus")
        assert len(statuses) == 2
        assert statuses[-1]["body"]["device"] == "780G"
        assert statuses[-1]["body"]["pump"]["iob"] == {"bolusiob": 0.4}
        assert statuses[-1]["body"]["pump"]["reservoir"] == 40
        assert len(_fallback_entries(harness, 154)) == 1
        assert harness.coordinator._last_iob == 0.4

    asyncio.run(scenario())


def test_iob_increase_uploads_one_correction_bolus_without_carbs():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=6)
        phone_at = now - timedelta(minutes=1)
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(110, carelink_at, iob=1.0)
        await harness.update()

        harness.client.payload = None
        harness.set_phone("↑ 188 mg/dL", "Active Insulin 2.35 U", phone_at)
        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert data[SENSOR_KEY_ACTIVE_INSULIN] == 2.35
        assert _estimated_boluses(harness) == []
        assert _urls(harness, "/devicestatus")
        assert len(_fallback_entries(harness, 188)) == 1

        harness.coordinator._fallback_started_at = now - timedelta(minutes=16)
        later = now
        harness.set_phone("↑ 190 mg/dL", "Active Insulin 2.80 U", later)
        await harness.update()
        boluses = _estimated_boluses(harness)
        assert len(boluses) == 1
        bolus = boluses[0]
        assert bolus["eventType"] == "Correction Bolus"
        assert bolus["insulin"] == 0.45
        assert bolus["enteredBy"] == "Home Assistant Carelink"
        assert bolus["notes"] == BOLUS_NOTE
        assert bolus["created_at"]
        parsed = datetime.fromisoformat(bolus["created_at"])
        assert int(parsed.timestamp() * 1000) == int(later.timestamp() * 1000)
        assert "carbs" not in bolus
        assert all("carb" not in key.lower() for key in bolus)

        await harness.update()
        assert len(_estimated_boluses(harness)) == 1
        assert len(_fallback_entries(harness, 190)) == 1

    asyncio.run(scenario())


def test_iob_decrease_unchanged_and_noise_do_not_upload_a_bolus():
    async def scenario():
        now = _now()
        harness = Harness(fallback=True)
        harness.coordinator.entry.data[CONF_FALLBACK_STALE_MINUTES] = 30
        harness.client.payload = _carelink(110, now - timedelta(minutes=25), iob=2.35)
        await harness.update()
        harness.client.payload = None

        steps = (
            (now - timedelta(minutes=19), 2.35, None),
            (now - timedelta(minutes=13), 2.38, None),
            (now - timedelta(minutes=7), 2.10, None),
            (now - timedelta(minutes=1), 2.50, 0.40),
        )
        for when, iob, expected in steps:
            if expected is not None:
                harness.coordinator._fallback_started_at = now - timedelta(minutes=16)
            harness.set_phone("↑ 140 mg/dL", f"Active Insulin {iob:.2f} U", when)
            await harness.update()
            boluses = _estimated_boluses(harness)
            if expected is None:
                assert boluses == []
            else:
                assert len(boluses) == 1
                assert boluses[0]["insulin"] == expected
                assert "carbs" not in boluses[0]
            assert harness.coordinator._last_iob == iob

        assert len(_fallback_entries(harness, 140)) == len(steps)

    asyncio.run(scenario())


def test_first_fallback_without_previous_iob_does_not_upload_a_bolus():
    async def scenario():
        now = _now()
        harness = Harness(fallback=True)
        harness.client.login_error = RuntimeError("carelink unavailable")
        first_at = now - timedelta(minutes=6)
        harness.set_phone("↑ 160 mg/dL", "Active Insulin 2.35 U", first_at)

        data = await harness.update()

        assert data[SENSOR_KEY_ACTIVE_INSULIN] == 2.35
        assert len(_fallback_entries(harness, 160)) == 1
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_iob == 2.35

        second_at = now - timedelta(minutes=1)
        harness.set_phone("↑ 170 mg/dL", "Active Insulin 3.00 U", second_at)
        await harness.update()
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_iob == 3.00

        harness.coordinator._fallback_started_at = now - timedelta(minutes=16)
        third_at = now
        harness.set_phone("↑ 172 mg/dL", "Active Insulin 3.40 U", third_at)
        await harness.update()
        boluses = _estimated_boluses(harness)
        assert len(boluses) == 1
        assert boluses[0]["insulin"] == 0.4
        assert "carbs" not in boluses[0]

    asyncio.run(scenario())


def test_zero_active_insulin_from_carelink_is_a_real_baseline():
    async def scenario():
        now = _now()
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(100, now - timedelta(minutes=6), iob=0)
        await harness.update()
        assert harness.coordinator._last_iob == 0.0

        harness.client.payload = None
        phone_at = now - timedelta(minutes=1)
        harness.set_phone("↑ 150 mg/dL", "Active Insulin 0.25 U", phone_at)
        await harness.update()
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_iob == 0.25

        harness.coordinator._fallback_started_at = now - timedelta(minutes=16)
        later = now
        harness.set_phone("↑ 152 mg/dL", "Active Insulin 0.55 U", later)
        await harness.update()
        boluses = _estimated_boluses(harness)
        assert len(boluses) == 1
        assert boluses[0]["insulin"] == 0.3
        assert "carbs" not in boluses[0]

    asyncio.run(scenario())


def test_carelink_baseline_survives_a_failed_upload_into_phone_fallback():
    async def scenario():
        now = _now()
        harness = Harness(fallback=True)
        harness.post_error = RuntimeError("nightscout unavailable")
        harness.client.payload = _carelink(118, now - timedelta(minutes=6), iob=1.0)
        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert data[SENSOR_KEY_LASTSG_MGDL] == 118
        assert harness.coordinator._last_iob == 1.0
        assert harness.sent_recent

        harness.post_error = None
        harness.client.payload = None
        phone_at = now - timedelta(minutes=1)
        harness.set_phone("↑ 176 mg/dL", "Active Insulin 1.20 U", phone_at)
        fallback = await harness.update()

        assert fallback[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_iob == 1.2

        harness.coordinator._fallback_started_at = now - timedelta(minutes=16)
        later = now
        harness.set_phone("↑ 178 mg/dL", "Active Insulin 1.55 U", later)
        await harness.update()
        boluses = _estimated_boluses(harness)
        assert len(boluses) == 1
        assert boluses[0]["insulin"] == 0.35
        assert "carbs" not in boluses[0]

    asyncio.run(scenario())


def test_phone_fallback_uploads_live_iob_without_battery_or_reservoir():
    async def scenario():
        samples = ((1.2, "1.20"), (0.0, "0.0"))
        for amount, text in samples:
            now = _now()
            harness = Harness(fallback=True)
            harness.client.payload = None
            phone_at = now - timedelta(minutes=1)
            harness.set_phone(
                "↑ 150 mg/dL",
                f"Active Insulin {text} U",
                phone_at,
            )
            data = await harness.update()

            assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
            assert data[SENSOR_KEY_ACTIVE_INSULIN] == amount
            statuses = _urls(harness, "/devicestatus")
            assert len(statuses) == 1
            _assert_fallback_iob(statuses[-1]["body"], amount, phone_at)
            assert len(_fallback_entries(harness, 150)) == 1

            await harness.update()
            assert len(_urls(harness, "/devicestatus")) == 1
            assert len(_fallback_entries(harness, 150)) == 1

    asyncio.run(scenario())


def test_phone_fallback_without_active_insulin_skips_device_status():
    async def scenario():
        now = _now()
        phone_at = now - timedelta(minutes=1)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 154 mg/dL", "", phone_at)

        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert data[SENSOR_KEY_ACTIVE_INSULIN] is None
        assert len(_fallback_entries(harness, 154)) == 1
        assert _urls(harness, "/devicestatus") == []
        assert _estimated_boluses(harness) == []

        await harness.update()
        assert _urls(harness, "/devicestatus") == []
        assert len(_fallback_entries(harness, 154)) == 1

    asyncio.run(scenario())


def _all_fallback_sgv(harness):
    return [
        item["body"]
        for item in _urls(harness, "/entries")
        if isinstance(item["body"].get("sgv"), int)
    ]


def test_phone_fallback_skips_unchanged_sgv_soon_after_carelink_upload():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=2)
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(163, carelink_at, iob=1.0)
        first = await harness.update()
        assert first[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        carelink_ms = int(carelink_at.timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == carelink_ms
        assert harness.coordinator._last_uploaded_sgv_mgdl == 163

        harness.client.payload = None
        harness.set_phone(
            "↑ 163 mg/dL",
            "Active Insulin 1.0 U",
            carelink_at + timedelta(seconds=68),
        )
        later = await harness.update()
        assert later[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert later[SENSOR_KEY_LASTSG_MGDL] == 163
        assert _all_fallback_sgv(harness) == []
        assert _fallback_entries(harness, 163) == []
        assert harness.coordinator._last_uploaded_sgv_ms == carelink_ms

        older = Harness(fallback=True)
        older.client.payload = _carelink(163, carelink_at, iob=1.0)
        await older.update()
        older.client.payload = None
        older.set_phone(
            "↑ 170 mg/dL",
            "Active Insulin 1.0 U",
            carelink_at - timedelta(seconds=10),
        )
        stale = await older.update()
        assert stale[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert _fallback_entries(older, 170) == []
        assert older.coordinator._last_uploaded_sgv_ms == carelink_ms

    asyncio.run(scenario())


def test_phone_fallback_uploads_changed_sgv_immediately_and_unchanged_after_330s():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=8)
        changed = Harness(fallback=True)
        changed.client.payload = _carelink(163, carelink_at, iob=1.0)
        await changed.update()
        changed.client.payload = None
        changed_at = carelink_at + timedelta(seconds=45)
        changed.set_phone("↑ 170 mg/dL", "Active Insulin 1.0 U", changed_at)
        changed_data = await changed.update()
        assert changed_data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        changed_entries = _fallback_entries(changed, 170)
        assert len(changed_entries) == 1
        _assert_sgv(changed_entries[0], 170, changed_at, "SingleUp")

        same_early = Harness(fallback=True)
        same_early.client.payload = _carelink(163, carelink_at, iob=1.0)
        await same_early.update()
        same_early.client.payload = None
        same_early.set_phone(
            "↑ 163 mg/dL",
            "Active Insulin 1.0 U",
            carelink_at + timedelta(seconds=300),
        )
        early = await same_early.update()
        assert early[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert _fallback_entries(same_early, 163) == []

        same_ready = Harness(fallback=True)
        same_ready.client.payload = _carelink(163, carelink_at, iob=1.0)
        await same_ready.update()
        carelink_ms = int(carelink_at.timestamp() * 1000)
        same_ready.client.payload = None
        ready_at = carelink_at + timedelta(seconds=330)
        same_ready.set_phone("↑ 163 mg/dL", "Active Insulin 1.0 U", ready_at)
        ready = await same_ready.update()
        assert ready[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        ready_entries = _fallback_entries(same_ready, 163)
        assert len(ready_entries) == 1
        _assert_sgv(ready_entries[0], 163, ready_at, "SingleUp")
        assert same_ready.coordinator._last_uploaded_sgv_ms == int(
            ready_at.timestamp() * 1000
        )
        assert same_ready.coordinator._last_uploaded_sgv_ms > carelink_ms

    asyncio.run(scenario())


def test_phone_fallback_refreshes_within_cooldown_keep_iob_and_bolus():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=3)
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(140, now - timedelta(minutes=8), iob=1.0)
        await harness.update()

        harness.client.payload = None
        harness.set_phone("↑ 150 mg/dL", "Active Insulin 1.0 U", first)
        await harness.update()
        assert len(_fallback_entries(harness, 150)) == 1
        first_status = _urls(harness, "/devicestatus")
        assert len(first_status) == 2
        _assert_fallback_iob(
            first_status[-1]["body"],
            1.0,
            first,
            battery={"percent": 80},
            reservoir=40.0,
        )
        first_ms = int(first.timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == first_ms

        refresh = first + timedelta(seconds=40)
        harness.set_phone("↑ 151 mg/dL", "Active Insulin 1.0 U", refresh)
        await harness.update()
        assert len(_fallback_entries(harness, 150)) == 1
        entries_151 = _fallback_entries(harness, 151)
        assert len(entries_151) == 1
        _assert_sgv(entries_151[0], 151, refresh, "SingleUp")
        assert harness.coordinator._last_uploaded_sgv_ms == int(
            refresh.timestamp() * 1000
        )

        iob_at = first + timedelta(seconds=80)
        harness.set_phone("↑ 152 mg/dL", "Active Insulin 1.40 U", iob_at)
        await harness.update()
        assert len(_fallback_entries(harness, 150)) == 1
        entries_152 = _fallback_entries(harness, 152)
        assert len(entries_152) == 1
        statuses = _urls(harness, "/devicestatus")
        _assert_fallback_iob(
            statuses[-1]["body"],
            1.4,
            iob_at,
            battery={"percent": 80},
            reservoir=40.0,
        )
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_iob == 1.4
        assert harness.coordinator._last_uploaded_sgv_ms == int(iob_at.timestamp() * 1000)

        later = first + timedelta(seconds=110)
        harness.set_phone("↑ 153 mg/dL", "Active Insulin 1.40 U", later)
        await harness.update()
        entries_153 = _fallback_entries(harness, 153)
        assert len(entries_153) == 1
        _assert_sgv(entries_153[0], 153, later, "SingleUp")
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._last_uploaded_sgv_ms == int(later.timestamp() * 1000)

    asyncio.run(scenario())


def test_carelink_upload_after_recent_fallback_is_not_blocked():
    async def scenario():
        now = _now()
        phone_at = now - timedelta(minutes=2)
        carelink_at = now - timedelta(minutes=1)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 154 mg/dL", "Active Insulin 1.5 U", phone_at)

        fallback = await harness.update()
        assert fallback[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert len(_fallback_entries(harness, 154)) == 1
        fallback_ms = int(phone_at.timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == fallback_ms

        harness.client.payload = _carelink(121, carelink_at, iob=0.4)
        recovered = await harness.update()

        assert recovered[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert recovered[SENSOR_KEY_LASTSG_MGDL] == 121
        assert len(harness.sent_recent) == 1
        carelink_entries = [
            item["body"]
            for item in _urls(harness, "/entries")
            if item["body"].get("sgv") == 121.0
        ]
        assert len(carelink_entries) == 1
        statuses = _urls(harness, "/devicestatus")
        assert statuses[-1]["body"]["device"] == "780G"
        assert statuses[-1]["body"]["pump"]["iob"] == {"bolusiob": 0.4}
        assert harness.coordinator._last_uploaded_sgv_ms == int(
            carelink_at.timestamp() * 1000
        )
        assert len(_fallback_entries(harness, 154)) == 1

    asyncio.run(scenario())


def test_iob_repost_does_not_steal_fallback_sgv_slot():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=10)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 119 mg/dL", "Active Insulin 1.20 U", first)
        await harness.update()
        assert len(_fallback_entries(harness, 119)) == 1
        first_ms = int(first.timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == first_ms
        assert harness.coordinator._last_uploaded_sgv_mgdl == 119

        repost = first + timedelta(seconds=240)
        harness.set_phone("↑ 119 mg/dL", "Active Insulin 1.15 U", repost)
        held = await harness.update()
        assert held[SENSOR_KEY_LASTSG_MGDL] == 119
        assert len(_fallback_entries(harness, 119)) == 1
        assert harness.coordinator._last_uploaded_sgv_ms == first_ms

        real = first + timedelta(seconds=300)
        harness.set_phone("↑ 154 mg/dL", "Active Insulin 1.15 U", real)
        changed = await harness.update()
        assert changed[SENSOR_KEY_LASTSG_MGDL] == 154
        entries = _fallback_entries(harness, 154)
        assert len(entries) == 1
        _assert_sgv(entries[0], 154, real, "SingleUp")
        assert harness.coordinator._last_uploaded_sgv_ms == int(real.timestamp() * 1000)

    asyncio.run(scenario())


def test_coordinator_delta_ignores_iob_repost_duplicate():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=10)
        second = now - timedelta(minutes=5)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 100 mg/dL", "Active Insulin 1.20 U", first)
        await harness.update()
        harness.set_phone("↑ 119 mg/dL", "Active Insulin 1.20 U", second)
        reading = await harness.update()
        assert reading[SENSOR_KEY_SG_DELTA] == 19

        repost = second + timedelta(seconds=60)
        harness.set_phone("↑ 119 mg/dL", "Active Insulin 1.15 U", repost)
        held = await harness.update()
        assert held[SENSOR_KEY_LASTSG_MGDL] == 119
        assert held[SENSOR_KEY_LASTSG_TIMESTAMP] == second
        assert held[SENSOR_KEY_SG_DELTA] == 19
        assert held[SENSOR_KEY_ACTIVE_INSULIN] == 1.15
        assert harness.coordinator._recent_glucose[-1][1] == 119
        assert harness.coordinator._recent_glucose[-1][0] == second

    asyncio.run(scenario())


def test_cached_phone_reading_survives_empty_channel_overwrite():
    async def scenario():
        now = _now()
        fresh = now - timedelta(minutes=1)
        stale = now - timedelta(minutes=12)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 154 mg/dL", "Active Insulin 1.20 U", fresh)
        first = await harness.update()
        assert first[SENSOR_KEY_LASTSG_MGDL] == 154

        harness.set_phone("", "", now, channel="PUMP_NOTIFICATION_CHANNEL")
        harness.set_active("↑ 100 mg/dL", "Active Insulin 1.00 U", stale)
        kept = await harness.update()
        assert kept[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert kept[SENSOR_KEY_LASTSG_MGDL] == 154

    asyncio.run(scenario())


def test_coordinator_stale_hysteresis_and_hard_failure():
    async def scenario():
        now = _now()
        phone_at = now - timedelta(minutes=1)
        stale = Harness(fallback=True)
        stale.client.payload = _carelink(100, now - timedelta(minutes=30), iob=1.0)
        stale.set_phone("↑ 160 mg/dL", "Active Insulin 1.0 U", phone_at)

        first = await stale.update()
        assert first[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert first[SENSOR_KEY_LASTSG_MGDL] == 100
        second = await stale.update()
        assert second[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert second[SENSOR_KEY_LASTSG_MGDL] == 160

        failed = Harness(fallback=True)
        failed.client.payload = None
        failed.set_phone("↑ 160 mg/dL", "", phone_at)
        immediate = await failed.update()
        assert immediate[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert immediate[SENSOR_KEY_LASTSG_MGDL] == 160

    asyncio.run(scenario())


def test_fallback_carries_recent_carelink_battery_and_omits_old_levels():
    async def scenario():
        now = _now()
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(110, now - timedelta(minutes=6), iob=1.0)
        await harness.update()

        harness.client.payload = None
        phone_at = now - timedelta(minutes=1)
        harness.set_phone("↑ 150 mg/dL", "Active Insulin 1.20 U", phone_at)
        await harness.update()
        statuses = _urls(harness, "/devicestatus")
        _assert_fallback_iob(
            statuses[-1]["body"],
            1.2,
            phone_at,
            battery={"percent": 80},
            reservoir=40.0,
        )

        harness.coordinator._carelink_pump_levels_at = now - timedelta(minutes=60)
        later = now
        harness.set_phone("↑ 151 mg/dL", "Active Insulin 1.10 U", later)
        await harness.update()
        omitted = _urls(harness, "/devicestatus")[-1]["body"]
        _assert_fallback_iob(omitted, 1.1, later)
        assert "battery" not in omitted["pump"]
        assert "reservoir" not in omitted["pump"]

    asyncio.run(scenario())


def test_estimated_bolus_waits_for_fifteen_minute_fallback():
    async def scenario():
        now = _now()
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(110, now - timedelta(minutes=6), iob=1.0)
        await harness.update()
        harness.client.payload = None
        phone_at = now - timedelta(minutes=1)
        harness.set_phone("↑ 180 mg/dL", "Active Insulin 1.40 U", phone_at)
        await harness.update()
        assert _estimated_boluses(harness) == []
        assert _urls(harness, "/devicestatus")

        harness.coordinator._fallback_started_at = now - timedelta(minutes=15)
        later = now
        harness.set_phone("↑ 182 mg/dL", "Active Insulin 1.80 U", later)
        await harness.update()
        boluses = _estimated_boluses(harness)
        assert len(boluses) == 1
        assert boluses[0]["insulin"] == 0.4

    asyncio.run(scenario())


def test_carelink_null_and_empty_without_fallback_still_upload_nothing():
    async def scenario():
        for payload in (None, {}):
            harness = Harness(fallback=False)
            harness.client.payload = payload
            data = await harness.update()
            assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
            assert harness.posts == []
            assert _urls(harness, "/devicestatus") == []
            assert _urls(harness, "/entries") == []

    asyncio.run(scenario())


def test_hybrid_disabled_keeps_carelink_nightscout_path():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=6)
        phone_at = carelink_at + timedelta(seconds=310)
        harness = Harness(fallback=True, hybrid=False)
        harness.client.payload = _carelink(120, carelink_at, iob=1.0)
        harness.set_phone("↓ 105 mg/dL", "Active Insulin 1.40 U", phone_at)

        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert data[SENSOR_KEY_LASTSG_MGDL] == 120
        assert len(harness.sent_recent) == 1
        assert _fallback_entries(harness, 105) == []
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._fallback_started_at is None

    asyncio.run(scenario())


def test_hybrid_uploads_live_phone_sgv_and_iob_without_estimated_bolus():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=6)
        phone_at = carelink_at + timedelta(seconds=310)
        harness = Harness(fallback=True, hybrid=True)
        harness.client.payload = _carelink(120, carelink_at, iob=1.0)
        harness.set_phone("↓ 105 mg/dL", "Active Insulin 1.40 U", phone_at)

        data = await harness.update()

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert data[SENSOR_KEY_LASTSG_MGDL] == 105
        assert data[SENSOR_KEY_ACTIVE_INSULIN] == 1.4
        assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
        assert data[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] == 40
        assert len(harness.sent_recent) == 1
        phone_ms = int(phone_at.timestamp() * 1000)
        entries = _fallback_entries(harness, 105)
        assert len(entries) == 1
        _assert_sgv(entries[0], 105, phone_at, "SingleDown")
        statuses = _urls(harness, "/devicestatus")
        hybrid_status = [
            item["body"]
            for item in statuses
            if item["body"].get("device") == "Home Assistant Carelink"
        ]
        assert hybrid_status
        _assert_fallback_iob(
            hybrid_status[-1],
            1.4,
            phone_at,
            battery={"percent": 80},
            reservoir=40.0,
        )
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._fallback_started_at is None
        assert harness.coordinator._last_uploaded_sgv_ms == phone_ms

        harness.set_phone("↓ 104 mg/dL", "Active Insulin 1.90 U", phone_at + timedelta(seconds=70))
        later = await harness.update()
        assert later[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert _estimated_boluses(harness) == []
        assert harness.coordinator._fallback_started_at is None

        recovered_at = phone_at + timedelta(seconds=80)
        harness.client.payload = _carelink(104, recovered_at, iob=1.9)
        harness.set_phone("↓ 104 mg/dL", "Active Insulin 1.90 U", recovered_at)
        recovered = await harness.update()
        assert recovered[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert recovered[SENSOR_KEY_LASTSG_MGDL] == 104
        assert harness.coordinator._fallback_started_at is None
        assert _estimated_boluses(harness) == []

    asyncio.run(scenario())


def test_hybrid_tracks_carelink_sgv_timestamp_before_phone_upload():
    async def scenario():
        now = _now()
        carelink_at = now - timedelta(minutes=6)
        harness = Harness(fallback=True, hybrid=True)
        harness.client.payload = _carelink(120, carelink_at, iob=1.0)
        harness.set_phone("120 mg/dL", "Active Insulin 1.00 U", carelink_at)

        first = await harness.update()
        assert first[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        carelink_ms = int(carelink_at.timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == carelink_ms

        phone_at = carelink_at + timedelta(seconds=310)
        harness.set_phone("↓ 105 mg/dL", "Active Insulin 1.40 U", phone_at)
        hybrid = await harness.update()
        assert hybrid[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert len(_fallback_entries(harness, 105)) == 1
        assert harness.coordinator._last_uploaded_sgv_ms == int(phone_at.timestamp() * 1000)
        assert harness.coordinator._fallback_started_at is None
        assert _estimated_boluses(harness) == []

    asyncio.run(scenario())


def test_hybrid_hard_failure_and_stale_timeout_use_phone_fallback():
    async def scenario():
        now = _now()
        phone_at = now - timedelta(minutes=1)
        failed = Harness(fallback=True, hybrid=True)
        failed.client.payload = None
        failed.set_phone("↑ 160 mg/dL", "Active Insulin 1.0 U", phone_at)
        immediate = await failed.update()
        assert immediate[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert failed.coordinator._fallback_started_at is not None

        stale = Harness(fallback=True, hybrid=True)
        stale.client.payload = _carelink(100, now - timedelta(minutes=30), iob=1.0)
        stale.set_phone("↑ 160 mg/dL", "Active Insulin 1.0 U", phone_at)
        first = await stale.update()
        assert first[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert first[SENSOR_KEY_LASTSG_MGDL] == 160
        assert stale.coordinator._fallback_started_at is None
        second = await stale.update()
        assert second[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert stale.coordinator._fallback_started_at is not None

    asyncio.run(scenario())


def test_iob_repost_within_four_minutes_is_not_uploaded_to_nightscout():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=8)
        harness = Harness(fallback=True, hybrid=True)
        harness.client.payload = _carelink(180, first - timedelta(minutes=2), iob=1.0)
        harness.set_phone("↑ 206 mg/dL", "Active Insulin 1.20 U", first)
        uploaded = await harness.update()
        assert uploaded[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert len(_fallback_entries(harness, 206)) == 1
        first_ms = int(first.timestamp() * 1000)
        assert harness.coordinator._last_uploaded_sgv_ms == first_ms
        assert harness.coordinator._last_uploaded_sgv_mgdl == 206

        repost = first + timedelta(minutes=4, seconds=14)
        harness.set_phone("↑ 206 mg/dL", "Active Insulin 1.05 U", repost)
        held = await harness.update()
        assert held[SENSOR_KEY_LASTSG_MGDL] == 206
        assert held[SENSOR_KEY_LASTSG_TIMESTAMP] == first
        assert held[SENSOR_KEY_ACTIVE_INSULIN] == 1.05
        assert len(_fallback_entries(harness, 206)) == 1
        assert harness.coordinator._last_uploaded_sgv_ms == first_ms

        ready = first + timedelta(seconds=330)
        harness.set_phone("↑ 206 mg/dL", "Active Insulin 1.00 U", ready)
        advanced = await harness.update()
        assert advanced[SENSOR_KEY_LASTSG_TIMESTAMP] == ready
        entries = _fallback_entries(harness, 206)
        assert len(entries) == 2
        _assert_sgv(entries[-1], 206, ready, "SingleUp")
        assert harness.coordinator._last_uploaded_sgv_ms == int(ready.timestamp() * 1000)

    asyncio.run(scenario())


def test_changed_mgdl_uploads_immediately_after_prior_phone_sgv():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=8)
        harness = Harness(fallback=True, hybrid=True)
        harness.client.payload = _carelink(180, first - timedelta(minutes=2), iob=1.0)
        harness.set_phone("↑ 206 mg/dL", "Active Insulin 1.20 U", first)
        await harness.update()
        assert len(_fallback_entries(harness, 206)) == 1

        changed_at = first + timedelta(seconds=45)
        harness.set_phone("↑ 210 mg/dL", "Active Insulin 1.05 U", changed_at)
        changed = await harness.update()
        assert changed[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert changed[SENSOR_KEY_LASTSG_MGDL] == 210
        assert changed[SENSOR_KEY_LASTSG_TIMESTAMP] == changed_at
        entries = _fallback_entries(harness, 210)
        assert len(entries) == 1
        _assert_sgv(entries[0], 210, changed_at, "SingleUp")
        assert harness.coordinator._last_uploaded_sgv_ms == int(
            changed_at.timestamp() * 1000
        )
        assert harness.coordinator._last_uploaded_sgv_mgdl == 210

    asyncio.run(scenario())


def test_iob_repost_freezes_last_glucose_update_until_cycle_or_change():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=8)
        harness = Harness(fallback=True)
        harness.client.payload = None
        harness.set_phone("↑ 210 mg/dL", "Active Insulin 1.20 U", first)
        initial = await harness.update()
        assert initial[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert initial[SENSOR_KEY_LASTSG_TIMESTAMP] == first
        assert initial[SENSOR_KEY_ACTIVE_INSULIN] == 1.2

        repost = first + timedelta(minutes=2, seconds=37)
        harness.set_phone("↓ 210 mg/dL", "Active Insulin 1.05 U", repost)
        held = await harness.update()
        assert held[SENSOR_KEY_LASTSG_MGDL] == 210
        assert held[SENSOR_KEY_LASTSG_TIMESTAMP] == first
        assert held[SENSOR_KEY_LASTSG_TREND] == "DOWN"
        assert held[SENSOR_KEY_ACTIVE_INSULIN] == 1.05
        assert len(_fallback_entries(harness, 210)) == 1

        ready = first + timedelta(seconds=330)
        harness.set_phone("↑ 210 mg/dL", "Active Insulin 0.95 U", ready)
        advanced = await harness.update()
        assert advanced[SENSOR_KEY_LASTSG_TIMESTAMP] == ready
        assert advanced[SENSOR_KEY_ACTIVE_INSULIN] == 0.95
        assert len(_fallback_entries(harness, 210)) == 2

        changed_at = ready + timedelta(seconds=20)
        harness.set_phone("↑ 214 mg/dL", "Active Insulin 0.90 U", changed_at)
        changed = await harness.update()
        assert changed[SENSOR_KEY_LASTSG_MGDL] == 214
        assert changed[SENSOR_KEY_LASTSG_TIMESTAMP] == changed_at
        assert changed[SENSOR_KEY_ACTIVE_INSULIN] == 0.9
        assert len(_fallback_entries(harness, 214)) == 1

        carelink_at = changed_at + timedelta(seconds=40)
        harness.client.payload = _carelink(214, carelink_at, iob=0.9)
        harness.set_phone("↑ 214 mg/dL", "Active Insulin 0.90 U", carelink_at)
        recovered = await harness.update()
        assert recovered[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert recovered[SENSOR_KEY_LASTSG_TIMESTAMP] == carelink_at
        assert harness.coordinator._last_phone_glucose_mgdl == 214
        assert harness.coordinator._last_phone_glucose_first_seen == carelink_at

        later = carelink_at + timedelta(minutes=5)
        harness.client.payload = None
        harness.set_phone("↑ 218 mg/dL", "Active Insulin 0.80 U", later)
        follow = await harness.update()
        assert follow[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert follow[SENSOR_KEY_LASTSG_MGDL] == 218
        assert follow[SENSOR_KEY_LASTSG_TIMESTAMP] == later

    asyncio.run(scenario())
