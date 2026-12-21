"""Optional MiniMed Mobile notification fallback for CareLink outages.

The parser accepts a Home Assistant notification-sensor state. It does not
contain personal thresholds, device identifiers, or account data.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any

from .const import (
    BINARY_SENSOR_KEY_CONDUIT_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE,
    BINARY_SENSOR_KEY_PUMP_COMM_STATE,
    BINARY_SENSOR_KEY_SENSOR_COMM_STATE,
    CONF_FALLBACK_HIGH_LIMIT_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
    CONF_FALLBACK_LOW_LIMIT_ENTITY,
    CONF_FALLBACK_LOW_SNOOZE_ENTITY,
    CONF_FALLBACK_LOW_SNOOZE_MINUTES,
    CONF_FALLBACK_SIMULATE_ENTITY,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY,
    CONF_PHONE_HYBRID_MODE,
    CONF_PHONE_NOTIFICATION_ENTITY,
    DATA_SOURCE_CARELINK,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    DEFAULT_FALLBACK_HIGH_SNOOZE_MINUTES,
    DEFAULT_FALLBACK_LOW_SNOOZE_MINUTES,
    DEFAULT_FALLBACK_STALE_MINUTES,
    DEVICE_PUMP_MODEL,
    DEVICE_PUMP_NAME,
    DEVICE_PUMP_SERIAL,
    MAX_FALLBACK_HIGH_SNOOZE_MINUTES,
    MAX_FALLBACK_LOW_SNOOZE_MINUTES,
    MAX_FALLBACK_STALE_MINUTES,
    MIN_FALLBACK_HIGH_SNOOZE_MINUTES,
    MIN_FALLBACK_LOW_SNOOZE_MINUTES,
    MIN_FALLBACK_STALE_MINUTES,
    SENSOR_KEY_ACTIVE_INSULIN,
    SENSOR_KEY_ACTIVE_INSULIN_ATTRS,
    SENSOR_KEY_ACTIVE_NOTIFICATION,
    SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS,
    SENSOR_KEY_DATA_SOURCE,
    SENSOR_KEY_LAST_ALARM,
    SENSOR_KEY_LAST_ALARM_ATTRS,
    SENSOR_KEY_LASTSG_MGDL,
    SENSOR_KEY_LASTSG_MMOL,
    SENSOR_KEY_LASTSG_TIMESTAMP,
    SENSOR_KEY_LASTSG_TREND,
    SENSOR_KEY_SG_DELTA,
    SENSOR_KEY_UPDATE_TIMESTAMP,
)

MINIMED_PACKAGE_PREFIX = "com.medtronic.diabetes.minimedmobile"
# CareLink reports sensor glucose in mg/dL and derives mmol/L with this factor.
MGDL_TO_MMOL = 0.0555
GLUCOSE_DELTA_MAX_AGE_MINUTES = 30
# MiniMed Mobile re-posts the same glucose when only active insulin changes.
# A bumped post_time inside this window is the same measurement, not a new one.
PHONE_GLUCOSE_CYCLE_SECONDS = 270
# Same-glucose IOB re-posts stay on the first-seen timestamp until a genuine
# next 5-minute flat CGM reading can arrive. 330 s is 5.5 minutes.
PHONE_IOB_REPOST_SECONDS = 330
# Ignore a same-value prior this close when computing delta, so a 1-minute
# IOB re-post does not hide the earlier distinct reading.
GLUCOSE_DELTA_DUPLICATE_MAX_AGE = timedelta(minutes=3)
# Stale CareLink must persist across this many polls before phone fallback.
STALE_CARELINK_POLLS_BEFORE_FALLBACK = 2
# Same-glucose hybrid merge waits until CareLink lastSG is at least this old,
# so an IOB-only phone re-post cannot replace a still-current CareLink reading.
HYBRID_SAME_GLUCOSE_MIN_CARELINK_AGE = timedelta(minutes=7)
# After Bluetooth reconnects, Android may re-post the cached pre-disconnect
# notification with a fresh post_time about 10 seconds before the real
# updated reading arrives. Ignore that first valid reading until it is at
# least this old. Continuous updates that were never disconnected are not
# delayed.
PHONE_RECONNECT_SETTLE_SECONDS = 25

SIMULATED_HIGH_ALERT = "Simulated high glucose alert"
SIMULATED_LOW_ALERT = "Simulated low glucose alert"
SIMULATED_HIGH_ID = "SIMULATED_HIGH_GLUCOSE"
SIMULATED_LOW_ID = "SIMULATED_LOW_GLUCOSE"

FALLBACK_OPTION_KEYS = (
    CONF_PHONE_NOTIFICATION_ENTITY,
    CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_FALLBACK_HIGH_LIMIT_ENTITY,
    CONF_FALLBACK_LOW_LIMIT_ENTITY,
    CONF_FALLBACK_SIMULATE_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_ENTITY,
    CONF_FALLBACK_LOW_SNOOZE_ENTITY,
    CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
    CONF_FALLBACK_LOW_SNOOZE_MINUTES,
    CONF_PHONE_HYBRID_MODE,
)

ALERT_DIRECTION_HIGH = "high"
ALERT_DIRECTION_LOW = "low"

_CONNECTION_KEYS = (
    BINARY_SENSOR_KEY_PUMP_COMM_STATE,
    BINARY_SENSOR_KEY_SENSOR_COMM_STATE,
    BINARY_SENSOR_KEY_CONDUIT_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE,
)

_GLUCOSE_RE = re.compile(
    r"(?:(?P<arrows>[↑↓](?:\s*[↑↓]){0,2})\s*)?"
    r"(?P<value>\d+(?:[.,]\d+)?)"
    r"\s*"
    r"(?P<unit>mg\s*/\s*dl|mmol\s*/\s*l)\b",
    re.IGNORECASE,
)
_INSULIN_RE = re.compile(
    r"(?P<value>\d+(?:[.,]\d+)?)\s*(?P<unit>IE|U)\b",
    re.IGNORECASE,
)
_NON_READING_RE = re.compile(
    r"\b(above|below|over|under|greater|less|über|ueber|unter|superior|debajo)\b",
    re.IGNORECASE,
)
_PACKAGE_RE = re.compile(
    r"com\.medtronic\.diabetes\.minimedmobile(?:\.[A-Za-z]+)*",
    re.IGNORECASE,
)
_AFTER_PACKAGE_RE = re.compile(r"^(?:_(\d+))?(?:_(.+))?$")
_TREND_BY_ARROWS = {
    "↑": "UP",
    "↑↑": "UP_DOUBLE",
    "↑↑↑": "UP_TRIPLE",
    "↓": "DOWN",
    "↓↓": "DOWN_DOUBLE",
    "↓↓↓": "DOWN_TRIPLE",
}
_MISSING_LIMIT_STATES = {"", "unknown", "unavailable", "none", "null"}


@dataclass(frozen=True)
class FallbackSettings:
    """User-selected fallback options. Blank entity ids mean unset."""

    phone_notification_entity: str = ""
    phone_active_notifications_entity: str = ""
    stale_minutes: int = DEFAULT_FALLBACK_STALE_MINUTES
    high_limit_entity: str = ""
    low_limit_entity: str = ""
    simulate_entity: str = ""
    high_snooze_entity: str = ""
    low_snooze_entity: str = ""
    high_snooze_minutes: int = DEFAULT_FALLBACK_HIGH_SNOOZE_MINUTES
    low_snooze_minutes: int = DEFAULT_FALLBACK_LOW_SNOOZE_MINUTES
    phone_hybrid_mode: bool = False

    @property
    def enabled(self) -> bool:
        """Fallback runs only when a phone notification entity is configured."""
        return bool(self.phone_notification_entity)

    @property
    def hybrid_enabled(self) -> bool:
        """Live hybrid merge runs only with a phone entity and the toggle on."""
        return self.enabled and bool(self.phone_hybrid_mode)


@dataclass(frozen=True)
class PhoneReading:
    """One fresh numeric MiniMed Mobile status notification."""

    mgdl: int
    mmol: float
    trend: str
    active_insulin: float | None
    timestamp: datetime


def clean_fallback_options(raw: dict | None) -> dict[str, Any]:
    """Normalize fallback options stored by the config and options flows."""
    raw = raw or {}

    def text(key: str) -> str:
        value = raw.get(key, "")
        if value is None:
            return ""
        return str(value).strip()

    return {
        CONF_PHONE_NOTIFICATION_ENTITY: text(CONF_PHONE_NOTIFICATION_ENTITY),
        CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY: text(
            CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY
        ),
        CONF_FALLBACK_STALE_MINUTES: _coerce_minutes(
            raw.get(CONF_FALLBACK_STALE_MINUTES, DEFAULT_FALLBACK_STALE_MINUTES)
        ),
        CONF_FALLBACK_HIGH_LIMIT_ENTITY: text(CONF_FALLBACK_HIGH_LIMIT_ENTITY),
        CONF_FALLBACK_LOW_LIMIT_ENTITY: text(CONF_FALLBACK_LOW_LIMIT_ENTITY),
        CONF_FALLBACK_SIMULATE_ENTITY: text(CONF_FALLBACK_SIMULATE_ENTITY),
        CONF_FALLBACK_HIGH_SNOOZE_ENTITY: text(CONF_FALLBACK_HIGH_SNOOZE_ENTITY),
        CONF_FALLBACK_LOW_SNOOZE_ENTITY: text(CONF_FALLBACK_LOW_SNOOZE_ENTITY),
        CONF_FALLBACK_HIGH_SNOOZE_MINUTES: _coerce_snooze_minutes(
            raw.get(
                CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
                DEFAULT_FALLBACK_HIGH_SNOOZE_MINUTES,
            ),
            default=DEFAULT_FALLBACK_HIGH_SNOOZE_MINUTES,
            minimum=MIN_FALLBACK_HIGH_SNOOZE_MINUTES,
            maximum=MAX_FALLBACK_HIGH_SNOOZE_MINUTES,
        ),
        CONF_FALLBACK_LOW_SNOOZE_MINUTES: _coerce_snooze_minutes(
            raw.get(
                CONF_FALLBACK_LOW_SNOOZE_MINUTES,
                DEFAULT_FALLBACK_LOW_SNOOZE_MINUTES,
            ),
            default=DEFAULT_FALLBACK_LOW_SNOOZE_MINUTES,
            minimum=MIN_FALLBACK_LOW_SNOOZE_MINUTES,
            maximum=MAX_FALLBACK_LOW_SNOOZE_MINUTES,
        ),
        CONF_PHONE_HYBRID_MODE: _coerce_bool(raw.get(CONF_PHONE_HYBRID_MODE, False)),
    }


def fallback_settings(
    data: dict | None, options: dict | None = None
) -> FallbackSettings:
    """Read fallback settings. Saved options override config-entry data."""
    data = data or {}
    options = options or {}
    merged: dict[str, Any] = {}
    for key in FALLBACK_OPTION_KEYS:
        if key in options:
            merged[key] = options[key]
        elif key in data:
            merged[key] = data[key]
    cleaned = clean_fallback_options(merged)
    return FallbackSettings(
        phone_notification_entity=cleaned[CONF_PHONE_NOTIFICATION_ENTITY],
        phone_active_notifications_entity=cleaned[
            CONF_PHONE_ACTIVE_NOTIFICATIONS_ENTITY
        ],
        stale_minutes=cleaned[CONF_FALLBACK_STALE_MINUTES],
        high_limit_entity=cleaned[CONF_FALLBACK_HIGH_LIMIT_ENTITY],
        low_limit_entity=cleaned[CONF_FALLBACK_LOW_LIMIT_ENTITY],
        simulate_entity=cleaned[CONF_FALLBACK_SIMULATE_ENTITY],
        high_snooze_entity=cleaned[CONF_FALLBACK_HIGH_SNOOZE_ENTITY],
        low_snooze_entity=cleaned[CONF_FALLBACK_LOW_SNOOZE_ENTITY],
        high_snooze_minutes=cleaned[CONF_FALLBACK_HIGH_SNOOZE_MINUTES],
        low_snooze_minutes=cleaned[CONF_FALLBACK_LOW_SNOOZE_MINUTES],
        phone_hybrid_mode=cleaned[CONF_PHONE_HYBRID_MODE],
    )


def is_on_state(value: Any) -> bool:
    """Return True when a Home Assistant entity state is the string on."""
    return isinstance(value, str) and value.strip().lower() == "on"


def parse_limit(value: Any) -> float | None:
    """Return a numeric limit, or None when the entity has no number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value != value:
            return None
        return float(value)
    text = str(value).strip()
    if text.lower() in _MISSING_LIMIT_STATES:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_snooze_minutes(value: Any) -> float | None:
    """Return a non-negative snooze duration in minutes, or None if invalid."""
    parsed = parse_limit(value)
    if parsed is None or parsed < 0:
        return None
    return parsed


