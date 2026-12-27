"""Medtronic arelink integration."""
from __future__ import annotations

import copy
import logging
import re

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.util.dt import DEFAULT_TIME_ZONE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import CarelinkClient
from .glucose_history import (
    extract_carelink_sgs,
    history_as_mmol,
    merge_glucose_history,
    merge_points,
    positive_mgdl,
    prune_points,
)
from .nightscout_uploader import NightscoutUploader
from .phone_fallback import (
    PHONE_IOB_REPOST_SECONDS,
    carelink_status,
    empty_last_alert_tracker,
    fallback_settings,
    is_iob_glucose_repost,
    is_on_state,
    note_carelink_glucose_alerts,
    parse_limit,
    phone_notification_is_unparseable,
    phone_reading_is_settled,
    read_phone_reading,
    resolve_snooze_minutes,
    resolve_update,
)
from .pump_levels import (
    apply_disconnected_pump_level_guard,
    empty_pump_level_cache,
)

from .const import (
    CLIENT,
    UPLOADER,
    DOMAIN,
    SCAN_INTERVAL,
    COORDINATOR,
    UNAVAILABLE,
    DEVICE_PUMP_MODEL,
    DEVICE_PUMP_NAME,
    DEVICE_PUMP_SERIAL,
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_CONDUIT_BATTERY_LEVEL,
    SENSOR_KEY_SENSOR_BATTERY_LEVEL,
    SENSOR_KEY_SENSOR_DURATION_HOURS,
    SENSOR_KEY_SENSOR_DURATION_MINUTES,
    SENSOR_KEY_LASTSG_MGDL,
    SENSOR_KEY_LASTSG_MMOL,
    SENSOR_KEY_UPDATE_TIMESTAMP,
    SENSOR_KEY_LASTSG_TIMESTAMP,
    SENSOR_KEY_LASTSG_TREND,
    SENSOR_KEY_SG_DELTA,
    SENSOR_KEY_RESERVOIR_LEVEL,
    SENSOR_KEY_RESERVOIR_AMOUNT,
    SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
    SENSOR_KEY_ACTIVE_INSULIN,
    SENSOR_KEY_ACTIVE_INSULIN_ATTRS,
    SENSOR_KEY_LAST_ALARM,
    SENSOR_KEY_LAST_ALARM_ATTRS,
    SENSOR_KEY_ACTIVE_BASAL_PATTERN,
    SENSOR_KEY_AVG_GLUCOSE_MMOL,
    SENSOR_KEY_AVG_GLUCOSE_MGDL,
    SENSOR_KEY_BELOW_HYPO_LIMIT,
    SENSOR_KEY_ABOVE_HYPER_LIMIT,
    SENSOR_KEY_TIME_IN_RANGE,
    SENSOR_KEY_MAX_AUTO_BASAL_RATE,
    SENSOR_KEY_SG_BELOW_LIMIT,
    SENSOR_KEY_LAST_MEAL_MARKER,
    SENSOR_KEY_LAST_MEAL_MARKER_ATTRS,
    SENSOR_KEY_ACTIVE_NOTIFICATION,
    SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS,
    SENSOR_KEY_LAST_INSULIN_MARKER,
    SENSOR_KEY_LAST_INSULIN_MARKER_ATTRS,
    SENSOR_KEY_LAST_AUTO_BASAL_DELIVERY_MARKER,
    SENSOR_KEY_LAST_AUTO_BASAL_DELIVERY_MARKER_ATTRS,
    SENSOR_KEY_LAST_AUTO_MODE_STATUS_MARKER,
    SENSOR_KEY_LAST_AUTO_MODE_STATUS_MARKER_ATTRS,
    SENSOR_KEY_LAST_LOW_GLUCOSE_SUSPENDED_MARKER,
    SENSOR_KEY_LAST_LOW_GLUCOSE_SUSPENDED_MARKER_ATTRS,
    BINARY_SENSOR_KEY_PUMP_COMM_STATE,
    BINARY_SENSOR_KEY_SENSOR_COMM_STATE,
    BINARY_SENSOR_KEY_CONDUIT_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE,
    SENSOR_KEY_CLIENT_TIMEZONE,
    SENSOR_KEY_APP_MODEL_TYPE,
    SENSOR_KEY_MEDICAL_DEVICE_MANUFACTURER,
    SENSOR_KEY_MEDICAL_DEVICE_MODEL_NUMBER,
    SENSOR_KEY_MEDICAL_DEVICE_HARDWARE_REVISION,
    SENSOR_KEY_MEDICAL_DEVICE_FIRMWARE_REVISION,
    SENSOR_KEY_MEDICAL_DEVICE_SYSTEM_ID,
    SENSOR_KEY_DATA_SOURCE,
    DATA_SOURCE_CARELINK,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    MS_TIMEZONE_TO_IANA_MAP,
    SENSOR_KEY_TIME_TO_NEXT_CALIB_HOURS,
    carelink_message_id,
)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

_LOGGER = logging.getLogger(__name__)
# Ignore active-insulin noise below a twentieth of a unit.
_MIN_ESTIMATED_BOLUS_U = 0.05
# An unchanged phone SGV is an IOB re-post until a genuine next 5-minute
# flat CGM reading can arrive. 330 s is 5.5 minutes.
_FALLBACK_SGV_UNCHANGED_SPACING_MS = PHONE_IOB_REPOST_SECONDS * 1000
# Carry CareLink battery and reservoir into fallback device status only
# while those values are younger than this.
_FALLBACK_PUMP_LEVEL_MAX_AGE = timedelta(minutes=60)
# Estimated correction boluses wait until fallback has lasted this long so
# a short CareLink delay cannot double-count a bolus CareLink later backfills.
_FALLBACK_BOLUS_MIN_DURATION = timedelta(minutes=15)


def _epoch_ms(moment: datetime) -> int:
    """UTC epoch milliseconds for a datetime."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def _non_negative_number(value):
    """Return a finite number >= 0 rounded to 2 decimals, or None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number < 0 or number in (float("inf"), float("-inf")):
        return None
    return round(number, 2)


def _estimated_bolus(previous, current):
    """Insulin to record when active insulin jumps during phone fallback.

    ``previous is None`` means this process has not seen a reading yet, so a
    restart must not invent a bolus for the whole current value.
    """
    if previous is None or current is None:
        return None
    delta = round(current - previous, 2)
    if delta >= _MIN_ESTIMATED_BOLUS_U:
        return delta
    return None


