"""Coordinator tests for reconnect settle and disconnected pump levels."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

from custom_components.carelink.const import (
    CLIENT,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_PHONE_HYBRID_MODE,
    CONF_PHONE_NOTIFICATION_ENTITY,
    DATA_SOURCE_CARELINK,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    DOMAIN,
    SENSOR_KEY_DATA_SOURCE,
    SENSOR_KEY_LASTSG_MGDL,
    SENSOR_KEY_LASTSG_TIMESTAMP,
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_RESERVOIR_LEVEL,
    SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
)

PHONE_ENTITY = "sensor.phone_last_notification"
PACKAGE = "com.medtronic.diabetes.minimedmobile.eu"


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


class _State:
    def __init__(self, state, attributes=None):
        self.state = state
        self.attributes = attributes or {}
        self.last_updated = None


class _States:
    def __init__(self):
        self._states = {}

    def get(self, entity_id):
        return self._states.get(entity_id)


class _Client:
    def __init__(self):
        self.payload = None
        self.fetch_error = None

    async def login(self):
        return None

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
    def __init__(self, **extra):
        self.client = _Client()
        self.states = _States()
        data = {
            CONF_PHONE_NOTIFICATION_ENTITY: PHONE_ENTITY,
            CONF_FALLBACK_STALE_MINUTES: 12,
        }
        data.update(extra)
        entry = _Entry(data)

        class _Config:
            time_zone = "UTC"

        class _Hass:
            def __init__(self, states, client):
                self.config = _Config()
                self.states = states
                self.data = {DOMAIN: {entry.entry_id: {CLIENT: client}}}

        self.coordinator = CarelinkCoordinator(
            _Hass(self.states, self.client),
            entry,
            update_interval=timedelta(seconds=60),
        )

    def set_phone(self, title, when, text=""):
        self.states._states[PHONE_ENTITY] = _State(
            text or title,
            {
                "package": PACKAGE,
                "android.title": title,
                "android.text": text,
                "channel_id": "STATUS_CHANNEL_ID_1",
                "is_ongoing": True,
                "post_time": int(when.timestamp() * 1000),
            },
        )

    async def update(self):
        data = await self.coordinator._async_update_data()
        self.coordinator.data = data
        return data


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _carelink(mgdl, when, **extra):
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
        "activeInsulin": {"amount": 1.0, "datetime": _stamp(when)},
        "lastSGTrend": "NONE",
        "notificationHistory": {"clearedNotifications": []},
        "pumpBatteryLevelPercent": 80,
        "medicalDeviceBatteryLevelPercent": 80,
        "reservoirLevelPercent": 40,
        "reservoirRemainingUnits": 80.0,
        "reservoirAmount": 40,
        "pumpCommunicationState": True,
        "conduitInRange": True,
        "conduitMedicalDeviceInRange": True,
        "conduitSensorInRange": True,
    }
    payload.update(extra)
    return payload


def test_coordinator_skips_reconnect_cache_then_accepts_same_value():
    async def scenario():
        now = _now()
        harness = Harness()
        harness.client.fetch_error = RuntimeError("carelink down")
        first_seen = now - timedelta(minutes=7)
        harness.set_phone("120 mg/dL", first_seen)
        first = await harness.update()
        assert first[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert first[SENSOR_KEY_LASTSG_MGDL] == 120

        harness.set_phone("--- mg/dL", now, text="Reconnecting to pump…")
        disconnected = await harness.update()
        assert harness.coordinator._phone_awaiting_settle is True
        assert disconnected[SENSOR_KEY_LASTSG_MGDL] == 120

        reconnect_at = _now() - timedelta(seconds=8)
        harness.set_phone("120 mg/dL", reconnect_at)
        skipped = await harness.update()
        assert harness.coordinator._phone_awaiting_settle is True
        assert skipped[SENSOR_KEY_LASTSG_MGDL] == 120
        assert skipped[SENSOR_KEY_LASTSG_TIMESTAMP] != reconnect_at

        settled_at = _now() - timedelta(seconds=26)
        harness.set_phone("120 mg/dL", settled_at)
        settled = await harness.update()
        assert harness.coordinator._phone_awaiting_settle is False
        assert settled[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert settled[SENSOR_KEY_LASTSG_MGDL] == 120
        # Same glucose after more than 330 s is a genuine repeated reading,
        # not an IOB-only re-post, so the settled timestamp is accepted.
        assert settled[SENSOR_KEY_LASTSG_TIMESTAMP] == settled_at

    asyncio.run(scenario())


def test_coordinator_does_not_delay_normal_phone_updates():
    async def scenario():
        now = _now()
        harness = Harness()
        harness.client.fetch_error = RuntimeError("carelink down")
        harness.set_phone("120 mg/dL", now - timedelta(minutes=2))
        await harness.update()

        fresh = _now() - timedelta(seconds=7)
        harness.set_phone("↓ 118 mg/dL", fresh)
        updated = await harness.update()

        assert harness.coordinator._phone_awaiting_settle is False
        assert updated[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert updated[SENSOR_KEY_LASTSG_MGDL] == 118
        assert updated[SENSOR_KEY_LASTSG_TIMESTAMP] == fresh

    asyncio.run(scenario())


def test_coordinator_hybrid_waits_for_reconnect_settle():
    async def scenario():
        now = _now()
        harness = Harness(**{CONF_PHONE_HYBRID_MODE: True})
        carelink_at = now - timedelta(minutes=6)
        harness.client.payload = {"patientData": _carelink(120, carelink_at)}
        harness.set_phone("--- mg/dL", now, text="Connecting")
        disconnected = await harness.update()
        assert disconnected[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert harness.coordinator._phone_awaiting_settle is True

        harness.set_phone("↓ 105 mg/dL", _now() - timedelta(seconds=6))
        skipped = await harness.update()
        assert skipped[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert skipped[SENSOR_KEY_LASTSG_MGDL] == 120

        settled_at = _now() - timedelta(seconds=26)
        harness.set_phone("↓ 105 mg/dL", settled_at)
        settled = await harness.update()
        assert settled[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert settled[SENSOR_KEY_LASTSG_MGDL] == 105

    asyncio.run(scenario())


def test_coordinator_keeps_last_pump_levels_when_disconnected_payload_is_zero():
    async def scenario():
        now = _now()
        harness = Harness()
        harness.client.payload = {"patientData": _carelink(120, now - timedelta(minutes=1))}
        connected = await harness.update()
        assert connected[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
        assert connected[SENSOR_KEY_RESERVOIR_LEVEL] == 40

        harness.client.payload = {
            "patientData": _carelink(
                120,
                now - timedelta(minutes=1),
                pumpBatteryLevelPercent=0,
                medicalDeviceBatteryLevelPercent=0,
                reservoirLevelPercent=0,
                reservoirRemainingUnits=0,
                reservoirAmount=0,
                pumpCommunicationState=False,
                conduitInRange=False,
                conduitMedicalDeviceInRange=False,
                conduitSensorInRange=False,
                activeInsulin={},
            )
        }
        held = await harness.update()
        assert held[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
        assert held[SENSOR_KEY_RESERVOIR_LEVEL] == 40
        assert held[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] == 80

    asyncio.run(scenario())


def test_coordinator_disconnected_zeros_without_history_are_unavailable():
    async def scenario():
        now = _now()
        harness = Harness()
        harness.client.payload = {
            "patientData": _carelink(
                120,
                now - timedelta(minutes=1),
                pumpBatteryLevelPercent=0,
                medicalDeviceBatteryLevelPercent=0,
                reservoirLevelPercent=0,
                reservoirRemainingUnits=0,
                reservoirAmount=0,
                pumpCommunicationState=False,
                conduitInRange=False,
                conduitMedicalDeviceInRange=False,
                activeInsulin={},
            )
        }
        result = await harness.update()
        assert result[SENSOR_KEY_PUMP_BATTERY_LEVEL] is None
        assert result[SENSOR_KEY_RESERVOIR_LEVEL] is None
        assert result[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] is None

    asyncio.run(scenario())


def test_coordinator_keeps_genuine_connected_zero_reservoir():
    async def scenario():
        now = _now()
        harness = Harness()
        harness.client.payload = {
            "patientData": _carelink(
                120,
                now - timedelta(minutes=1),
                pumpBatteryLevelPercent=75,
                medicalDeviceBatteryLevelPercent=75,
                reservoirLevelPercent=0,
                reservoirRemainingUnits=0,
                reservoirAmount=0,
                pumpCommunicationState=True,
                conduitInRange=True,
            )
        }
        result = await harness.update()
        assert result[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 75
        assert result[SENSOR_KEY_RESERVOIR_LEVEL] == 0
        assert result[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] == 0

    asyncio.run(scenario())