def resolve_snooze_minutes(entity_value: Any, default_minutes: float) -> float:
    """Use a valid snooze-entity state, otherwise the configured numeric default."""
    parsed = parse_snooze_minutes(entity_value)
    if parsed is not None:
        return parsed
    fallback = parse_snooze_minutes(default_minutes)
    if fallback is not None:
        return fallback
    return 0.0


def classify_glucose_alert(message_id: Any) -> str | None:
    """Map a CareLink or simulated messageId to ``high``, ``low``, or None."""
    if not isinstance(message_id, str):
        return None
    text = message_id.strip().upper()
    if not text:
        return None
    if "UNDER_50" in text or "LOW" in text:
        return ALERT_DIRECTION_LOW
    if "HIGH" in text:
        return ALERT_DIRECTION_HIGH
    return None


def empty_last_alert_tracker() -> dict[str, datetime | None]:
    """Return a fresh per-direction last-alert timestamp map."""
    return {ALERT_DIRECTION_HIGH: None, ALERT_DIRECTION_LOW: None}


def note_alert_timestamp(
    tracker: dict[str, datetime | None],
    direction: str | None,
    timestamp: datetime | None,
) -> None:
    """Keep the newest timestamp for one alert direction."""
    if direction not in (ALERT_DIRECTION_HIGH, ALERT_DIRECTION_LOW):
        return
    if not isinstance(timestamp, datetime):
        return
    stamp = _as_utc(timestamp)
    previous = tracker.get(direction)
    if previous is None or stamp > _as_utc(previous):
        tracker[direction] = stamp