def convert_date_to_isodate(date):
    date_iso = re.sub(r"\.\d{3}Z$", "+00:00", date)

    return datetime.fromisoformat(date_iso).replace(tzinfo=None)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up carelink from a config entry."""

    hass.data.setdefault(DOMAIN, {})

    config = entry.data

    carelink_client = CarelinkClient(
        config["cl_refresh_token"],
        config["cl_token"],
        config["cl_client_id"],
        config["cl_client_secret"],
        config["cl_mag_identifier"],
        config["patientId"]
    )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {CLIENT: carelink_client}

    if config["nightscout_url"] and config["nightscout_api"]:
        nightscout_uploader = NightscoutUploader(
            config["nightscout_url"],
            config["nightscout_api"],
            config_path=hass.config.path(DOMAIN),
            entry_id=entry.entry_id,
        )
        hass.data.setdefault(DOMAIN, {})[entry.entry_id].update({UPLOADER: nightscout_uploader})

    coordinator = CarelinkCoordinator(hass, entry, update_interval=timedelta(seconds=config[SCAN_INTERVAL]))

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        COORDINATOR: coordinator,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when fallback options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""

    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


class CarelinkCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    def __init__(self, hass: HomeAssistant, entry, update_interval: timedelta):

        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=update_interval)

        self.uploader = None
        self.client = hass.data[DOMAIN][entry.entry_id][CLIENT]
        self.timezone = hass.config.time_zone
        self.entry = entry
        self._recent_glucose: list[tuple] = []
        self._pending_recent_data = None
        self._pending_timezone = None
        self._last_uploaded_sgv_ms = None
        self._last_uploaded_sgv_mgdl = None
        self._last_iob = None
        self._last_phone_reading = None
        self._last_phone_glucose_mgdl = None
        self._last_phone_glucose_trend = None
        self._last_phone_glucose_first_seen = None
        self._consecutive_stale_carelink_polls = 0
        self._fallback_started_at = None
        self._carelink_pump_battery = None
        self._carelink_pump_reservoir = None
        self._carelink_pump_levels_at = None
        self._carelink_glucose_history: list[tuple[int, int]] = []
        self._phone_glucose_history: list[tuple[int, int]] = []
        self._last_alert_ts = empty_last_alert_tracker()
        self._phone_awaiting_settle = False
        self._last_valid_pump_levels = empty_pump_level_cache()

        if UPLOADER in hass.data[DOMAIN][entry.entry_id]:
            self.uploader = hass.data[DOMAIN][entry.entry_id][UPLOADER]

    def _entity_state_value(self, entity_id: str):
        """Return an entity state, or None when it is not configured."""
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        return state.state

    def _entity_state(self, entity_id: str):
        """Return a Home Assistant state object for a configured entity."""
        if not entity_id:
            return None
        return self.hass.states.get(entity_id)

    def _remember_glucose(self, data: dict) -> None:
        """Keep a short history so phone fallback can compute a glucose delta."""
        timestamp = data.get(SENSOR_KEY_LASTSG_TIMESTAMP)
        glucose = data.get(SENSOR_KEY_LASTSG_MGDL)
        if timestamp is None or glucose is None:
            return
        try:
            value = float(glucose)
        except (TypeError, ValueError):
            return
        if self._recent_glucose and self._recent_glucose[-1][0] == timestamp:
            self._recent_glucose[-1] = (timestamp, value)
            return
        if self._recent_glucose:
            last_ts, last_value = self._recent_glucose[-1]
            if (
                last_value == value
                and isinstance(last_ts, datetime)
                and isinstance(timestamp, datetime)
            ):
                age = timestamp - last_ts
                if timedelta(0) < age < timedelta(seconds=PHONE_IOB_REPOST_SECONDS):
                    # IOB-only re-post: keep the first-seen timestamp.
                    return
        self._recent_glucose.append((timestamp, value))
        if len(self._recent_glucose) > 5:
            self._recent_glucose = self._recent_glucose[-5:]

    def _note_phone_reconnect_state(self, settings, now: datetime) -> None:
        """Track disconnects and clear the settle window after a stable reading."""
        if not settings.enabled:
            self._phone_awaiting_settle = False
            return
        phone_state = self._entity_state(settings.phone_notification_entity)
        active_state = self._entity_state(settings.phone_active_notifications_entity)
        if phone_notification_is_unparseable(phone_state, active_state):
            self._phone_awaiting_settle = True
            return
        if not self._phone_awaiting_settle:
            return
        live = read_phone_reading(
            phone_state,
            active_state,
            settings.stale_minutes,
            now,
            cached=None,
            awaiting_settle=False,
        )
        if live is not None and phone_reading_is_settled(live, now):
            self._phone_awaiting_settle = False

    def _cache_phone_reading(self, settings, now: datetime) -> None:
        """Keep the newest fresh phone reading, including across empty notifications."""
        if not settings.enabled:
            return
        reading = read_phone_reading(
            self._entity_state(settings.phone_notification_entity),
            self._entity_state(settings.phone_active_notifications_entity),
            settings.stale_minutes,
            now,
            cached=self._last_phone_reading,
            awaiting_settle=self._phone_awaiting_settle,
        )
        if reading is not None:
            self._last_phone_reading = reading

    def _note_phone_glucose(self, reading) -> None:
        """Remember the first-seen time of the current phone glucose value."""
        if reading is None:
            return
        if is_iob_glucose_repost(
            reading.mgdl,
            reading.timestamp,
            self._last_phone_glucose_mgdl,
            self._last_phone_glucose_first_seen,
        ):
            self._last_phone_glucose_trend = reading.trend
            return
        self._last_phone_glucose_mgdl = reading.mgdl
        self._last_phone_glucose_trend = reading.trend
        self._last_phone_glucose_first_seen = reading.timestamp

    def _note_carelink_glucose(self, data: dict) -> None:
        """Align the phone glucose tracker when CareLink delivers a newer reading."""
        if not isinstance(data, dict):
            return
        if data.get(SENSOR_KEY_DATA_SOURCE) != DATA_SOURCE_CARELINK:
            return
        timestamp = data.get(SENSOR_KEY_LASTSG_TIMESTAMP)
        glucose = data.get(SENSOR_KEY_LASTSG_MGDL)
        if not isinstance(timestamp, datetime) or glucose is None:
            return
        try:
            mgdl = int(round(float(glucose)))
        except (TypeError, ValueError):
            return
        previous = self._last_phone_glucose_first_seen
        if isinstance(previous, datetime):
            previous_utc = (
                previous if previous.tzinfo else previous.replace(tzinfo=timezone.utc)
            )
            stamp = (
                timestamp
                if timestamp.tzinfo
                else timestamp.replace(tzinfo=timezone.utc)
            )
            if stamp <= previous_utc:
                return
        self._last_phone_glucose_mgdl = mgdl
        self._last_phone_glucose_first_seen = timestamp

    def _note_carelink_poll(self, carelink_data, carelink_failed, settings, now) -> None:
        """Count consecutive stale CareLink polls. Fresh CareLink resets it."""
        if carelink_failed or not isinstance(carelink_data, dict):
            return
        status = carelink_status(carelink_data, settings.stale_minutes, now)
        if status == "ok":
            self._consecutive_stale_carelink_polls = 0
            return
        if status == "stale":
            self._consecutive_stale_carelink_polls += 1

    def _already_in_fallback(self) -> bool:
        previous = getattr(self, "data", None)
        return (
            isinstance(previous, dict)
            and previous.get(SENSOR_KEY_DATA_SOURCE) == DATA_SOURCE_PHONE_FALLBACK
        )

    def _note_fallback_episode(self, data: dict, now: datetime) -> None:
        """Track how long the current phone-fallback episode has lasted."""
        source = data.get(SENSOR_KEY_DATA_SOURCE) if isinstance(data, dict) else None
        if source == DATA_SOURCE_PHONE_FALLBACK:
            if self._fallback_started_at is None:
                self._fallback_started_at = now
            return
        self._fallback_started_at = None

    def _fallback_bolus_allowed(self, now: datetime) -> bool:
        started = self._fallback_started_at
        if started is None:
            return False
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return (moment - started) >= _FALLBACK_BOLUS_MIN_DURATION

    def _remember_carelink_pump_levels(self, recent, now: datetime) -> None:
        """Keep the last CareLink battery and reservoir Nightscout can reuse."""
        if not isinstance(recent, dict) or not recent:
            return
        battery = {}
        status = recent.get("conduitBatteryStatus")
        if status is not None:
            battery["status"] = status
        voltage = _non_negative_number(recent.get("conduitBatteryLevel"))
        if voltage is not None:
            battery["voltage"] = voltage
        percent = self._carelink_battery_percent(recent)
        if percent is not None:
            battery["percent"] = percent
        reservoir = _non_negative_number(recent.get("reservoirRemainingUnits"))
        if not battery and reservoir is None:
            return
        if battery:
            self._carelink_pump_battery = battery
        if reservoir is not None:
            self._carelink_pump_reservoir = reservoir
        self._carelink_pump_levels_at = now

    def _carelink_battery_percent(self, recent: dict):
        """Integer pump battery percent from 1 to 100, or None."""
        pump_missing = recent.get("pumpBatteryLevelPercent") in (None, "", UNAVAILABLE)
        if pump_missing:
            chosen = recent.get("medicalDeviceBatteryLevelPercent")
        else:
            pump_number = _non_negative_number(recent.get("pumpBatteryLevelPercent"))
            if pump_number == 0:
                chosen = recent.get("medicalDeviceBatteryLevelPercent")
            elif pump_number is None:
                return None
            else:
                chosen = recent.get("pumpBatteryLevelPercent")
        number = _non_negative_number(chosen)
        if number is None:
            return None
        percent = int(round(number))
        if abs(number - percent) > 1e-9:
            return None
        if 1 <= percent <= 100:
            return percent
        return None

    def _fallback_pump_levels(self, now: datetime):
        """Return cached CareLink battery and reservoir when they are recent."""
        stamped = self._carelink_pump_levels_at
        if stamped is None:
            return None, None
        if stamped.tzinfo is None:
            stamped = stamped.replace(tzinfo=timezone.utc)
        moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        if (moment - stamped) >= _FALLBACK_PUMP_LEVEL_MAX_AGE:
            return None, None
        return self._carelink_pump_battery, self._carelink_pump_reservoir

    def _log_source_change(self, data: dict) -> None:
        """Log a source switch without glucose values or account details."""
        source = data.get(SENSOR_KEY_DATA_SOURCE)
        previous_data = getattr(self, "data", None)
        previous = previous_data.get(SENSOR_KEY_DATA_SOURCE) if isinstance(previous_data, dict) else None
        if source == DATA_SOURCE_PHONE_FALLBACK and previous != DATA_SOURCE_PHONE_FALLBACK:
            _LOGGER.info(
                "CareLink glucose is unavailable or stale; using phone notification fallback"
            )
        elif source == DATA_SOURCE_PHONE_HYBRID and previous != DATA_SOURCE_PHONE_HYBRID:
            _LOGGER.info(
                "Phone glucose is newer than CareLink; using live hybrid merge"
            )
        elif source == DATA_SOURCE_CARELINK and previous == DATA_SOURCE_PHONE_FALLBACK:
            _LOGGER.info(
                "CareLink glucose is fresh again; phone notification fallback stopped"
            )
        elif source == DATA_SOURCE_CARELINK and previous == DATA_SOURCE_PHONE_HYBRID:
            _LOGGER.info(
                "CareLink glucose caught up; live hybrid merge stopped"
            )

    async def _async_update_data(self):
        """Fetch CareLink, then use the phone fallback only while it is down or stale."""
        settings = fallback_settings(self.entry.data, self.entry.options)
        simulate = is_on_state(self._entity_state_value(settings.simulate_entity))
        carelink_data = None
        carelink_failed = False

        if simulate:
            carelink_failed = True
        else:
            try:
                carelink_data = await self._async_fetch_carelink_data()
            except Exception as err:
                _LOGGER.debug("CareLink update failed: %s", err)
                if not settings.enabled:
                    raise
                carelink_failed = True

        previous_data = getattr(self, "data", None)
        if not isinstance(previous_data, dict):
            previous_data = None

        now = datetime.now(timezone.utc)
        self._note_phone_reconnect_state(settings, now)
        self._cache_phone_reading(settings, now)
        self._note_carelink_poll(carelink_data, carelink_failed, settings, now)
        if not carelink_failed and isinstance(carelink_data, dict):
            note_carelink_glucose_alerts(self._last_alert_ts, carelink_data)
        if (
            not carelink_failed
            and isinstance(carelink_data, dict)
            and isinstance(self._pending_recent_data, dict)
        ):
            self._remember_carelink_pump_levels(self._pending_recent_data, now)
            self._remember_carelink_glucose_history(self._pending_recent_data, now)

        try:
            data = resolve_update(
                carelink_data,
                carelink_failed=carelink_failed,
                fallback=settings,
                phone_state=self._entity_state(settings.phone_notification_entity),
                active_state=self._entity_state(
                    settings.phone_active_notifications_entity
                ),
                high_limit=parse_limit(
                    self._entity_state_value(settings.high_limit_entity)
                ),
                low_limit=parse_limit(
                    self._entity_state_value(settings.low_limit_entity)
                ),
                previous_data=previous_data,
                previous_readings=list(self._recent_glucose),
                now=now,
                cached_reading=self._last_phone_reading,
                previous_phone_mgdl=self._last_phone_glucose_mgdl,
                previous_phone_first_seen=self._last_phone_glucose_first_seen,
                consecutive_stale_polls=self._consecutive_stale_carelink_polls,
                already_in_fallback=self._already_in_fallback(),
                high_snooze_minutes=resolve_snooze_minutes(
                    self._entity_state_value(settings.high_snooze_entity),
                    settings.high_snooze_minutes,
                ),
                low_snooze_minutes=resolve_snooze_minutes(
                    self._entity_state_value(settings.low_snooze_entity),
                    settings.low_snooze_minutes,
                ),
                last_alert_ts=self._last_alert_ts,
                phone_awaiting_settle=self._phone_awaiting_settle,
            )
        except Exception:
            _LOGGER.debug("Phone notification fallback could not be applied", exc_info=True)
            if carelink_failed or carelink_data is None:
                if carelink_failed and not simulate:
                    raise
                raise UpdateFailed("CareLink data is unavailable") from None
            data = carelink_data

        if data is None:
            raise UpdateFailed("CareLink data is unavailable")

        self._note_fallback_episode(data, now)
        self._note_phone_glucose(self._last_phone_reading)
        self._note_carelink_glucose(data)
        await self._async_publish_nightscout(data)
        self._log_source_change(data)
        self._remember_glucose(data)
        self._remember_phone_glucose_history(data, now)
        self._attach_glucose_history(data, now)
        return data

    def _nightscout_zone(self):
        """Timezone used for fallback Nightscout timestamps."""
        if self._pending_timezone is not None:
            return self._pending_timezone
        try:
            return ZoneInfo(str(self.timezone or "UTC"))
        except Exception:
            return ZoneInfo("UTC")

    def _remember_iob(self, data: dict) -> None:
        """Keep the latest known active insulin, including decreases."""
        iob = _non_negative_number(data.get(SENSOR_KEY_ACTIVE_INSULIN))
        if iob is not None:
            self._last_iob = iob

    def _remember_carelink_glucose_history(self, recent, now: datetime) -> None:
        """Merge the latest CareLink ``sgs`` into the 6-hour history buffer."""
        sgs = recent.get("sgs") if isinstance(recent, dict) else None
        incoming = extract_carelink_sgs(sgs, self._carelink_sg_epoch_ms)
        if incoming:
            self._carelink_glucose_history = merge_points(
                self._carelink_glucose_history, incoming
            )
        try:
            now_ms = _epoch_ms(now)
        except (OverflowError, OSError, ValueError):
            return
        self._carelink_glucose_history = prune_points(
            self._carelink_glucose_history, now_ms
        )

    def _remember_phone_glucose_history(self, data: dict, now: datetime) -> None:
        """Keep live phone readings using the resolved glucose timestamp."""
        if not isinstance(data, dict):
            return
        source = data.get(SENSOR_KEY_DATA_SOURCE)
        if source not in (DATA_SOURCE_PHONE_HYBRID, DATA_SOURCE_PHONE_FALLBACK):
            try:
                self._phone_glucose_history = prune_points(
                    self._phone_glucose_history, _epoch_ms(now)
                )
            except (OverflowError, OSError, ValueError):
                pass
            return
        stamp = data.get(SENSOR_KEY_LASTSG_TIMESTAMP)
        mgdl = positive_mgdl(data.get(SENSOR_KEY_LASTSG_MGDL))
        if not isinstance(stamp, datetime) or mgdl is None:
            return
        try:
            ts_ms = _epoch_ms(stamp)
            now_ms = _epoch_ms(now)
        except (OverflowError, OSError, ValueError):
            return
        existing = {point[0] for point in self._phone_glucose_history}
        if ts_ms not in existing:
            self._phone_glucose_history.append((ts_ms, mgdl))
        self._phone_glucose_history = prune_points(self._phone_glucose_history, now_ms)

    def _attach_glucose_history(self, data: dict, now: datetime) -> None:
        """Expose merged ``glucose_history`` on both glucose sensor attributes."""
        if not isinstance(data, dict):
            return
        try:
            now_ms = _epoch_ms(now)
        except (OverflowError, OSError, ValueError):
            now_ms = _epoch_ms(datetime.now(timezone.utc))
        history_mgdl = merge_glucose_history(
            self._carelink_glucose_history,
            self._phone_glucose_history,
            now_ms,
        )
        history_mmol = history_as_mmol(history_mgdl)
        for key, history in (
            (SENSOR_KEY_LASTSG_MGDL, history_mgdl),
            (SENSOR_KEY_LASTSG_MMOL, history_mmol),
        ):
            attr_key = f"{key}_attributes"
            attributes = dict(data.get(attr_key) or {})
            attributes["glucose_history"] = history
            data[attr_key] = attributes

    def _carelink_sg_epoch_ms(self, timestamp) -> int | None:
        """UTC epoch milliseconds for a CareLink SG timestamp string."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            return None
        try:
            naive = convert_date_to_isodate(timestamp)
        except (TypeError, ValueError):
            return None
        zone = self._pending_timezone
        if zone is None:
            zone = timezone.utc
        try:
            return _epoch_ms(naive.replace(tzinfo=zone))
        except (OverflowError, OSError, ValueError):
            return None

    def _note_carelink_uploaded_sgv(self, data: dict, recent) -> None:
        """Track the newest CareLink SGV timestamp posted to Nightscout."""
        newest = None
        sgs = recent.get("sgs") if isinstance(recent, dict) else None
        if isinstance(sgs, list):
            for sg in sgs:
                if not isinstance(sg, dict):
                    continue
                ts_ms = self._carelink_sg_epoch_ms(sg.get("timestamp"))
                if ts_ms is None:
                    continue
                if newest is None or ts_ms > newest:
                    newest = ts_ms
        stamp = data.get(SENSOR_KEY_LASTSG_TIMESTAMP) if isinstance(data, dict) else None
        # Hybrid overlays a newer phone timestamp onto CareLink data. Track
        # the CareLink SGV that was actually uploaded, not the phone overlay.
        source = data.get(SENSOR_KEY_DATA_SOURCE) if isinstance(data, dict) else None
        if source != DATA_SOURCE_PHONE_HYBRID and isinstance(stamp, datetime):
            try:
                stamp_ms = _epoch_ms(stamp)
            except (OverflowError, OSError, ValueError):
                stamp_ms = None
            if stamp_ms is not None and (newest is None or stamp_ms > newest):
                newest = stamp_ms
        if newest is None:
            return
        if self._last_uploaded_sgv_ms is None or newest > self._last_uploaded_sgv_ms:
            self._last_uploaded_sgv_ms = newest
            glucose = None
            if source != DATA_SOURCE_PHONE_HYBRID and isinstance(data, dict):
                glucose = data.get(SENSOR_KEY_LASTSG_MGDL)
            if glucose is None and isinstance(sgs, list) and sgs:
                newest_sg = None
                newest_sg_ms = None
                for sg in sgs:
                    if not isinstance(sg, dict):
                        continue
                    ts_ms = self._carelink_sg_epoch_ms(sg.get("timestamp"))
                    if ts_ms is None:
                        continue
                    if newest_sg_ms is None or ts_ms > newest_sg_ms:
                        newest_sg_ms = ts_ms
                        newest_sg = sg
                if newest_sg is not None:
                    glucose = newest_sg.get("sg")
            try:
                self._last_uploaded_sgv_mgdl = (
                    int(round(float(glucose))) if glucose is not None else None
                )
            except (TypeError, ValueError):
                self._last_uploaded_sgv_mgdl = None

    def _fallback_sgv_allowed(self, ts_ms: int, mgdl=None) -> bool:
        """Allow a phone SGV unless it is stale or an unchanged IOB re-post.

        A phone timestamp that is not newer than the last uploaded SGV is
        never posted. The same mg/dL as that last upload waits 330 s so an
        IOB-only re-post cannot land in Nightscout ahead of the real next
        reading. A changed mg/dL uploads immediately.
        """
        last = self._last_uploaded_sgv_ms
        if last is None:
            return True
        if ts_ms <= last:
            return False
        elapsed = ts_ms - last
        current = None
        previous = self._last_uploaded_sgv_mgdl
        try:
            if mgdl is not None:
                current = int(round(float(mgdl)))
            if previous is not None:
                previous = int(round(float(previous)))
        except (TypeError, ValueError):
            current = None
            previous = None
        if current is not None and previous is not None and current == previous:
            return elapsed >= _FALLBACK_SGV_UNCHANGED_SPACING_MS
        return True

    async def _async_publish_nightscout(self, data: dict) -> None:
        """Upload after the CareLink / phone-fallback choice.

        A Nightscout error is logged and does not fail the sensor update.
        """
        if not isinstance(data, dict):
            return
        source = data.get(SENSOR_KEY_DATA_SOURCE)
        try:
            if source == DATA_SOURCE_PHONE_FALLBACK:
                await self._async_publish_phone_fallback(data)
            elif source == DATA_SOURCE_PHONE_HYBRID:
                await self._async_publish_phone_hybrid(data)
            elif source == DATA_SOURCE_CARELINK:
                await self._async_publish_carelink(data)
        except Exception:
            _LOGGER.warning("Nightscout upload failed", exc_info=True)

    async def _async_publish_carelink(self, data: dict) -> None:
        """Upload a non-empty CareLink payload the way it arrived."""
        recent = self._pending_recent_data
        if self.uploader and isinstance(recent, dict) and recent:
            try:
                await self.uploader.send_recent_data(recent, self._pending_timezone)
            except Exception:
                _LOGGER.warning("Nightscout upload failed", exc_info=True)
            else:
                try:
                    self._note_carelink_uploaded_sgv(data, recent)
                except (OverflowError, OSError, ValueError):
                    pass
        source = data.get(SENSOR_KEY_DATA_SOURCE) if isinstance(data, dict) else None
        if source == DATA_SOURCE_PHONE_HYBRID:
            recent = self._pending_recent_data
            amount = None
            if isinstance(recent, dict):
                insulin = recent.get("activeInsulin")
                if isinstance(insulin, dict):
                    amount = insulin.get("amount")
            self._remember_iob({SENSOR_KEY_ACTIVE_INSULIN: amount})
            return
        self._remember_iob(data)

    async def _async_publish_phone_hybrid(self, data: dict) -> None:
        """Upload CareLink history, then the live phone SGV and IOB.

        CareLink is still online, so real boluses stay on the CareLink path.
        Estimated correction boluses are never created in hybrid mode.
        """
        await self._async_publish_carelink(data)
        await self._async_publish_phone_fallback(data, allow_estimated_bolus=False)

    async def _async_publish_phone_fallback(
        self, data: dict, *, allow_estimated_bolus: bool = True
    ) -> None:
        """Upload the fallback glucose, live IOB, and a bolus when insulin rises.

        Device status carries ``pump.iob.bolusiob`` from the phone notification
        when active insulin is a number greater than or equal to zero.
        Recent CareLink battery and reservoir values are included when they
        are younger than 60 minutes. A missing active insulin uploads no
        device status. A fallback SGV is posted only after the source-specific
        spacing. Live IOB still uploads when it changes during that cooldown.
        An estimated bolus waits until fallback has been active for 15 minutes.
        """
        stamp = data.get(SENSOR_KEY_LASTSG_TIMESTAMP)
        glucose = data.get(SENSOR_KEY_LASTSG_MGDL)
        if not isinstance(stamp, datetime) or glucose is None:
            return
        try:
            ts_ms = _epoch_ms(stamp)
        except (OverflowError, OSError, ValueError):
            return
        iob_stamp = stamp
        insulin_attrs = data.get(SENSOR_KEY_ACTIVE_INSULIN_ATTRS)
        if isinstance(insulin_attrs, dict):
            insulin_updated = insulin_attrs.get("last_update")
            if isinstance(insulin_updated, datetime):
                iob_stamp = insulin_updated

        upload_sgv = self._fallback_sgv_allowed(ts_ms, glucose)
        new_iob = _non_negative_number(data.get(SENSOR_KEY_ACTIVE_INSULIN))
        now = datetime.now(timezone.utc)
        bolus = None
        if allow_estimated_bolus and self._fallback_bolus_allowed(now):
            bolus = _estimated_bolus(self._last_iob, new_iob)
        if not self.uploader:
            self._remember_iob(data)
            return

        zone = self._nightscout_zone()
        iob_changed = new_iob is not None and new_iob != self._last_iob
        send_iob = new_iob is not None and (upload_sgv or iob_changed)
        if not upload_sgv and not send_iob and bolus is None:
            self._remember_iob(data)
            return
        try:
            entry = None
            if upload_sgv:
                entry = self.uploader.build_fallback_sgv_entry(
                    glucose,
                    stamp,
                    data.get(SENSOR_KEY_LASTSG_TREND),
                    zone,
                    data.get(SENSOR_KEY_SG_DELTA),
                )
            treatment = None
            if bolus is not None:
                treatment = self.uploader.build_fallback_bolus_entry(
                    bolus, iob_stamp, zone
                )
            device_status = None
            if send_iob:
                battery, reservoir = self._fallback_pump_levels(now)
                device_status = self.uploader.build_fallback_device_status(
                    new_iob, iob_stamp, zone, battery=battery, reservoir=reservoir
                )
                if device_status is None:
                    raise ValueError("phone fallback active insulin was not uploadable")
            sgv_ok, treatment_ok = await self.uploader.send_fallback_reading(
                entry, treatment, device_status
            )
        except Exception:
            _LOGGER.warning("Nightscout phone fallback upload failed", exc_info=True)
            return
        if not sgv_ok or not treatment_ok:
            _LOGGER.warning("Nightscout phone fallback upload failed")
            return
        if upload_sgv:
            self._last_uploaded_sgv_ms = ts_ms
            try:
                self._last_uploaded_sgv_mgdl = int(round(float(glucose)))
            except (TypeError, ValueError):
                self._last_uploaded_sgv_mgdl = None
        self._remember_iob(data)

    async def _async_fetch_carelink_data(self):

        data = {}
        client_timezone = DEFAULT_TIME_ZONE
        self._pending_recent_data = None
        self._pending_timezone = None

        await self.client.login()
        recent_data = await self.client.get_recent_data()

        if recent_data is None:
            recent_data = dict()
        if recent_data and 'patientData' in recent_data:
            recent_data=recent_data['patientData']

        # The parser mutates alarms and markers. Keep the payload Nightscout
        # would have received before that parsing, and upload it only after
        # resolve_update has chosen the source.
        if isinstance(recent_data, dict):
            upload_payload = copy.deepcopy(recent_data)
        else:
            upload_payload = None

        _LOGGER.debug("Before Data parsing %s", recent_data)
        try:
            if recent_data is not None and "clientTimeZoneName" in recent_data:
                client_timezone = recent_data["clientTimeZoneName"]

            data[SENSOR_KEY_CLIENT_TIMEZONE] = client_timezone

            timezone_map = MS_TIMEZONE_TO_IANA_MAP.setdefault(
                client_timezone, DEFAULT_TIME_ZONE
            )

            timezone = ZoneInfo(str(timezone_map))

            _LOGGER.debug("Using timezone %s", DEFAULT_TIME_ZONE)

        except Exception as error:
            _LOGGER.error(
                "Can not set timezone to %s. The error was: %s", timezone_map, error
            )
            timezone = ZoneInfo("Europe/London")

        _LOGGER.debug("Using timezone %s", DEFAULT_TIME_ZONE)

        recent_data["lastConduitDateTime"] = recent_data.setdefault("lastConduitDateTime", "")
        recent_data["activeInsulin"] = recent_data.setdefault("activeInsulin", {})
        recent_data["therapyAlgorithmState"] = recent_data.setdefault("therapyAlgorithmState", {})
        recent_data["lastAlarm"] = recent_data.setdefault("lastAlarm", {})
        recent_data["markers"] = recent_data.setdefault("markers", [])
        recent_data["sgs"] = recent_data.setdefault("sgs", [])

        # Last Update fetch

        if recent_data["lastConduitDateTime"]:
            date_time_local = convert_date_to_isodate(recent_data["lastConduitDateTime"])
            data[SENSOR_KEY_UPDATE_TIMESTAMP] = date_time_local.replace(tzinfo=timezone)

        # Last Glucose level sensors

        current_sg = get_sg(recent_data["sgs"], 0)
        prev_sg = get_sg(recent_data["sgs"], 1)

        if current_sg and "timestamp" in current_sg:
            date_time_local = convert_date_to_isodate(current_sg["timestamp"])
            data[SENSOR_KEY_LASTSG_TIMESTAMP] = date_time_local.replace(tzinfo=timezone)
            data[SENSOR_KEY_LASTSG_MMOL] = float(round(current_sg["sg"] * 0.0555, 2))
            data[SENSOR_KEY_LASTSG_MGDL] = current_sg["sg"]
            if prev_sg:
                data[SENSOR_KEY_SG_DELTA] = (float(current_sg["sg"]) - float(prev_sg["sg"]))

        # Sensors

        data[SENSOR_KEY_PUMP_BATTERY_LEVEL] = recent_data.setdefault(
            "pumpBatteryLevelPercent", UNAVAILABLE
        )
        data[SENSOR_KEY_CONDUIT_BATTERY_LEVEL] = recent_data.setdefault(
            "conduitBatteryLevel", UNAVAILABLE
        )
        data[SENSOR_KEY_SENSOR_BATTERY_LEVEL] = recent_data.setdefault(
            "gstBatteryLevel", UNAVAILABLE
        )
        data[SENSOR_KEY_SENSOR_DURATION_HOURS] = recent_data.setdefault(
            "sensorDurationHours", UNAVAILABLE
        )
        data[SENSOR_KEY_SENSOR_DURATION_MINUTES] = recent_data.setdefault(
            "sensorDurationMinutes", UNAVAILABLE
        )
        data[SENSOR_KEY_RESERVOIR_LEVEL] = recent_data.setdefault(
            "reservoirLevelPercent", UNAVAILABLE
        )
        data[SENSOR_KEY_RESERVOIR_AMOUNT] = recent_data.setdefault(
            "reservoirAmount", UNAVAILABLE
        )
        data[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] = recent_data.setdefault(
            "reservoirRemainingUnits", UNAVAILABLE
        )
        data[SENSOR_KEY_LASTSG_TREND] = recent_data.setdefault(
            "lastSGTrend", UNAVAILABLE
        )

        data[SENSOR_KEY_TIME_TO_NEXT_CALIB_HOURS] = recent_data.setdefault(
            "timeToNextCalibHours", UNAVAILABLE
        )

        if recent_data["activeInsulin"]:
            if "amount" in recent_data["activeInsulin"]:
                # Active insulin sensor
                active_insulin = recent_data["activeInsulin"]

                amount = recent_data["activeInsulin"].setdefault(
                    "amount", UNAVAILABLE
                )
                if amount is not None and float(amount) >= 0:
                    data[SENSOR_KEY_ACTIVE_INSULIN] = round(float(amount), 2)

                    if "datetime" in active_insulin:
                        date_time_local = convert_date_to_isodate(active_insulin["datetime"])

                        data[SENSOR_KEY_ACTIVE_INSULIN_ATTRS] = {
                            "last_update": date_time_local.replace(tzinfo=timezone)
                        }

        if recent_data["lastAlarm"] and "dateTime" in recent_data["lastAlarm"]:
            # Last alarm sensor
            last_alarm = recent_data["lastAlarm"]

            date_time_local = convert_date_to_isodate(last_alarm["dateTime"])

            last_alarm["dateTime"]=date_time_local
            # Numeric and string faultIds. Does not mutate CARELINK_CODE_MAP.
            # Ported from yo-han/Home-Assistant-Carelink#134.
            last_alarm["messageId"] = carelink_message_id(last_alarm.get("faultId"))
            
            data[SENSOR_KEY_LAST_ALARM] = date_time_local.replace(tzinfo=timezone)
            data[SENSOR_KEY_LAST_ALARM_ATTRS] = last_alarm
            active_notification = get_active_notification(last_alarm, recent_data["notificationHistory"])

            if active_notification:
                data[SENSOR_KEY_ACTIVE_NOTIFICATION] = date_time_local.replace(tzinfo=timezone)
                data[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] = last_alarm
            else:
                data[SENSOR_KEY_ACTIVE_NOTIFICATION] = UNAVAILABLE
                data[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] = {}
        else:
            data[SENSOR_KEY_LAST_ALARM] = UNAVAILABLE
            data[SENSOR_KEY_LAST_ALARM_ATTRS] = {}
            data[SENSOR_KEY_ACTIVE_NOTIFICATION] = UNAVAILABLE
            data[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] = {}

        if (
            recent_data["therapyAlgorithmState"] is not None
            and "autoModeShieldState" in recent_data["therapyAlgorithmState"]
        ):
            data[SENSOR_KEY_ACTIVE_BASAL_PATTERN] = recent_data["therapyAlgorithmState"].setdefault(
                "autoModeShieldState", UNAVAILABLE
            )
        else:
            data[SENSOR_KEY_ACTIVE_BASAL_PATTERN] = UNAVAILABLE

        averageSGRaw = recent_data.setdefault("averageSG", UNAVAILABLE)
        if averageSGRaw is not None:
            data[SENSOR_KEY_AVG_GLUCOSE_MMOL] = float(
                round(averageSGRaw * 0.0555, 2)
            )
            data[SENSOR_KEY_AVG_GLUCOSE_MGDL] = averageSGRaw
        else:
            data[SENSOR_KEY_AVG_GLUCOSE_MMOL] = UNAVAILABLE
            data[SENSOR_KEY_AVG_GLUCOSE_MGDL] = UNAVAILABLE
            
        data[SENSOR_KEY_BELOW_HYPO_LIMIT] = recent_data.setdefault(
            "belowHypoLimit", UNAVAILABLE
        )
        data[SENSOR_KEY_ABOVE_HYPER_LIMIT] = recent_data.setdefault(
            "aboveHyperLimit", UNAVAILABLE
        )
        data[SENSOR_KEY_TIME_IN_RANGE] = recent_data.setdefault(
            "timeInRange", UNAVAILABLE
        )
        data[SENSOR_KEY_MAX_AUTO_BASAL_RATE] = recent_data.setdefault(
            "maxAutoBasalRate", UNAVAILABLE
        )
        data[SENSOR_KEY_SG_BELOW_LIMIT] = recent_data.setdefault(
            "sgBelowLimit", UNAVAILABLE
        )

        last_meal_marker = get_last_marker("MEAL", recent_data["markers"])

        if last_meal_marker is not None:
            data[SENSOR_KEY_LAST_MEAL_MARKER] = last_meal_marker["DATETIME"].replace(
                tzinfo=timezone
            )
            data[SENSOR_KEY_LAST_MEAL_MARKER_ATTRS] = last_meal_marker["ATTRS"]
        else:
            data[SENSOR_KEY_LAST_MEAL_MARKER] = UNAVAILABLE

        last_insuline_marker = get_last_marker("INSULIN", recent_data["markers"])

        if last_insuline_marker is not None:
            data[SENSOR_KEY_LAST_INSULIN_MARKER] = last_insuline_marker[
                "DATETIME"
            ].replace(tzinfo=timezone)
            data[SENSOR_KEY_LAST_INSULIN_MARKER_ATTRS] = last_insuline_marker["ATTRS"]
        else:
            data[SENSOR_KEY_LAST_INSULIN_MARKER] = UNAVAILABLE

        last_autobasal_marker = get_last_marker(
            "AUTO_BASAL_DELIVERY", recent_data["markers"]
        )

        if last_autobasal_marker is not None:
            data[SENSOR_KEY_LAST_AUTO_BASAL_DELIVERY_MARKER] = last_autobasal_marker[
                "DATETIME"
            ].replace(tzinfo=timezone)
            data[
                SENSOR_KEY_LAST_AUTO_BASAL_DELIVERY_MARKER_ATTRS
            ] = last_autobasal_marker["ATTRS"]
        else:
            data[SENSOR_KEY_LAST_AUTO_BASAL_DELIVERY_MARKER] = UNAVAILABLE

        last_auto_mode_status_marker = get_last_marker(
            "AUTO_MODE_STATUS", recent_data["markers"]
        )

        if last_auto_mode_status_marker is not None:
            data[
                SENSOR_KEY_LAST_AUTO_MODE_STATUS_MARKER
            ] = last_auto_mode_status_marker["DATETIME"].replace(tzinfo=timezone)
            data[
                SENSOR_KEY_LAST_AUTO_MODE_STATUS_MARKER_ATTRS
            ] = last_auto_mode_status_marker["ATTRS"]
        else:
            data[SENSOR_KEY_LAST_AUTO_MODE_STATUS_MARKER] = UNAVAILABLE

        last_low_glucose_marker = get_last_marker(
            "LOW_GLUCOSE_SUSPENDED", recent_data["markers"]
        )

        if last_low_glucose_marker is not None:
            data[
                SENSOR_KEY_LAST_LOW_GLUCOSE_SUSPENDED_MARKER
            ] = last_low_glucose_marker["DATETIME"].replace(tzinfo=timezone)
            data[
                SENSOR_KEY_LAST_LOW_GLUCOSE_SUSPENDED_MARKER_ATTRS
            ] = last_low_glucose_marker["ATTRS"]
        else:
            data[SENSOR_KEY_LAST_LOW_GLUCOSE_SUSPENDED_MARKER] = UNAVAILABLE

        # Binary Sensors

        data[BINARY_SENSOR_KEY_PUMP_COMM_STATE] = recent_data.setdefault(
            "pumpCommunicationState", UNAVAILABLE
        )
        data[BINARY_SENSOR_KEY_SENSOR_COMM_STATE] = recent_data.setdefault(
            "gstCommunicationState", UNAVAILABLE
        )
        data[BINARY_SENSOR_KEY_CONDUIT_IN_RANGE] = recent_data.setdefault(
            "conduitInRange", UNAVAILABLE
        )
        data[BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE] = recent_data.setdefault(
            "conduitMedicalDeviceInRange", UNAVAILABLE
        )
        data[BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE] = recent_data.setdefault(
            "conduitSensorInRange", UNAVAILABLE
        )

        # Device info

        data[DEVICE_PUMP_SERIAL] = recent_data.setdefault(
            "conduitSerialNumber", UNAVAILABLE
        )
        data[DEVICE_PUMP_NAME] = (
            recent_data.setdefault("firstName", "Name")
            + " "
            + recent_data.setdefault("lastName", "Unvailable")
        )
        data[DEVICE_PUMP_MODEL] = recent_data.setdefault("pumpModelNumber", UNAVAILABLE)

        data[SENSOR_KEY_APP_MODEL_TYPE] = recent_data.setdefault(
            "appModelType", UNAVAILABLE
        )

        # Add device info when available

        if "medicalDeviceInformation" in recent_data:

            data[SENSOR_KEY_MEDICAL_DEVICE_MANUFACTURER] = recent_data[
                "medicalDeviceInformation"
            ].setdefault("manufacturer", UNAVAILABLE)

            data[SENSOR_KEY_MEDICAL_DEVICE_MODEL_NUMBER] = recent_data[
                "medicalDeviceInformation"
            ].setdefault("modelNumber", UNAVAILABLE)

            data[SENSOR_KEY_MEDICAL_DEVICE_HARDWARE_REVISION] = recent_data[
                "medicalDeviceInformation"
            ].setdefault("hardwareRevision", UNAVAILABLE)

            data[SENSOR_KEY_MEDICAL_DEVICE_FIRMWARE_REVISION] = recent_data[
                "medicalDeviceInformation"
            ].setdefault("firmwareRevision", UNAVAILABLE)
            data[SENSOR_KEY_MEDICAL_DEVICE_SYSTEM_ID] = recent_data[
                "medicalDeviceInformation"
            ].setdefault("systemId", UNAVAILABLE)

        data, self._last_valid_pump_levels = apply_disconnected_pump_level_guard(
            data, recent_data, self._last_valid_pump_levels
        )

        _LOGGER.debug("_async_update_data: %s", data)

        self._pending_recent_data = upload_payload
        self._pending_timezone = timezone
        return data

