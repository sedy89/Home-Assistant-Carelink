"""Glucose history attributes merge CareLink sgs with live phone readings."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from custom_components.carelink.glucose_history import (
    GLUCOSE_HISTORY_COVER_MS,
    history_as_mmol,
    merge_glucose_history,
    mgdl_to_mmol,
)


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
        __import__("pathlib").Path(__file__).resolve().parents[1]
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
    CONF_PHONE_HYBRID_MODE,
    CONF_PHONE_NOTIFICATION_ENTITY,
    DATA_SOURCE_CARELINK,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    DOMAIN,
    SENSOR_KEY_DATA_SOURCE,
    SENSOR_KEY_LASTSG_MGDL,
    SENSOR_KEY_LASTSG_MMOL,
    SENSOR_KEY_LASTSG_TIMESTAMP,
)

PHONE_ENTITY = "sensor.phone_last_notification"
PACKAGE = "com.medtronic.diabetes.minimedmobile.eu"
MGDL_ATTRS = f"{SENSOR_KEY_LASTSG_MGDL}_attributes"
MMOL_ATTRS = f"{SENSOR_KEY_LASTSG_MMOL}_attributes"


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
    def __init__(self, *, fallback=True, hybrid=False):
        self.client = _Client()
        self.states = _States()
        data = {}
        if fallback:
            data = {
                CONF_PHONE_NOTIFICATION_ENTITY: PHONE_ENTITY,
                CONF_FALLBACK_STALE_MINUTES: 12,
                CONF_PHONE_HYBRID_MODE: hybrid,
            }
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

    def set_phone(self, title, text, when):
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


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000-00:00")


def _sg(mgdl, when, sensor_state="NO_ERROR_MESSAGE"):
    point = {"timestamp": _stamp(when), "sg": mgdl}
    if sensor_state is not None:
        point["sensorState"] = sensor_state
    return point


def _carelink(points, when=None, timezone_name="UTC"):
    stamp_at = when
    if stamp_at is None:
        parsed = []
        for point in points:
            timestamp = point.get("timestamp") if isinstance(point, dict) else None
            if not isinstance(timestamp, str):
                continue
            try:
                parsed.append(
                    datetime.fromisoformat(timestamp.replace(".000-00:00", "+00:00"))
                )
            except ValueError:
                continue
        stamp_at = max(parsed) if parsed else datetime.now(timezone.utc)
    payload = {
        "clientTimeZoneName": timezone_name,
        "lastConduitDateTime": _stamp(stamp_at) if stamp_at else "",
        "sgs": list(points),
        "activeInsulin": {"amount": 1.0, "datetime": _stamp(stamp_at)}
        if stamp_at
        else {},
        "lastSGTrend": "NONE",
        "pumpBatteryLevelPercent": 80,
        "reservoirRemainingUnits": 40,
        "medicalDeviceInformation": {"modelNumber": "780G"},
        "markers": [],
    }
    return payload


def _history(data, mmol=False):
    attrs = data[MMOL_ATTRS] if mmol else data[MGDL_ATTRS]
    return attrs["glucose_history"]


def _assert_sorted(history):
    stamps = [point[0] for point in history]
    assert stamps == sorted(stamps)
    assert len(stamps) == len(set(stamps))


def test_merge_keeps_newer_phone_points_and_uncovered_gaps():
    now_ms = 1_000_000_000_000
    carelink = [
        (now_ms - 20 * 60 * 1000, 110),
        (now_ms - 10 * 60 * 1000, 120),
    ]
    phone = [
        (now_ms - 20 * 60 * 1000 + 30_000, 111),
        (now_ms - 15 * 60 * 1000, 115),
        (now_ms - 4 * 60 * 1000, 130),
    ]
    merged = merge_glucose_history(carelink, phone, now_ms)
    assert merged == [
        [now_ms - 20 * 60 * 1000, 110],
        [now_ms - 15 * 60 * 1000, 115],
        [now_ms - 10 * 60 * 1000, 120],
        [now_ms - 4 * 60 * 1000, 130],
    ]
    assert GLUCOSE_HISTORY_COVER_MS == 180_000


def test_mmol_history_rounds_to_one_decimal():
    assert mgdl_to_mmol(120) == 6.7
    assert history_as_mmol([[1, 120], [2, 100]]) == [[1, 6.7], [2, 5.5]]
    assert isinstance(history_as_mmol([[1, 120]])[0][1], float)


def test_carelink_sgs_extraction_skips_invalid_points_and_prunes_old_ones():
    async def scenario():
        now = _now()
        old = now - timedelta(hours=7)
        first = now - timedelta(minutes=20)
        second = now - timedelta(minutes=10)
        latest = now - timedelta(minutes=2)
        harness = Harness(fallback=False)
        harness.client.payload = _carelink(
            [
                _sg(140, latest),
                _sg(0, now - timedelta(minutes=15)),
                {"timestamp": "not-a-timestamp", "sg": 99},
                _sg(118, second),
                _sg(-4, now - timedelta(minutes=8)),
                _sg(90, old),
                _sg(112, first),
                {"sg": 101},
            ],
            when=latest,
        )

        data = await harness.update()
        history = _history(data)
        mmol_history = _history(data, mmol=True)

        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert history == [
            [_ms(first), 112],
            [_ms(second), 118],
            [_ms(latest), 140],
        ]
        assert mmol_history == [
            [_ms(first), mgdl_to_mmol(112)],
            [_ms(second), mgdl_to_mmol(118)],
            [_ms(latest), mgdl_to_mmol(140)],
        ]
        assert all(isinstance(point[0], int) for point in history)
        assert all(isinstance(point[1], int) for point in history)
        assert all(isinstance(point[1], float) for point in mmol_history)
        _assert_sorted(history)
        _assert_sorted(mmol_history)

    asyncio.run(scenario())


def test_carelink_timestamps_use_the_pump_timezone():
    async def scenario():
        zone = ZoneInfo("Europe/Berlin")
        local_now = datetime.now(zone).replace(microsecond=0)
        earlier = local_now - timedelta(minutes=10)
        latest = local_now - timedelta(minutes=2)
        harness = Harness(fallback=False)
        harness.client.payload = {
            "clientTimeZoneName": "W. Europe Standard Time",
            "lastConduitDateTime": earlier.strftime("%Y-%m-%dT%H:%M:%S.000-00:00"),
            "sgs": [
                {
                    "sensorState": "NO_ERROR_MESSAGE",
                    "timestamp": latest.strftime("%Y-%m-%dT%H:%M:%S.000-00:00"),
                    "sg": 126,
                },
                {
                    "sensorState": "NO_ERROR_MESSAGE",
                    "timestamp": earlier.strftime("%Y-%m-%dT%H:%M:%S.000-00:00"),
                    "sg": 121,
                },
            ],
            "lastSGTrend": "NONE",
            "markers": [],
        }

        data = await harness.update()
        history = _history(data)

        assert history == [[_ms(earlier), 121], [_ms(latest), 126]]
        parsed = data[SENSOR_KEY_LASTSG_TIMESTAMP]
        assert int(parsed.timestamp() * 1000) == _ms(latest)

    asyncio.run(scenario())


def test_phone_hybrid_appends_newer_phone_point_then_carelink_backfills():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=12)
        latest = now - timedelta(minutes=7)
        phone_at = now - timedelta(minutes=3)
        caught_up = now - timedelta(minutes=2)
        harness = Harness(fallback=True, hybrid=True)
        harness.client.payload = _carelink([_sg(118, first), _sg(122, latest)])
        data = await harness.update()
        assert data[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert _history(data) == [[_ms(first), 118], [_ms(latest), 122]]

        harness.set_phone("↑ 136 mg/dL", "Active Insulin 1.10 U", phone_at)
        hybrid = await harness.update()
        assert hybrid[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
        assert hybrid[SENSOR_KEY_LASTSG_TIMESTAMP] == phone_at
        history = _history(hybrid)
        assert history == [
            [_ms(first), 118],
            [_ms(latest), 122],
            [_ms(phone_at), 136],
        ]
        assert _history(hybrid, mmol=True)[-1] == [_ms(phone_at), mgdl_to_mmol(136)]

        harness.client.payload = _carelink(
            [_sg(118, first), _sg(122, latest), _sg(134, caught_up)]
        )
        recovered = await harness.update()
        recovered_history = _history(recovered)
        assert recovered[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert recovered_history == [
            [_ms(first), 118],
            [_ms(latest), 122],
            [_ms(caught_up), 134],
        ]
        nearby = [
            point
            for point in recovered_history
            if abs(point[0] - _ms(phone_at)) <= GLUCOSE_HISTORY_COVER_MS
        ]
        assert nearby == [[_ms(caught_up), 134]]
        _assert_sorted(recovered_history)

    asyncio.run(scenario())


def test_phone_fallback_keeps_carelink_history_then_backfills_the_gap():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=20)
        second = now - timedelta(minutes=15)
        latest = now - timedelta(minutes=10)
        phone_one = now - timedelta(minutes=7)
        phone_two = now - timedelta(minutes=3)
        harness = Harness(fallback=True)
        harness.client.payload = _carelink(
            [_sg(110, first), _sg(114, second), _sg(119, latest)]
        )
        initial = await harness.update()
        assert initial[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        prior = _history(initial)

        harness.client.fetch_error = RuntimeError("carelink down")
        harness.set_phone("↑ 128 mg/dL", "Active Insulin 1.00 U", phone_one)
        fallback = await harness.update()
        assert fallback[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        during = _history(fallback)
        assert during[:3] == prior
        assert during[-1] == [_ms(phone_one), 128]

        harness.set_phone("↑ 131 mg/dL", "Active Insulin 0.90 U", phone_two)
        later_fallback = await harness.update()
        during_later = _history(later_fallback)
        assert during_later[:3] == prior
        assert [_ms(phone_one), 128] in during_later
        assert during_later[-1] == [_ms(phone_two), 131]

        gap_one = now - timedelta(minutes=6)
        gap_two = now - timedelta(minutes=4)
        recovered_at = now - timedelta(minutes=1)
        harness.client.fetch_error = None
        harness.client.payload = _carelink(
            [
                _sg(110, first),
                _sg(114, second),
                _sg(119, latest),
                _sg(124, gap_one),
                _sg(129, gap_two),
                _sg(133, recovered_at),
            ]
        )
        recovered = await harness.update()
        history = _history(recovered)
        mmol_history = _history(recovered, mmol=True)
        assert recovered[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
        assert history == [
            [_ms(first), 110],
            [_ms(second), 114],
            [_ms(latest), 119],
            [_ms(gap_one), 124],
            [_ms(gap_two), 129],
            [_ms(recovered_at), 133],
        ]
        assert mmol_history == [
            [_ms(stamp), mgdl_to_mmol(value)]
            for stamp, value in (
                (first, 110),
                (second, 114),
                (latest, 119),
                (gap_one, 124),
                (gap_two, 129),
                (recovered_at, 133),
            )
        ]
        _assert_sorted(history)

    asyncio.run(scenario())


def test_iob_only_phone_reposts_do_not_duplicate_history_points():
    async def scenario():
        now = _now()
        first = now - timedelta(minutes=8)
        harness = Harness(fallback=True)
        harness.client.fetch_error = RuntimeError("carelink down")
        harness.set_phone("↑ 210 mg/dL", "Active Insulin 1.20 U", first)
        initial = await harness.update()
        assert initial[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
        assert initial[SENSOR_KEY_LASTSG_TIMESTAMP] == first
        assert _history(initial) == [[_ms(first), 210]]

        repost = first + timedelta(minutes=2, seconds=37)
        harness.set_phone("↓ 210 mg/dL", "Active Insulin 1.05 U", repost)
        held = await harness.update()
        assert held[SENSOR_KEY_LASTSG_MGDL] == 210
        assert held[SENSOR_KEY_LASTSG_TIMESTAMP] == first
        assert _history(held) == [[_ms(first), 210]]
        assert _history(held, mmol=True) == [[_ms(first), mgdl_to_mmol(210)]]

        ready = first + timedelta(seconds=330)
        harness.set_phone("↑ 210 mg/dL", "Active Insulin 0.95 U", ready)
        advanced = await harness.update()
        assert advanced[SENSOR_KEY_LASTSG_TIMESTAMP] == ready
        assert _history(advanced) == [[_ms(first), 210], [_ms(ready), 210]]

    asyncio.run(scenario())