def note_carelink_glucose_alerts(
    tracker: dict[str, datetime | None], data: dict | None
) -> None:
    """Record real pump high/low alarms from a parsed CareLink payload."""
    if not isinstance(data, dict):
        return
    for stamp_key, attr_key in (
        (SENSOR_KEY_LAST_ALARM, SENSOR_KEY_LAST_ALARM_ATTRS),
        (SENSOR_KEY_ACTIVE_NOTIFICATION, SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS),
    ):
        attributes = data.get(attr_key)
        if not isinstance(attributes, dict):
            continue
        direction = classify_glucose_alert(attributes.get("messageId"))
        if direction is None:
            continue
        stamp = data.get(stamp_key)
        if not isinstance(stamp, datetime):
            stamp = _alarm_datetime(attributes)
        note_alert_timestamp(tracker, direction, stamp)


def simulated_alert_is_due(
    now: datetime,
    last_alert_ts: datetime | None,
    snooze_minutes: float,
) -> bool:
    """True when a simulated alert may fire for this direction."""
    if snooze_minutes <= 0 or last_alert_ts is None:
        return True
    if not isinstance(last_alert_ts, datetime):
        return True
    elapsed = _as_utc(now) - _as_utc(last_alert_ts)
    return elapsed >= timedelta(minutes=snooze_minutes)


def recorded_alert_timestamp(reading_timestamp: datetime, now: datetime) -> datetime:
    """Record ``now``, or the reading time when it is not later than ``now``."""
    moment = _as_utc(now)
    if isinstance(reading_timestamp, datetime) and _as_utc(reading_timestamp) > moment:
        return moment
    return moment


def phone_reading_is_fresh(
    reading: PhoneReading | None, stale_minutes: int, now: datetime
) -> bool:
    """Return True when a parsed phone reading is still inside the stale window."""
    if reading is None:
        return False
    return _is_fresh(reading.timestamp, stale_minutes, now)


def newest_phone_reading(
    *readings: PhoneReading | None,
    stale_minutes: int,
    now: datetime,
) -> PhoneReading | None:
    """Return the newest still-fresh reading, ignoring expired cache entries."""
    valid = [
        reading
        for reading in readings
        if phone_reading_is_fresh(reading, stale_minutes, now)
    ]
    if not valid:
        return None
    return max(valid, key=lambda item: _as_utc(item.timestamp))


def classify_phone_status(phone_state: Any, active_state: Any = None) -> str:
    """Classify the phone notification as ``valid``, ``unparseable``, or ``absent``.

    Freshness is ignored here. A MiniMed status notification with no numeric
    glucose (``---``, connecting, reconnecting, updating) is unparseable even
    when a cached reading still exists.
    """
    primary = _classify_sensor_state(phone_state)
    if primary != "absent":
        return primary
    return _classify_active_notifications(active_state)


def phone_notification_is_unparseable(
    phone_state: Any, active_state: Any = None
) -> bool:
    """True when a MiniMed status notification is present without valid glucose."""
    return classify_phone_status(phone_state, active_state) == "unparseable"