def get_sg(sgs: list, pos: int) -> dict:
    """Retrieve previous sg from list"""

    try:
        array = [sg for sg in sgs if "sensorState" in sg.keys() and sg["sensorState"] == "NO_ERROR_MESSAGE"]
        sorted_array = sorted(
            array,
            key=lambda x: convert_date_to_isodate(x["timestamp"]),
            reverse=True,
        )

        if len(sorted_array) > pos:
            return sorted_array[pos]
        else:
            return None
    except Exception as error:
        _LOGGER.error(
            "the sg data could not be tracked correctly. A unknown error happened while parsing the data.",
            error,
        )
        return None

def get_active_notification(last_alarm: list, notifications: list) -> dict:
    """Retrieve active notification from notifications list"""
    try:
        filtered_array = notifications["clearedNotifications"]
        if filtered_array:
            sorted_array = sorted(
                filtered_array,
                key=lambda x: convert_date_to_isodate(x["dateTime"]),
                reverse=True,
            )
            for entry in sorted_array:
                if last_alarm["GUID"] == entry["referenceGUID"]:
                    return None
            return last_alarm
    except Exception as error:
        _LOGGER.error(
            "Check if your Carelink data contains an active notification, it seems to be missing.", error
        )
        return last_alarm

def get_last_marker(marker_type: str, markers: list) -> dict:
    """Retrieve last marker from type in 24h marker list"""

    try:
        filtered_array = [marker for marker in markers if marker["type"] == marker_type]
        sorted_array = sorted(
            filtered_array,
            key=lambda x: convert_date_to_isodate(x["timestamp"]),
            reverse=True,
        )

        last_marker = sorted_array[0]
        for k in ["version", "kind", "index", "views"]:
            last_marker.pop(k, None)
        return {
            "DATETIME": convert_date_to_isodate(last_marker["timestamp"]),
            "ATTRS": last_marker,
        }
    except (IndexError, KeyError) as index_error:
        _LOGGER.debug(
            "the marker with type '%s' could not be tracked correctly. Check if your Carelink data contains a key with the name %s, it seems to be missing.",
            marker_type,
            index_error,
        )
        return None
    except Exception as error:
        _LOGGER.error(
            "the marker with type '%s' could not be tracked correctly. A unknown error happened while parsing the data.",
            error,
        )
        return None
