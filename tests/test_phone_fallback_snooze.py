"""Coordinator tests for snooze-aware simulated phone-fallback alerts."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

from custom_components.carelink.const import (
    CLIENT,
    CONF_FALLBACK_HIGH_LIMIT_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
    CONF_FALLBACK_LOW_LIMIT_ENTITY,
    CONF_FALLBACK_LOW_SNOOZE_MINUTES,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_PHONE_HYBRID_MODE,
    CONF_PHONE_NOTIFICATION_ENTITY,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    DOMAIN,
    SENSOR_KEY_ACTIVE_NOTIFICATION,
    SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS,
    SENSOR_KEY_DATA_SOURCE,
)
from custom_components.carelink.phone_fallback import SIMULATED_HIGH_ID, SIMULATED_LOW_ID

PHONE_ENTITY = "sensor.phone_last_notification"
HIGH_LIMIT_ENTITY = "sensor.high_glucose_limit"
LOW_LIMIT_ENTITY = "number.low_glucose_limit"
HIGH_SNOOZE_ENTITY = "input_number.high_alert_snooze"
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
            CONF_FALLBACK_HIGH_LIMIT_ENTITY: HIGH_LIMIT_ENTITY,
            CONF_FALLBACK_LOW_LIMIT_ENTITY: LOW_LIMIT_ENTITY,
            CONF_FALLBACK_HIGH_SNOOZE_MINUTES: 40,
            CONF_FALLBACK_LOW_SNOOZE_MINUTES: 15,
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
        self.states._states[HIGH_LIMIT_ENTITY] = _State("180")
        self.states._states[LOW_LIMIT_ENTITY] = _State("70")

    def set_phone(self, title, when):
        self.states._states[PHONE_ENTITY] = _State(
            title,
            {
                "package": PACKAGE,
                "android.title": title,
                "android.text": "",
                "channel_id": "STATUS_CHANNEL_ID_1",
                "is_ongoing": True,
                "post_time": int(when.timestamp() * 1000),
            },
        )

    def set_state(self, entity_id, value):
        self.states._states[entity_id] = _State(value)

    async def update(self):
        data = await self.coordinator._async_update_data()
        self.coordinator.data = data
        return data


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _carelink(mgdl, when, *, alarm_id=None, alarm_at=None):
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
    }
    if alarm_id is not None and alarm_at is not None:
        payload["lastAlarm"] = {
            "dateTime": _stamp(alarm_at),
            "faultId": alarm_id,
            "GUID": "alarm-guid",
        }
    return payload


def test_coordinator_records_pump_high_alarm_and_suppresses_fallback_duplicate():
    async def scenario():
        now = _now()
        harness = Harness()
        alarm_at = now - timedelta(minutes=6)
        harness.client.payload = {
            "patientData": _carelink(190, now - timedelta(minutes=2), alarm_id=816, alarm_at=alarm_at)
        }
        harness.set_phone("↑ 210 mg/dL", now - timedelta(minutes=1))
        carelink = await harness.update()
        assert carelink[SENSOR_KEY_DATA_SOURCE] != DATA_SOURCE_PHONE_FALLBACK
        assert harness.coordinator._last_alert_ts["high"] is not None

        harness.client.fetch_error = RuntimeError("carelink down")
        fallback = await harness.update()
        assert fallback[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert fallback[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
        assert fallback[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}

    asyncio.run(scenario())


def test_coordinator_records_pump_low_alarm_and_suppresses_fallback_duplicate():
    async def scenario():
        now = _now()
        harness = Harness()
        alarm_at = now - timedelta(minutes=6)
        harness.client.payload = {
            "patientData": _carelink(65, now - timedelta(minutes=2), alarm_id=803, alarm_at=alarm_at)
        }
        harness.set_phone("↓ 64 mg/dL", now - timedelta(minutes=1))
        await harness.update()
        assert harness.coordinator._last_alert_ts["low"] is not None

        harness.client.fetch_error = RuntimeError("carelink down")
        fallback = await harness.update()
        assert fallback[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert fallback[SENSOR_KEY_ACTIVE_NOTIFICATION] is None

    asyncio.run(scenario())


def test_coordinator_fires_simulated_alert_then_clears_during_snooze():
    async def scenario():
        now = _now()
        harness = Harness()
        harness.client.fetch_error = RuntimeError("carelink down")
        harness.set_phone("↑ 210 mg/dL", now - timedelta(minutes=1))

        first = await harness.update()
        second = await harness.update()

        assert first[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
        assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_HIGH_ID
        assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["snooze_minutes"] == 40
        assert second[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
        assert second[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}

    asyncio.run(scenario())


def test_coordinator_snooze_entity_overrides_numeric_default():
    async def scenario():
        now = _now()
        harness = Harness(**{CONF_FALLBACK_HIGH_SNOOZE_ENTITY: HIGH_SNOOZE_ENTITY})
        harness.set_state(HIGH_SNOOZE_ENTITY, "5")
        harness.client.fetch_error = RuntimeError("carelink down")
        harness.set_phone("↑ 210 mg/dL", now - timedelta(minutes=1))

        first = await harness.update()
        harness.coordinator._last_alert_ts["high"] = now - timedelta(minutes=6)
        second = await harness.update()

        assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["snooze_minutes"] == 5
        assert second[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
        assert second[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_HIGH_ID

    asyncio.run(scenario())


def test_coordinator_invalid_snooze_entity_falls_back_to_numeric_default():
    async def scenario():
        now = _now()
        harness = Harness(**{CONF_FALLBACK_HIGH_SNOOZE_ENTITY: HIGH_SNOOZE_ENTITY})
        harness.set_state(HIGH_SNOOZE_ENTITY, "unavailable")
        harness.client.fetch_error = RuntimeError("carelink down")
        harness.set_phone("↑ 210 mg/dL", now - timedelta(minutes=1))

        first = await harness.update()
        harness.coordinator._last_alert_ts["high"] = now - timedelta(minutes=6)
        second = await harness.update()

        assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["snooze_minutes"] == 40
        assert second[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
        assert second[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}

    asyncio.run(scenario())


def test_coordinator_hybrid_never_fires_simulated_alerts():
    async def scenario():
        now = _now()
        harness = Harness(**{CONF_PHONE_HYBRID_MODE: True})
        carelink_at = now - timedelta(minutes=6)
        phone_at = now - timedelta(minutes=1)
        harness.client.payload = {"patientData": _carelink(120, carelink_at)}
        harness.set_phone("↑ 210 mg/dL", phone_at)

        result = await harness.update()

        assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        attrs = result.get(SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS) or {}
        assert attrs.get("messageId") != SIMULATED_HIGH_ID
        assert attrs.get("messageId") != SIMULATED_LOW_ID

    asyncio.run(scenario())