def phone_reading_is_settled(
    reading: PhoneReading | None,
    now: datetime,
    settle_seconds: int = PHONE_RECONNECT_SETTLE_SECONDS,
) -> bool:
    """True when a phone reading is old enough to trust after a reconnect."""
    if reading is None or not isinstance(reading.timestamp, datetime):
        return False
    age = _as_utc(now) - _as_utc(reading.timestamp)
    return age >= timedelta(seconds=settle_seconds)


def read_phone_reading(
    phone_state: Any,
    active_state: Any,
    stale_minutes: int,
    now: datetime,
    cached: PhoneReading | None = None,
    awaiting_settle: bool = False,
) -> PhoneReading | None:
    """Return a fresh MiniMed status reading from the phone sensors.

    The active-notification sensor is consulted only when the last-notification
    sensor is missing, stale, or not a MiniMed status notification. A cached
    reading is kept when it is newer than that parse and still fresh, so a
    transient empty notification cannot fall back to a stale active-count
    snapshot.

    After a disconnected or unparseable notification, a newly arrived reading
    whose timestamp is younger than ``PHONE_RECONNECT_SETTLE_SECONDS`` is
    ignored on this poll. The previously cached reading may still be used.
    """
    primary = _reading_from_sensor_state(phone_state, stale_minutes, now)
    parsed = (
        primary
        if primary is not None
        else _reading_from_active_notifications(active_state, stale_minutes, now)
    )
    if (
        awaiting_settle
        and parsed is not None
        and not phone_reading_is_settled(parsed, now)
    ):
        parsed = None
    return newest_phone_reading(
        parsed, cached, stale_minutes=stale_minutes, now=now
    )


def is_iob_glucose_repost(
    mgdl: int,
    timestamp: datetime,
    previous_mgdl: int | float | None,
    previous_first_seen: datetime | None,
    cycle_seconds: int = PHONE_IOB_REPOST_SECONDS,
) -> bool:
    """True when the same glucose was re-posted before a new reading cycle."""
    if previous_mgdl is None or previous_first_seen is None:
        return False
    try:
        if int(round(float(previous_mgdl))) != int(mgdl):
            return False
    except (TypeError, ValueError):
        return False
    if not isinstance(previous_first_seen, datetime) or not isinstance(
        timestamp, datetime
    ):
        return False
    age = _as_utc(timestamp) - _as_utc(previous_first_seen)
    return timedelta(0) <= age < timedelta(seconds=cycle_seconds)


def carelink_status(data: dict, stale_minutes: int, now: datetime) -> str:
    """Classify a parsed CareLink payload as ok, stale, or unavailable."""
    return _carelink_status(data, stale_minutes, now)


def resolve_update(
    carelink_data: dict | None,
    *,
    carelink_failed: bool,
    fallback: FallbackSettings,
    phone_state: Any = None,
    active_state: Any = None,
    high_limit: float | None = None,
    low_limit: float | None = None,
    previous_data: dict | None = None,
    previous_readings: list[tuple[datetime, float]] | None = None,
    now: datetime | None = None,
    cached_reading: PhoneReading | None = None,
    previous_phone_mgdl: int | float | None = None,
    previous_phone_first_seen: datetime | None = None,
    consecutive_stale_polls: int | None = None,
    already_in_fallback: bool = False,
    high_snooze_minutes: float | None = None,
    low_snooze_minutes: float | None = None,
    last_alert_ts: dict[str, datetime | None] | None = None,
    phone_awaiting_settle: bool = False,
) -> dict | None:
    """Choose CareLink data or a phone fallback payload.

    Returns None when CareLink failed and no fresh phone reading exists, so
    the coordinator can leave entities unavailable. A parsed but empty or
    stale CareLink payload is returned unchanged when the phone has nothing
    fresher.

    ``consecutive_stale_polls`` defaults to None so direct callers keep the
    previous behaviour of switching on the first stale CareLink poll. The
    coordinator passes the live count and requires two stale polls unless
    CareLink failed hard or fallback is already active.
    """
    moment = now or datetime.now(timezone.utc)
    status = None
    if not carelink_failed and carelink_data is not None:
        status = _carelink_status(carelink_data, fallback.stale_minutes, moment)
    carelink_ok = status == "ok"
    if carelink_ok:
        hybrid = _maybe_hybrid_update(
            carelink_data,
            fallback=fallback,
            phone_state=phone_state,
            active_state=active_state,
            previous_readings=previous_readings or [],
            now=moment,
            cached_reading=cached_reading,
            previous_phone_mgdl=previous_phone_mgdl,
            previous_phone_first_seen=previous_phone_first_seen,
            phone_awaiting_settle=phone_awaiting_settle,
        )
        if hybrid is not None:
            return hybrid
        return _stamp_source(dict(carelink_data), DATA_SOURCE_CARELINK)

    hard_failure = (
        carelink_failed
        or carelink_data is None
        or status == "unavailable"
    )
    hold_stale_carelink = (
        not hard_failure
        and status == "stale"
        and not already_in_fallback
        and consecutive_stale_polls is not None
        and consecutive_stale_polls < STALE_CARELINK_POLLS_BEFORE_FALLBACK
    )
    if hold_stale_carelink:
        # Keep live phone glucose during the first stale poll so hybrid mode
        # does not jump back to the older CareLink value for one cycle.
        if fallback.hybrid_enabled and carelink_data is not None:
            hybrid = _maybe_hybrid_update(
                carelink_data,
                fallback=fallback,
                phone_state=phone_state,
                active_state=active_state,
                previous_readings=previous_readings or [],
                now=moment,
                cached_reading=cached_reading,
                previous_phone_mgdl=previous_phone_mgdl,
                previous_phone_first_seen=previous_phone_first_seen,
                phone_awaiting_settle=phone_awaiting_settle,
            )
            if hybrid is not None:
                return hybrid
        return _stamp_source(dict(carelink_data), DATA_SOURCE_CARELINK)

    if fallback.enabled:
        reading = read_phone_reading(
            phone_state,
            active_state,
            fallback.stale_minutes,
            moment,
            cached=cached_reading,
            awaiting_settle=phone_awaiting_settle,
        )
        if reading is not None:
            base: dict[str, Any] = {}
            if (
                not carelink_failed
                and carelink_data is not None
                and status in {"stale", "unavailable"}
            ):
                base = dict(carelink_data)
            return _apply_phone_reading(
                base,
                reading,
                previous_data=previous_data if isinstance(previous_data, dict) else None,
                previous_readings=previous_readings or [],
                high_limit=high_limit,
                low_limit=low_limit,
                previous_phone_mgdl=previous_phone_mgdl,
                previous_phone_first_seen=previous_phone_first_seen,
                now=moment,
                high_snooze_minutes=high_snooze_minutes,
                low_snooze_minutes=low_snooze_minutes,
                last_alert_ts=last_alert_ts,
            )

    if carelink_failed or carelink_data is None:
        return None
    return _stamp_source(dict(carelink_data), DATA_SOURCE_CARELINK)


def _coerce_bool(value: Any) -> bool:
    """Return True only for explicit on values. Missing stays False."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "on", "yes", "1"}
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return False


def _coerce_minutes(value: Any) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        try:
            minutes = int(float(value))
        except (TypeError, ValueError):
            return DEFAULT_FALLBACK_STALE_MINUTES
    return max(MIN_FALLBACK_STALE_MINUTES, min(MAX_FALLBACK_STALE_MINUTES, minutes))


def _coerce_snooze_minutes(
    value: Any, *, default: int, minimum: int, maximum: int
) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        try:
            minutes = int(float(value))
        except (TypeError, ValueError):
            return default
    return max(minimum, min(maximum, minutes))


def _alarm_datetime(attributes: dict) -> datetime | None:
    """Read a CareLink alarm timestamp from parsed last-alarm attributes."""
    for key in ("dateTime", "datetime", "timestamp"):
        value = attributes.get(key)
        if isinstance(value, datetime):
            return _as_utc(value)
        if isinstance(value, str) and value.strip():
            text = value.strip().replace("Z", "+00:00")
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                continue
            return _as_utc(parsed)
    return None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _carelink_status(data: dict, stale_minutes: int, now: datetime) -> str:
    """Classify a parsed CareLink payload as ok, stale, or unavailable."""
    timestamp = data.get(SENSOR_KEY_LASTSG_TIMESTAMP)
    glucose = data.get(SENSOR_KEY_LASTSG_MGDL)
    if not isinstance(timestamp, datetime) or glucose is None:
        return "unavailable"
    try:
        if float(glucose) != float(glucose):
            return "unavailable"
    except (TypeError, ValueError):
        return "unavailable"
    age = _as_utc(now) - _as_utc(timestamp)
    if age > timedelta(minutes=stale_minutes):
        return "stale"
    return "ok"


def _stamp_source(data: dict, source: str) -> dict:
    data[SENSOR_KEY_DATA_SOURCE] = source
    for key in (SENSOR_KEY_LASTSG_MGDL, SENSOR_KEY_LASTSG_MMOL):
        attr_key = f"{key}_attributes"
        attributes = dict(data.get(attr_key) or {})
        attributes["data_source"] = source
        data[attr_key] = attributes
    return data


def _apply_phone_reading(
    base: dict,
    reading: PhoneReading,
    *,
    previous_data: dict | None,
    previous_readings: list[tuple[datetime, float]],
    high_limit: float | None,
    low_limit: float | None,
    previous_phone_mgdl: int | float | None = None,
    previous_phone_first_seen: datetime | None = None,
    now: datetime | None = None,
    high_snooze_minutes: float | None = None,
    low_snooze_minutes: float | None = None,
    last_alert_ts: dict[str, datetime | None] | None = None,
) -> dict:
    data = dict(base)
    glucose_timestamp = _phone_glucose_timestamp(
        reading, previous_phone_mgdl, previous_phone_first_seen
    )
    data[SENSOR_KEY_LASTSG_MGDL] = reading.mgdl
    data[SENSOR_KEY_LASTSG_MMOL] = reading.mmol
    data[SENSOR_KEY_LASTSG_TREND] = reading.trend
    data[SENSOR_KEY_LASTSG_TIMESTAMP] = glucose_timestamp
    data[SENSOR_KEY_UPDATE_TIMESTAMP] = reading.timestamp
    data[SENSOR_KEY_SG_DELTA] = _glucose_delta(
        reading.mgdl, glucose_timestamp, previous_readings
    )
    if reading.active_insulin is None:
        data[SENSOR_KEY_ACTIVE_INSULIN] = None
        data[SENSOR_KEY_ACTIVE_INSULIN_ATTRS] = {}
    else:
        data[SENSOR_KEY_ACTIVE_INSULIN] = reading.active_insulin
        data[SENSOR_KEY_ACTIVE_INSULIN_ATTRS] = {"last_update": reading.timestamp}
    for key in _CONNECTION_KEYS:
        data[key] = True
    _apply_limit_notification(
        data,
        reading,
        high_limit,
        low_limit,
        DATA_SOURCE_PHONE_FALLBACK,
        now=now,
        high_snooze_minutes=high_snooze_minutes,
        low_snooze_minutes=low_snooze_minutes,
        last_alert_ts=last_alert_ts,
    )
    _ensure_device_fields(data, previous_data)
    return _stamp_source(data, DATA_SOURCE_PHONE_FALLBACK)


def _maybe_hybrid_update(
    carelink_data: dict,
    *,
    fallback: FallbackSettings,
    phone_state: Any,
    active_state: Any,
    previous_readings: list[tuple[datetime, float]],
    now: datetime,
    cached_reading: PhoneReading | None,
    previous_phone_mgdl: int | float | None,
    previous_phone_first_seen: datetime | None,
    phone_awaiting_settle: bool = False,
) -> dict | None:
    """Overlay a genuinely newer phone reading onto fresh CareLink data."""
    if not fallback.hybrid_enabled:
        return None
    reading = read_phone_reading(
        phone_state,
        active_state,
        fallback.stale_minutes,
        now,
        cached=cached_reading,
        awaiting_settle=phone_awaiting_settle,
    )
    if reading is None or not phone_reading_is_newer_than_carelink(
        reading, carelink_data, now
    ):
        return None
    return _apply_hybrid_reading(
        carelink_data,
        reading,
        previous_readings=previous_readings,
        previous_phone_mgdl=previous_phone_mgdl,
        previous_phone_first_seen=previous_phone_first_seen,
    )


def phone_reading_is_newer_than_carelink(
    reading: PhoneReading, carelink_data: dict, now: datetime
) -> bool:
    """True when the phone has a genuinely newer glucose than CareLink lastSG.

    Rule 1: a different glucose with a later phone timestamp.
    Rule 2: the same glucose after CareLink missed a 5-minute cycle
    (lastSG at least 7 minutes old and the phone timestamp at least 270 s
    newer). An IOB-only re-post while CareLink lastSG is younger than 7
    minutes is not treated as newer.
    """
    carelink_ts = carelink_data.get(SENSOR_KEY_LASTSG_TIMESTAMP)
    carelink_sg = _carelink_glucose_mgdl(carelink_data.get(SENSOR_KEY_LASTSG_MGDL))
    if not isinstance(carelink_ts, datetime) or carelink_sg is None:
        return False
    if not isinstance(reading.timestamp, datetime):
        return False
    phone_ts = _as_utc(reading.timestamp)
    carelink_time = _as_utc(carelink_ts)
    if phone_ts <= carelink_time:
        return False
    if int(reading.mgdl) != carelink_sg:
        return True
    carelink_age = _as_utc(now) - carelink_time
    if carelink_age < HYBRID_SAME_GLUCOSE_MIN_CARELINK_AGE:
        return False
    return (phone_ts - carelink_time) >= timedelta(seconds=PHONE_GLUCOSE_CYCLE_SECONDS)


def _carelink_glucose_mgdl(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(round(number))


def _apply_hybrid_reading(
    carelink_data: dict,
    reading: PhoneReading,
    *,
    previous_readings: list[tuple[datetime, float]],
    previous_phone_mgdl: int | float | None = None,
    previous_phone_first_seen: datetime | None = None,
) -> dict:
    """Copy CareLink fields and overlay live phone glucose, trend, and IOB."""
    data = dict(carelink_data)
    glucose_timestamp = _phone_glucose_timestamp(
        reading, previous_phone_mgdl, previous_phone_first_seen
    )
    data[SENSOR_KEY_LASTSG_MGDL] = reading.mgdl
    data[SENSOR_KEY_LASTSG_MMOL] = reading.mmol
    data[SENSOR_KEY_LASTSG_TREND] = reading.trend
    data[SENSOR_KEY_LASTSG_TIMESTAMP] = glucose_timestamp
    data[SENSOR_KEY_SG_DELTA] = _glucose_delta(
        reading.mgdl, glucose_timestamp, previous_readings
    )
    if reading.active_insulin is not None:
        data[SENSOR_KEY_ACTIVE_INSULIN] = reading.active_insulin
        data[SENSOR_KEY_ACTIVE_INSULIN_ATTRS] = {"last_update": reading.timestamp}
    # CareLink is still healthy in hybrid mode. Keep its real notification
    # state and never replace it with a simulated high/low alert.
    return _stamp_source(data, DATA_SOURCE_PHONE_HYBRID)


def _phone_glucose_timestamp(
    reading: PhoneReading,
    previous_phone_mgdl: int | float | None,
    previous_phone_first_seen: datetime | None,
) -> datetime:
    """Keep the first-seen time when the same glucose is only an IOB re-post."""
    if isinstance(previous_phone_first_seen, datetime) and is_iob_glucose_repost(
        reading.mgdl,
        reading.timestamp,
        previous_phone_mgdl,
        previous_phone_first_seen,
    ):
        return previous_phone_first_seen
    return reading.timestamp


def _apply_limit_notification(
    data: dict,
    reading: PhoneReading,
    high_limit: float | None,
    low_limit: float | None,
    source: str = DATA_SOURCE_PHONE_FALLBACK,
    *,
    now: datetime | None = None,
    high_snooze_minutes: float | None = None,
    low_snooze_minutes: float | None = None,
    last_alert_ts: dict[str, datetime | None] | None = None,
) -> None:
    """Set or clear a simulated high/low alert from the configured limits."""
    glucose = float(reading.mgdl)
    alert = None
    limit = None
    direction = None
    snooze_minutes = 0.0
    if high_limit is not None and glucose > high_limit:
        alert = (SIMULATED_HIGH_ALERT, SIMULATED_HIGH_ID)
        limit = high_limit
        direction = ALERT_DIRECTION_HIGH
        snooze_minutes = (
            DEFAULT_FALLBACK_HIGH_SNOOZE_MINUTES
            if high_snooze_minutes is None
            else float(high_snooze_minutes)
        )
    elif low_limit is not None and glucose < low_limit:
        alert = (SIMULATED_LOW_ALERT, SIMULATED_LOW_ID)
        limit = low_limit
        direction = ALERT_DIRECTION_LOW
        snooze_minutes = (
            DEFAULT_FALLBACK_LOW_SNOOZE_MINUTES
            if low_snooze_minutes is None
            else float(low_snooze_minutes)
        )
    if alert is None:
        data[SENSOR_KEY_ACTIVE_NOTIFICATION] = None
        data[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] = {}
        return
    moment = now or datetime.now(timezone.utc)
    tracker = last_alert_ts if isinstance(last_alert_ts, dict) else None
    previous = tracker.get(direction) if tracker is not None else None
    if not simulated_alert_is_due(moment, previous, snooze_minutes):
        data[SENSOR_KEY_ACTIVE_NOTIFICATION] = None
        data[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] = {}
        return
    message, message_id = alert
    data[SENSOR_KEY_ACTIVE_NOTIFICATION] = reading.timestamp
    data[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] = {
        "message": message,
        "messageId": message_id,
        "source": source,
        "glucose_mgdl": reading.mgdl,
        "limit_mgdl": limit,
        "snooze_minutes": snooze_minutes,
    }
    if tracker is not None:
        note_alert_timestamp(
            tracker,
            direction,
            recorded_alert_timestamp(reading.timestamp, moment),
        )


def _ensure_device_fields(data: dict, previous_data: dict | None) -> None:
    defaults = {
        DEVICE_PUMP_SERIAL: "unavailable",
        DEVICE_PUMP_NAME: "CareLink",
        DEVICE_PUMP_MODEL: "unavailable",
    }
    for key, default in defaults.items():
        current = data.get(key)
        if current not in (None, ""):
            continue
        previous = (previous_data or {}).get(key)
        data[key] = previous if previous not in (None, "") else default


def _glucose_delta(
    current_mgdl: float,
    current_ts: datetime,
    readings: list[tuple[datetime, float]],
) -> float | None:
    """Difference from the newest reasonably recent prior glucose value."""
    if not readings:
        return None
    current_utc = _as_utc(current_ts)
    window = timedelta(minutes=GLUCOSE_DELTA_MAX_AGE_MINUTES)
    for prev_ts, prev_mgdl in reversed(list(readings)):
        if prev_ts is None or prev_mgdl is None:
            continue
        try:
            prev_value = float(prev_mgdl)
        except (TypeError, ValueError):
            continue
        if not isinstance(prev_ts, datetime):
            continue
        age = current_utc - _as_utc(prev_ts)
        if age <= timedelta(0):
            continue
        if (
            age < GLUCOSE_DELTA_DUPLICATE_MAX_AGE
            and prev_value == float(current_mgdl)
        ):
            # Same glucose re-posted a minute later is not a new comparison
            # point. Keep walking toward the earlier distinct reading.
            continue
        if age <= window:
            return float(current_mgdl) - prev_value
        return None
    return None


def _classify_sensor_state(state: Any) -> str:
    if state is None:
        return "absent"
    attributes = _attributes(state)
    return _classify_notification(
        package=_first(attributes, ("package", "android.package")),
        title=_first(attributes, ("android.title", "title")),
        text=_first(attributes, ("android.text", "text", "android.bigText")),
        sensor_state=getattr(state, "state", None),
        channel=_first(attributes, ("channel_id", "android.channel_id")),
        is_ongoing=_as_optional_bool(_first(attributes, ("is_ongoing",))),
    )


def _classify_active_notifications(state: Any) -> str:
    if state is None:
        return "absent"
    saw_unparseable = False
    for item in _iter_active_notifications(_attributes(state)):
        ongoing = item.get("is_ongoing") if "is_ongoing" in item else None
        classified = _classify_notification(
            package=item.get("package") or item.get("android.package"),
            title=item.get("android.title") or item.get("title"),
            text=item.get("android.text") or item.get("text") or item.get("android.bigText"),
            sensor_state=item.get("state"),
            channel=item.get("channel_id") or item.get("android.channel_id"),
            is_ongoing=_as_optional_bool(ongoing),
        )
        if classified == "valid":
            return "valid"
        if classified == "unparseable":
            saw_unparseable = True
    return "unparseable" if saw_unparseable else "absent"


def _classify_notification(
    *,
    package: Any,
    title: Any,
    text: Any,
    sensor_state: Any,
    channel: Any,
    is_ongoing: bool | None,
) -> str:
    package_text = package if isinstance(package, str) else ""
    if not package_text.lower().startswith(MINIMED_PACKAGE_PREFIX):
        return "absent"
    channel_text = channel if isinstance(channel, str) else ""
    if not _is_status_notification(channel_text, is_ongoing):
        return "absent"

    title_text = _as_text(title)
    body_text = _as_text(text)
    state_text = _as_text(sensor_state)
    glucose = _extract_glucose(title_text, body_text, state_text)
    if glucose is None:
        return "unparseable"
    value, unit, _trend = glucose
    if unit == "mgdl":
        mgdl = int(round(value))
    else:
        mmol = round(value, 2)
        mgdl = int(round(mmol / MGDL_TO_MMOL))
    if mgdl < 1 or mgdl > 600:
        return "unparseable"
    return "valid"


def _reading_from_sensor_state(
    state: Any, stale_minutes: int, now: datetime
) -> PhoneReading | None:
    if state is None:
        return None
    attributes = _attributes(state)
    return _parse_notification(
        package=_first(attributes, ("package", "android.package")),
        title=_first(attributes, ("android.title", "title")),
        text=_first(attributes, ("android.text", "text", "android.bigText")),
        sensor_state=getattr(state, "state", None),
        channel=_first(attributes, ("channel_id", "android.channel_id")),
        post_time=_first(attributes, ("post_time", "postTime")),
        is_ongoing=_as_optional_bool(_first(attributes, ("is_ongoing",))),
        last_updated=getattr(state, "last_updated", None),
        stale_minutes=stale_minutes,
        now=now,
        allow_last_updated_fallback=True,
    )


def _reading_from_active_notifications(
    state: Any, stale_minutes: int, now: datetime
) -> PhoneReading | None:
    if state is None:
        return None
    readings: list[PhoneReading] = []
    for item in _iter_active_notifications(_attributes(state)):
        ongoing = item.get("is_ongoing") if "is_ongoing" in item else None
        reading = _parse_notification(
            package=item.get("package") or item.get("android.package"),
            title=item.get("android.title") or item.get("title"),
            text=item.get("android.text") or item.get("text") or item.get("android.bigText"),
            sensor_state=item.get("state"),
            channel=item.get("channel_id") or item.get("android.channel_id"),
            post_time=item.get("post_time") if item.get("post_time") is not None else item.get("postTime"),
            is_ongoing=_as_optional_bool(ongoing),
            last_updated=None,
            stale_minutes=stale_minutes,
            now=now,
            allow_last_updated_fallback=False,
        )
        if reading is not None:
            readings.append(reading)
    if not readings:
        return None
    return max(readings, key=lambda item: item.timestamp)


def _attributes(state: Any) -> dict:
    attributes = getattr(state, "attributes", None)
    if isinstance(attributes, Mapping):
        return dict(attributes)
    return {}


def _first(attributes: dict, names: tuple[str, ...]) -> Any:
    for name in names:
        if name in attributes:
            return attributes[name]
    return None


def _iter_active_notifications(attributes: dict) -> list[dict]:
    found = _notifications_from_flat_keys(attributes)
    found.extend(_notifications_from_nested(attributes))
    return found


def _notifications_from_flat_keys(attributes: dict) -> list[dict]:
    """Group Companion App active-notification attributes by package and id."""
    groups: dict[tuple[str, str], dict] = {}
    for key, value in attributes.items():
        if not isinstance(key, str):
            continue
        match = _PACKAGE_RE.search(key)
        if match is None:
            continue
        package = match.group(0)
        before = key[: match.start()]
        after = key[match.end() :]
        parts = _AFTER_PACKAGE_RE.fullmatch(after)
        if parts is None:
            continue
        notification_id = parts.group(1) or ""
        trailing = parts.group(2)
        leading = before[:-1] if before.endswith("_") else before
        group = groups.setdefault(
            (package, notification_id), {"package": package}
        )
        if trailing:
            group[trailing] = value
        elif leading and leading != "package":
            group[leading] = value
    return list(groups.values())


def _notifications_from_nested(attributes: dict) -> list[dict]:
    found: list[dict] = []

    def consider(value: Any) -> None:
        if not isinstance(value, dict):
            return
        package = value.get("package") or value.get("android.package") or ""
        if isinstance(package, str) and package.startswith(MINIMED_PACKAGE_PREFIX):
            found.append(value)

    for value in attributes.values():
        if isinstance(value, dict):
            consider(value)
        elif isinstance(value, list):
            for item in value:
                consider(item)
    return found


def _parse_notification(
    *,
    package: Any,
    title: Any,
    text: Any,
    sensor_state: Any,
    channel: Any,
    post_time: Any,
    is_ongoing: bool | None,
    last_updated: Any,
    stale_minutes: int,
    now: datetime,
    allow_last_updated_fallback: bool,
) -> PhoneReading | None:
    package_text = package if isinstance(package, str) else ""
    if not package_text.lower().startswith(MINIMED_PACKAGE_PREFIX):
        return None
    channel_text = channel if isinstance(channel, str) else ""
    if not _is_status_notification(channel_text, is_ongoing):
        return None

    title_text = _as_text(title)
    body_text = _as_text(text)
    state_text = _as_text(sensor_state)
    glucose = _extract_glucose(title_text, body_text, state_text)
    if glucose is None:
        return None
    value, unit, trend = glucose
    if unit == "mgdl":
        mgdl = int(round(value))
        mmol = round(mgdl * MGDL_TO_MMOL, 2)
    else:
        mmol = round(value, 2)
        mgdl = int(round(mmol / MGDL_TO_MMOL))
    if mgdl < 1 or mgdl > 600:
        return None

    timestamp = _coerce_time(post_time)
    if timestamp is None and allow_last_updated_fallback:
        timestamp = _coerce_time(last_updated)
    if timestamp is None or not _is_fresh(timestamp, stale_minutes, now):
        return None

    insulin = _extract_insulin(body_text, state_text, title_text)
    return PhoneReading(
        mgdl=mgdl,
        mmol=float(mmol),
        trend=trend,
        active_insulin=insulin,
        timestamp=timestamp,
    )


def _is_status_notification(channel: str, is_ongoing: bool | None) -> bool:
    """Require a status channel when Android provides one, else the format."""
    if channel.strip():
        return "status" in channel.lower()
    return is_ongoing is not False


def _extract_glucose(
    *fields: str,
) -> tuple[float, str, str] | None:
    for field in fields:
        if not field or _NON_READING_RE.search(field):
            continue
        match = _GLUCOSE_RE.search(field)
        if match is None:
            continue
        trend = _trend_from_arrows(match.group("arrows"))
        if trend is None:
            continue
        try:
            value = _parse_decimal(match.group("value"))
        except ValueError:
            continue
        unit = match.group("unit").lower().replace(" ", "")
        unit_name = "mgdl" if unit.startswith("mg/") else "mmol"
        return value, unit_name, trend
    return None


def _trend_from_arrows(arrows: str | None) -> str | None:
    if not arrows:
        return "NONE"
    compact = re.sub(r"\s+", "", arrows)
    return _TREND_BY_ARROWS.get(compact)


def _extract_insulin(*fields: str) -> float | None:
    labeled = re.compile(r"insulin|iob", re.IGNORECASE)
    fallback = None
    for field in fields:
        if not field:
            continue
        for match in _INSULIN_RE.finditer(field):
            try:
                value = round(_parse_decimal(match.group("value")), 3)
            except ValueError:
                continue
            if value < 0 or value >= 50:
                continue
            window = field[max(0, match.start() - 40) : match.start()]
            if labeled.search(window):
                return value
            if fallback is None:
                fallback = value
    return fallback


def _parse_decimal(raw: str) -> float:
    text = raw.strip()
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    return float(text)


def _coerce_time(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _as_utc(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    if number < 100_000_000_000:
        number *= 1000
    try:
        return datetime.fromtimestamp(number / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _is_fresh(timestamp: datetime, stale_minutes: int, now: datetime) -> bool:
    age = _as_utc(now) - _as_utc(timestamp)
    return age <= timedelta(minutes=stale_minutes)


def _as_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value)


def _as_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "on", "yes"}:
            return True
        if lowered in {"false", "off", "no"}:
            return False
    return None
