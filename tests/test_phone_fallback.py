"""Unit tests for the optional MiniMed Mobile notification fallback."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

from custom_components.carelink.const import (
    BINARY_SENSOR_KEY_PUMP_COMM_STATE,
    CONF_FALLBACK_HIGH_SNOOZE_MINUTES,
    CONF_FALLBACK_LOW_SNOOZE_MINUTES,
    CONF_FALLBACK_STALE_MINUTES,
    CONF_PHONE_NOTIFICATION_ENTITY,
    CONF_PHONE_HYBRID_MODE,
    DATA_SOURCE_CARELINK,
    DATA_SOURCE_PHONE_FALLBACK,
    DATA_SOURCE_PHONE_HYBRID,
    DEVICE_PUMP_MODEL,
    DEVICE_PUMP_NAME,
    DEVICE_PUMP_SERIAL,
    SENSOR_KEY_ACTIVE_INSULIN,
    SENSOR_KEY_ACTIVE_NOTIFICATION,
    SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS,
    SENSOR_KEY_DATA_SOURCE,
    SENSOR_KEY_LAST_ALARM,
    SENSOR_KEY_LAST_ALARM_ATTRS,
    SENSOR_KEY_LASTSG_MGDL,
    SENSOR_KEY_LASTSG_MMOL,
    SENSOR_KEY_LASTSG_TIMESTAMP,
    SENSOR_KEY_LASTSG_TREND,
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_RESERVOIR_LEVEL,
    SENSOR_KEY_SENSOR_DURATION_HOURS,
    SENSOR_KEY_SG_DELTA,
    SENSORS,
)
from custom_components.carelink.phone_fallback import (
    MGDL_TO_MMOL,
    SIMULATED_HIGH_ALERT,
    SIMULATED_HIGH_ID,
    SIMULATED_LOW_ALERT,
    SIMULATED_LOW_ID,
    FallbackSettings,
    PhoneReading,
    classify_glucose_alert,
    classify_phone_status,
    clean_fallback_options,
    empty_last_alert_tracker,
    fallback_settings,
    is_on_state,
    note_carelink_glucose_alerts,
    parse_limit,
    parse_snooze_minutes,
    phone_notification_is_unparseable,
    phone_reading_is_settled,
    read_phone_reading,
    resolve_snooze_minutes,
    resolve_update,
)

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
PACKAGE = "com.medtronic.diabetes.minimedmobile.eu"
STALE_MINUTES = 12


class State:
    """Minimal stand-in for a Home Assistant state."""

    def __init__(self, state, attributes=None, last_updated=None):
        self.state = state
        self.attributes = attributes or {}
        self.last_updated = last_updated


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _phone(
    title,
    text="",
    when=None,
    package=PACKAGE,
    channel="STATUS_CHANNEL_ID_1",
    ongoing=True,
    last_updated=None,
    state=None,
    post_time_missing=False,
):
    if when is None:
        when = NOW - timedelta(minutes=1)
    attributes = {
        "package": package,
        "android.title": title,
        "android.text": text,
        "is_ongoing": ongoing,
    }
    if channel is not None:
        attributes["channel_id"] = channel
    if not post_time_missing:
        attributes["post_time"] = _ms(when)
    if state is None:
        state = text or title
    return State(state, attributes, last_updated)


def _enabled(**overrides) -> FallbackSettings:
    values = {
        "phone_notification_entity": "sensor.phone_last_notification",
        "stale_minutes": STALE_MINUTES,
    }
    values.update(overrides)
    return FallbackSettings(**values)


def _carelink(mgdl, when, **extra):
    data = {
        SENSOR_KEY_LASTSG_MGDL: mgdl,
        SENSOR_KEY_LASTSG_MMOL: round(mgdl * MGDL_TO_MMOL, 2),
        SENSOR_KEY_LASTSG_TIMESTAMP: when,
        SENSOR_KEY_LASTSG_TREND: "UP",
        DEVICE_PUMP_SERIAL: "test-pump",
        DEVICE_PUMP_NAME: "Pump",
        DEVICE_PUMP_MODEL: "780G",
        SENSOR_KEY_RESERVOIR_LEVEL: 40,
        SENSOR_KEY_PUMP_BATTERY_LEVEL: 80,
        SENSOR_KEY_SENSOR_DURATION_HOURS: 120,
        BINARY_SENSOR_KEY_PUMP_COMM_STATE: False,
        SENSOR_KEY_ACTIVE_INSULIN: 3.0,
        SENSOR_KEY_ACTIVE_NOTIFICATION: when,
        SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS: {"messageId": "BC_SID_HIGH_SG_CHECK_BG"},
    }
    data.update(extra)
    return data


def _resolve(carelink_data, phone, **overrides):
    settings = overrides.pop("fallback", _enabled())
    return resolve_update(
        carelink_data,
        carelink_failed=overrides.pop("carelink_failed", False),
        fallback=settings,
        phone_state=phone,
        active_state=overrides.pop("active_state", None),
        high_limit=overrides.pop("high_limit", None),
        low_limit=overrides.pop("low_limit", None),
        previous_data=overrides.pop("previous_data", None),
        previous_readings=overrides.pop("previous_readings", None),
        now=overrides.pop("now", NOW),
        cached_reading=overrides.pop("cached_reading", None),
        previous_phone_mgdl=overrides.pop("previous_phone_mgdl", None),
        previous_phone_first_seen=overrides.pop("previous_phone_first_seen", None),
        consecutive_stale_polls=overrides.pop("consecutive_stale_polls", None),
        already_in_fallback=overrides.pop("already_in_fallback", False),
        high_snooze_minutes=overrides.pop("high_snooze_minutes", None),
        low_snooze_minutes=overrides.pop("low_snooze_minutes", None),
        last_alert_ts=overrides.pop("last_alert_ts", None),
        phone_awaiting_settle=overrides.pop("phone_awaiting_settle", False),
    )


def test_data_source_sensor_is_registered():
    keys = [sensor.key for sensor in SENSORS]
    assert SENSOR_KEY_DATA_SOURCE in keys


def test_glucose_can_come_from_the_sensor_state_or_a_mapping():
    state_only = _phone("", "", state="↑ 101 mg/dL")
    mapping = _phone("↓ 77 mg/dL")
    mapping.attributes = _ReadOnly(mapping.attributes)

    from_state = read_phone_reading(state_only, None, STALE_MINUTES, NOW)
    from_mapping = read_phone_reading(mapping, None, STALE_MINUTES, NOW)

    assert from_state is not None and from_state.mgdl == 101 and from_state.trend == "UP"
    assert from_mapping is not None and from_mapping.mgdl == 77 and from_mapping.trend == "DOWN"


class _ReadOnly(Mapping):
    """Mapping that is not a dict, like Home Assistant's read-only attributes."""

    def __init__(self, data):
        self._data = dict(data)

    def __getitem__(self, key):
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)


def test_english_status_with_arrow_and_insulin():
    reading = read_phone_reading(
        _phone("↑ 142 mg/dL", "Active Insulin 1.250 U"),
        None,
        STALE_MINUTES,
        NOW,
    )

    assert reading is not None
    assert reading.mgdl == 142
    assert reading.mmol == round(142 * MGDL_TO_MMOL, 2)
    assert reading.trend == "UP"
    assert reading.active_insulin == 1.25


def test_german_mmol_double_arrow_and_comma_insulin():
    reading = read_phone_reading(
        _phone("↓↓ 4,8 mmol/L", "Aktives Insulin 0,85 IE"),
        None,
        STALE_MINUTES,
        NOW,
    )

    assert reading is not None
    assert reading.mmol == 4.8
    assert reading.mgdl == int(round(4.8 / MGDL_TO_MMOL))
    assert reading.trend == "DOWN_DOUBLE"
    assert reading.active_insulin == 0.85


def test_triple_arrows_steady_value_and_spaced_arrows():
    up = read_phone_reading(_phone("↑↑↑ 210 mg/dL"), None, STALE_MINUTES, NOW)
    down = read_phone_reading(_phone("↓↓↓ 54 mg/dL"), None, STALE_MINUTES, NOW)
    steady = read_phone_reading(_phone(" 118 mg/dL"), None, STALE_MINUTES, NOW)
    spaced = read_phone_reading(_phone("↑ ↑ ↑ 200 mg/dL"), None, STALE_MINUTES, NOW)

    assert up is not None and up.trend == "UP_TRIPLE" and up.mgdl == 210
    assert down is not None and down.trend == "DOWN_TRIPLE" and down.mgdl == 54
    assert steady is not None and steady.trend == "NONE" and steady.mgdl == 118
    assert spaced is not None and spaced.trend == "UP_TRIPLE" and spaced.mgdl == 200


def test_insulin_decimal_separators_and_units():
    dot = read_phone_reading(
        _phone("120 mg/dL", "Active Insulin 1.250 U"), None, STALE_MINUTES, NOW
    )
    comma = read_phone_reading(
        _phone("120 mg/dL", "Aktives Insulin: 0,500 IE"), None, STALE_MINUTES, NOW
    )
    unlabeled = read_phone_reading(
        _phone("120 mg/dL", "1,25 IE"), None, STALE_MINUTES, NOW
    )
    missing = read_phone_reading(
        _phone("120 mg/dL", "Active Insulin — U"), None, STALE_MINUTES, NOW
    )

    assert dot is not None and dot.active_insulin == 1.25
    assert comma is not None and comma.active_insulin == 0.5
    assert unlabeled is not None and unlabeled.active_insulin == 1.25
    assert missing is not None and missing.active_insulin is None


def test_non_numeric_status_messages_are_rejected():
    rejected = [
        "--- mg/dL",
        "— mg/dL",
        "Updating…",
        "Reconnecting to pump…",
        "Connecting",
        "Wird aktualisiert…",
        "Verbindung wird hergestellt",
        "Above 400 mg/dL",
        "Below 40 mg/dL",
        "Unter 50 mg/dl",
        "0 mg/dL",
    ]
    for text in rejected:
        assert read_phone_reading(_phone(text), None, STALE_MINUTES, NOW) is None


def test_non_minimed_package_is_rejected():
    state = _phone(
        "↑ 142 mg/dL",
        "Active Insulin 1.2 U",
        package="com.whatsapp",
    )
    assert read_phone_reading(state, None, STALE_MINUTES, NOW) is None


def test_alarm_channel_and_non_ongoing_without_channel_are_rejected():
    alarm = _phone("Low SG 65 mg/dL", channel="PUMP_NOTIFICATIONS")
    cleared = _phone("↑ 142 mg/dL", channel=None, ongoing=False)
    status = _phone("↑ 142 mg/dL", channel="status_channel", ongoing=False)

    assert read_phone_reading(alarm, None, STALE_MINUTES, NOW) is None
    assert read_phone_reading(cleared, None, STALE_MINUTES, NOW) is None
    assert read_phone_reading(status, None, STALE_MINUTES, NOW) is not None


def test_stale_post_time_is_rejected_even_if_last_updated_is_fresh():
    stale = _phone("↑ 142 mg/dL", when=NOW - timedelta(minutes=13), last_updated=NOW)
    exact = _phone("↑ 142 mg/dL", when=NOW - timedelta(minutes=12))
    just_over = _phone("↑ 142 mg/dL", when=NOW - timedelta(minutes=12, seconds=1))

    assert read_phone_reading(stale, None, STALE_MINUTES, NOW) is None
    assert read_phone_reading(exact, None, STALE_MINUTES, NOW) is not None
    assert read_phone_reading(just_over, None, STALE_MINUTES, NOW) is None


def test_missing_post_time_uses_last_updated():
    fresh = _phone(
        "↑ 130 mg/dL",
        post_time_missing=True,
        last_updated=NOW - timedelta(minutes=2),
    )
    stale = _phone(
        "↑ 130 mg/dL",
        post_time_missing=True,
        last_updated=NOW - timedelta(minutes=20),
    )

    assert read_phone_reading(fresh, None, STALE_MINUTES, NOW).mgdl == 130
    assert read_phone_reading(stale, None, STALE_MINUTES, NOW) is None


def test_string_post_time_is_accepted():
    state = _phone("↓ 80 mg/dL")
    state.attributes["post_time"] = str(state.attributes["post_time"])
    reading = read_phone_reading(state, None, STALE_MINUTES, NOW)
    assert reading is not None and reading.mgdl == 80 and reading.trend == "DOWN"


def test_active_notifications_backup_when_last_notification_was_overwritten():
    fresh = NOW - timedelta(minutes=1)
    prefix = f"{PACKAGE}_4242"
    active = State(
        "4",
        {
            "android.title_com.whatsapp_9": "New message",
            "com.whatsapp_9_post_time": _ms(fresh),
            f"android.title_{prefix}": "↑↑ 166 mg/dL",
            f"android.text_{prefix}": "Active Insulin 2.10 U",
            f"{prefix}_post_time": _ms(fresh),
            f"{prefix}_channel_id": "STATUS_CHANNEL_ID_1",
            f"{prefix}_is_ongoing": True,
        },
    )
    overwritten = _phone("Hello", package="com.whatsapp", channel="messages")

    reading = read_phone_reading(overwritten, active, STALE_MINUTES, NOW)

    assert reading is not None
    assert reading.mgdl == 166
    assert reading.trend == "UP_DOUBLE"
    assert reading.active_insulin == 2.1


def test_active_notifications_skip_stale_and_non_status_entries():
    fresh = NOW - timedelta(minutes=1)
    stale = NOW - timedelta(minutes=30)
    status_prefix = f"{PACKAGE}_100"
    alarm_prefix = f"{PACKAGE}_200"
    stale_prefix = f"{PACKAGE}_300"
    active = State(
        "3",
        {
            f"android.title_{alarm_prefix}": "↑ 300 mg/dL",
            f"{alarm_prefix}_post_time": _ms(fresh),
            f"{alarm_prefix}_channel_id": "PUMP_NOTIFICATIONS",
            f"android.title_{stale_prefix}": "↑ 150 mg/dL",
            f"{stale_prefix}_post_time": _ms(stale),
            f"{stale_prefix}_channel_id": "STATUS_CHANNEL_ID_1",
            f"android.title_{status_prefix}": "↓ 90 mg/dL",
            f"android.text_{status_prefix}": "Active Insulin 0.4 U",
            f"{status_prefix}_post_time": _ms(fresh),
            f"{status_prefix}_channel_id": "STATUS_CHANNEL_ID_1",
        },
    )

    reading = read_phone_reading(None, active, STALE_MINUTES, NOW)

    assert reading is not None
    assert reading.mgdl == 90
    assert reading.trend == "DOWN"
    assert reading.active_insulin == 0.4


def test_nested_active_notification_list_is_accepted():
    active = State(
        "1",
        {
            "notifications": [
                {
                    "package": PACKAGE,
                    "android.title": "↑ 175 mg/dL",
                    "android.text": "Active Insulin 1.5 U",
                    "post_time": _ms(NOW - timedelta(seconds=30)),
                    "channel_id": "STATUS_CHANNEL_ID_1",
                    "is_ongoing": True,
                }
            ]
        },
    )

    reading = read_phone_reading(None, active, STALE_MINUTES, NOW)
    assert reading is not None and reading.mgdl == 175 and reading.active_insulin == 1.5


def test_fresh_primary_notification_wins_over_active_backup():
    active = State(
        "1",
        {
            "notifications": [
                {
                    "package": PACKAGE,
                    "android.title": "↑ 200 mg/dL",
                    "post_time": _ms(NOW - timedelta(seconds=20)),
                    "channel_id": "STATUS_CHANNEL_ID_1",
                    "is_ongoing": True,
                }
            ]
        },
    )
    primary = _phone("↓ 99 mg/dL")

    reading = read_phone_reading(primary, active, STALE_MINUTES, NOW)
    assert reading is not None and reading.mgdl == 99


def test_placeholder_primary_uses_fresh_active_backup():
    active = State(
        "1",
        {
            "notifications": [
                {
                    "package": "com.medtronic.diabetes.minimedmobile",
                    "title": "118 mg/dL",
                    "post_time": _ms(NOW - timedelta(minutes=2)),
                    "channel_id": "STATUS_CHANNEL_ID_7",
                    "is_ongoing": True,
                }
            ]
        },
    )
    primary = _phone("--- mg/dL", "Updating…")

    reading = read_phone_reading(primary, active, STALE_MINUTES, NOW)
    assert reading is not None and reading.mgdl == 118 and reading.trend == "NONE"


def test_carelink_api_failure_uses_phone_fallback():
    phone = _phone("↑ 154 mg/dL", "Active Insulin 1.1 U")
    previous = {
        DEVICE_PUMP_SERIAL: "test-pump",
        DEVICE_PUMP_NAME: "Pump",
        DEVICE_PUMP_MODEL: "780G",
    }

    result = _resolve(
        None,
        phone,
        carelink_failed=True,
        previous_data=previous,
        previous_readings=[(NOW - timedelta(minutes=5), 140)],
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 154
    assert result[SENSOR_KEY_LASTSG_MMOL] == round(154 * MGDL_TO_MMOL, 2)
    assert result[SENSOR_KEY_LASTSG_TREND] == "UP"
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 1.1
    assert result[SENSOR_KEY_SG_DELTA] == 14
    assert result[BINARY_SENSOR_KEY_PUMP_COMM_STATE] is True
    assert result[DEVICE_PUMP_SERIAL] == "test-pump"
    assert result[f"{SENSOR_KEY_LASTSG_MGDL}_attributes"]["data_source"] == (
        DATA_SOURCE_PHONE_FALLBACK
    )
    assert result[f"{SENSOR_KEY_LASTSG_MMOL}_attributes"]["data_source"] == (
        DATA_SOURCE_PHONE_FALLBACK
    )


def test_empty_carelink_payload_uses_phone_and_keeps_device_fields():
    parsed = {
        DEVICE_PUMP_SERIAL: "test-pump",
        DEVICE_PUMP_NAME: "Pump",
        DEVICE_PUMP_MODEL: "780G",
        SENSOR_KEY_LASTSG_MGDL: None,
    }
    result = _resolve(parsed, _phone("120 mg/dL"))

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[DEVICE_PUMP_SERIAL] == "test-pump"


def test_stale_carelink_uses_phone_and_keeps_other_carelink_fields():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    original_alarm = stale[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]
    result = _resolve(stale, _phone("↑ 160 mg/dL", "Active Insulin 0.2 U"))

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160
    assert result[SENSOR_KEY_RESERVOIR_LEVEL] == 40
    assert result[BINARY_SENSOR_KEY_PUMP_COMM_STATE] is True
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 0.2
    assert stale[SENSOR_KEY_LASTSG_MGDL] == 100
    assert stale[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] is original_alarm


def test_phone_without_insulin_does_not_keep_stale_active_insulin():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(stale, _phone("130 mg/dL", "Active Insulin — U"))
    assert result[SENSOR_KEY_ACTIVE_INSULIN] is None


def test_fresh_carelink_is_kept_and_phone_is_ignored():
    fresh = _carelink(110, NOW - timedelta(minutes=2))
    result = _resolve(fresh, _phone("↑ 200 mg/dL", "Active Insulin 9 U"))

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 110
    assert result[SENSOR_KEY_LASTSG_TREND] == "UP"
    assert result[BINARY_SENSOR_KEY_PUMP_COMM_STATE] is False
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == (
        "BC_SID_HIGH_SG_CHECK_BG"
    )
    assert result[f"{SENSOR_KEY_LASTSG_MGDL}_attributes"]["data_source"] == (
        DATA_SOURCE_CARELINK
    )


def test_carelink_exactly_at_stale_limit_is_still_fresh():
    fresh = _carelink(110, NOW - timedelta(minutes=12))
    stale = _carelink(110, NOW - timedelta(minutes=12, seconds=1))

    kept = _resolve(fresh, _phone("↑ 200 mg/dL"))
    replaced = _resolve(stale, _phone("↑ 200 mg/dL"))

    assert kept[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert kept[SENSOR_KEY_LASTSG_MGDL] == 110
    assert replaced[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert replaced[SENSOR_KEY_LASTSG_MGDL] == 200


def test_simulated_outage_ignores_fresh_carelink_data():
    fresh = _carelink(110, NOW - timedelta(minutes=1))
    result = _resolve(fresh, _phone("↓ 88 mg/dL"), carelink_failed=True)

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 88
    assert SENSOR_KEY_RESERVOIR_LEVEL not in result
    assert result[DEVICE_PUMP_SERIAL] == "unavailable"


def test_simulated_outage_without_phone_does_not_fabricate_data():
    fresh = _carelink(110, NOW - timedelta(minutes=1))
    assert _resolve(fresh, None, carelink_failed=True) is None


def test_stale_carelink_without_phone_passes_through():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(stale, _phone("---", "Updating…"))

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 100
    assert result[BINARY_SENSOR_KEY_PUMP_COMM_STATE] is False


def test_empty_carelink_without_phone_passes_through():
    parsed = {DEVICE_PUMP_SERIAL: "test-pump", SENSOR_KEY_LASTSG_MGDL: None}
    result = _resolve(parsed, None)

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] is None


def test_api_failure_without_phone_returns_no_data():
    assert _resolve(None, None, carelink_failed=True) is None


def test_fallback_disabled_keeps_stale_carelink_data():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(stale, _phone("↑ 180 mg/dL"), fallback=FallbackSettings())

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 100


def test_immediate_recovery_when_carelink_is_fresh_again():
    fresh = _carelink(121, NOW - timedelta(minutes=1))
    result = _resolve(fresh, _phone("↑ 190 mg/dL"))

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 121


def test_limit_alerts_and_clear_when_back_in_range():
    high = _resolve(
        None,
        _phone("210 mg/dL"),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
    )
    low = _resolve(
        None,
        _phone("69 mg/dL"),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
    )
    inside = _resolve(
        None,
        _phone("120 mg/dL"),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
    )
    on_high_limit = _resolve(
        None,
        _phone("180 mg/dL"),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
    )
    only_high = _resolve(
        None,
        _phone("60 mg/dL"),
        carelink_failed=True,
        high_limit=180,
        low_limit=None,
    )

    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION] == high[SENSOR_KEY_LASTSG_TIMESTAMP]
    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["message"] == SIMULATED_HIGH_ALERT
    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_HIGH_ID
    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["limit_mgdl"] == 180
    assert low[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["message"] == SIMULATED_LOW_ALERT
    assert low[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_LOW_ID
    assert inside[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert inside[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}
    assert on_high_limit[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert only_high[SENSOR_KEY_ACTIVE_NOTIFICATION] is None


def test_stale_alarm_is_cleared_when_phone_glucose_is_in_range():
    stale = _carelink(250, NOW - timedelta(minutes=25))
    result = _resolve(stale, _phone("110 mg/dL"), high_limit=180, low_limit=70)
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}


def test_delta_ignores_same_timestamp_and_old_readings():
    phone_time = NOW - timedelta(minutes=1)
    recent = _resolve(
        None,
        _phone("150 mg/dL", when=phone_time),
        carelink_failed=True,
        previous_readings=[
            (phone_time - timedelta(minutes=5), 130),
            (phone_time, 140),
        ],
    )
    old = _resolve(
        None,
        _phone("150 mg/dL", when=phone_time),
        carelink_failed=True,
        previous_readings=[(phone_time - timedelta(minutes=45), 100)],
    )
    exact_window = _resolve(
        None,
        _phone("150 mg/dL", when=phone_time),
        carelink_failed=True,
        previous_readings=[(phone_time - timedelta(minutes=30), 120)],
    )

    assert recent[SENSOR_KEY_SG_DELTA] == 20
    assert old[SENSOR_KEY_SG_DELTA] is None
    assert exact_window[SENSOR_KEY_SG_DELTA] == 30


def test_fallback_settings_are_optional_for_existing_entries():
    legacy = fallback_settings({"cl_token": "token", "scan_interval": 60}, {})
    assert legacy.enabled is False
    assert legacy.stale_minutes == 12
    assert legacy.phone_notification_entity == ""
    assert legacy.phone_hybrid_mode is False
    assert legacy.hybrid_enabled is False


def test_options_override_config_data_and_blank_disables_fallback():
    data = {CONF_PHONE_NOTIFICATION_ENTITY: "sensor.phone_last_notification"}
    options = {CONF_PHONE_NOTIFICATION_ENTITY: ""}
    settings = fallback_settings(data, options)
    assert settings.enabled is False

    kept = fallback_settings(data, {})
    assert kept.phone_notification_entity == "sensor.phone_last_notification"
    assert kept.enabled is True


def test_clean_fallback_options_strips_and_clamps_minutes():
    cleaned = clean_fallback_options(
        {
            CONF_PHONE_NOTIFICATION_ENTITY: "  sensor.phone_last_notification  ",
            CONF_FALLBACK_STALE_MINUTES: 1,
        }
    )
    assert cleaned[CONF_PHONE_NOTIFICATION_ENTITY] == "sensor.phone_last_notification"
    assert cleaned[CONF_FALLBACK_STALE_MINUTES] == 5
    assert clean_fallback_options({CONF_FALLBACK_STALE_MINUTES: 90})[
        CONF_FALLBACK_STALE_MINUTES
    ] == 60
    assert clean_fallback_options({CONF_FALLBACK_STALE_MINUTES: "nope"})[
        CONF_FALLBACK_STALE_MINUTES
    ] == 12
    assert clean_fallback_options({})[CONF_PHONE_HYBRID_MODE] is False
    assert clean_fallback_options({CONF_PHONE_HYBRID_MODE: True})[
        CONF_PHONE_HYBRID_MODE
    ] is True


def test_cached_phone_reading_beats_stale_active_notification_count():
    fresh_at = NOW - timedelta(minutes=1)
    stale_at = NOW - timedelta(minutes=12)
    cached = PhoneReading(
        mgdl=154,
        mmol=round(154 * MGDL_TO_MMOL, 2),
        trend="UP",
        active_insulin=1.2,
        timestamp=fresh_at,
    )
    prefix = f"{PACKAGE}_100"
    active = State(
        "1",
        {
            f"android.title_{prefix}": "↑ 100 mg/dL",
            f"{prefix}_post_time": _ms(stale_at),
            f"{prefix}_channel_id": "STATUS_CHANNEL_ID_1",
        },
    )
    empty_channel = _phone("", "", channel="PUMP_NOTIFICATION_CHANNEL")

    without_cache = read_phone_reading(empty_channel, active, STALE_MINUTES, NOW)
    with_cache = read_phone_reading(
        empty_channel, active, STALE_MINUTES, NOW, cached=cached
    )
    expired = PhoneReading(
        mgdl=140,
        mmol=round(140 * MGDL_TO_MMOL, 2),
        trend="NONE",
        active_insulin=1.0,
        timestamp=NOW - timedelta(minutes=13),
    )

    assert without_cache is not None and without_cache.mgdl == 100
    assert with_cache is not None and with_cache.mgdl == 154
    assert with_cache.timestamp == fresh_at
    assert (
        read_phone_reading(
            empty_channel, None, STALE_MINUTES, NOW, cached=expired
        )
        is None
    )


def test_glucose_delta_ignores_one_minute_iob_repost_duplicate():
    first = NOW - timedelta(minutes=6)
    second = NOW - timedelta(minutes=1)
    repost = NOW - timedelta(seconds=20)
    result = _resolve(
        None,
        _phone("↑ 119 mg/dL", "Active Insulin 1.15 U", when=repost),
        carelink_failed=True,
        previous_readings=[(first, 100), (second, 119)],
        previous_phone_mgdl=119,
        previous_phone_first_seen=second,
    )

    assert result[SENSOR_KEY_LASTSG_MGDL] == 119
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == second
    assert result[SENSOR_KEY_SG_DELTA] == 19
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 1.15


def test_one_stale_carelink_poll_stays_on_carelink():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(
        stale,
        _phone("↑ 160 mg/dL"),
        consecutive_stale_polls=1,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 100


def test_two_stale_carelink_polls_switch_to_phone_fallback():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(
        stale,
        _phone("↑ 160 mg/dL"),
        consecutive_stale_polls=2,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160


def test_hard_carelink_failure_switches_to_fallback_immediately():
    result = _resolve(
        None,
        _phone("↑ 160 mg/dL"),
        carelink_failed=True,
        consecutive_stale_polls=0,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160


def test_fallback_stays_active_on_later_stale_poll_without_rehysteresis():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(
        stale,
        _phone("↑ 160 mg/dL"),
        consecutive_stale_polls=1,
        already_in_fallback=True,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160


def _hybrid(**overrides) -> FallbackSettings:
    values = {
        "phone_notification_entity": "sensor.phone_last_notification",
        "stale_minutes": STALE_MINUTES,
        "phone_hybrid_mode": True,
    }
    values.update(overrides)
    return FallbackSettings(**values)


def test_hybrid_disabled_keeps_fresh_carelink_when_phone_is_newer():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 40, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 41, tzinfo=timezone.utc)
    fresh = _carelink(120, carelink_at)
    result = _resolve(
        fresh,
        _phone("↓ 105 mg/dL", "Active Insulin 1.4 U", when=phone_at),
        now=now,
        fallback=_enabled(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == carelink_at
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 3.0


def test_hybrid_same_glucose_iob_repost_stays_on_carelink():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 36, 10, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 37, tzinfo=timezone.utc)
    fresh = _carelink(120, carelink_at)
    result = _resolve(
        fresh,
        _phone("120 mg/dL", "Active Insulin 1.15 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == carelink_at
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 3.0
    assert result[SENSOR_KEY_RESERVOIR_LEVEL] == 40


def test_hybrid_overlays_newer_phone_glucose_and_keeps_carelink_pump_fields():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 40, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 41, tzinfo=timezone.utc)
    fresh = _carelink(120, carelink_at)
    result = _resolve(
        fresh,
        _phone("↓ 105 mg/dL", "Active Insulin 1.4 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
        previous_readings=[(carelink_at, 120)],
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert result[SENSOR_KEY_LASTSG_MGDL] == 105
    assert result[SENSOR_KEY_LASTSG_MMOL] == round(105 * MGDL_TO_MMOL, 2)
    assert result[SENSOR_KEY_LASTSG_TREND] == "DOWN"
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == phone_at
    assert result[SENSOR_KEY_SG_DELTA] == -15
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 1.4
    assert result[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert result[SENSOR_KEY_RESERVOIR_LEVEL] == 40
    assert result[SENSOR_KEY_SENSOR_DURATION_HOURS] == 120
    assert result[BINARY_SENSOR_KEY_PUMP_COMM_STATE] is False
    assert result[f"{SENSOR_KEY_LASTSG_MGDL}_attributes"]["data_source"] == (
        DATA_SOURCE_PHONE_HYBRID
    )
    assert fresh[SENSOR_KEY_LASTSG_MGDL] == 120


def test_hybrid_same_glucose_after_missed_carelink_cycle():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 40, 10, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 42, tzinfo=timezone.utc)
    fresh = _carelink(120, carelink_at)
    result = _resolve(
        fresh,
        _phone("120 mg/dL", "Active Insulin 1.1 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == phone_at
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 1.1
    assert result[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert result[SENSOR_KEY_RESERVOIR_LEVEL] == 40


def test_hybrid_hard_failure_still_uses_phone_fallback():
    result = _resolve(
        None,
        _phone("↑ 160 mg/dL", "Active Insulin 1.0 U"),
        carelink_failed=True,
        fallback=_hybrid(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160


def test_hybrid_two_stale_polls_switch_to_phone_fallback():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(
        stale,
        _phone("↑ 160 mg/dL"),
        consecutive_stale_polls=2,
        fallback=_hybrid(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160


def test_hybrid_one_stale_poll_does_not_switch_to_fallback():
    stale = _carelink(100, NOW - timedelta(minutes=20))
    result = _resolve(
        stale,
        _phone("↑ 160 mg/dL"),
        consecutive_stale_polls=1,
        fallback=_hybrid(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert result[SENSOR_KEY_LASTSG_MGDL] == 160
    assert result[SENSOR_KEY_RESERVOIR_LEVEL] == 40


def test_hybrid_does_not_simulate_or_clear_carelink_alerts():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 40, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 41, tzinfo=timezone.utc)
    high = _resolve(
        _carelink(120, carelink_at),
        _phone("↑ 210 mg/dL", "Active Insulin 1.4 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
        high_limit=180,
        low_limit=70,
    )
    in_range = _resolve(
        _carelink(120, carelink_at),
        _phone("↓ 105 mg/dL", "Active Insulin 1.4 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
        high_limit=180,
        low_limit=70,
    )
    low = _resolve(
        _carelink(120, carelink_at),
        _phone("↓ 65 mg/dL", "Active Insulin 1.4 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
        high_limit=180,
        low_limit=70,
    )
    fallback_high = _resolve(
        None,
        _phone("↑ 210 mg/dL", when=phone_at),
        carelink_failed=True,
        now=now,
        fallback=_hybrid(),
        high_limit=180,
        low_limit=70,
    )

    assert high[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert high[SENSOR_KEY_LASTSG_MGDL] == 210
    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION] == carelink_at
    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == (
        "BC_SID_HIGH_SG_CHECK_BG"
    )
    assert high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS].get("message") != (
        SIMULATED_HIGH_ALERT
    )
    assert in_range[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert in_range[SENSOR_KEY_ACTIVE_NOTIFICATION] == carelink_at
    assert in_range[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == (
        "BC_SID_HIGH_SG_CHECK_BG"
    )
    assert low[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert low[SENSOR_KEY_LASTSG_MGDL] == 65
    assert low[SENSOR_KEY_ACTIVE_NOTIFICATION] == carelink_at
    assert low[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == (
        "BC_SID_HIGH_SG_CHECK_BG"
    )
    assert low[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS].get("message") != (
        SIMULATED_LOW_ALERT
    )
    assert fallback_high[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert fallback_high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["message"] == (
        SIMULATED_HIGH_ALERT
    )
    assert fallback_high[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == (
        SIMULATED_HIGH_ID
    )


def test_hybrid_iob_repost_keeps_first_seen_glucose_timestamp():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    first_seen = datetime(2026, 6, 1, 14, 41, 12, tzinfo=timezone.utc)
    repost = datetime(2026, 6, 1, 14, 43, 49, tzinfo=timezone.utc)
    later = datetime(2026, 6, 1, 14, 46, 42, tzinfo=timezone.utc)
    changed = datetime(2026, 6, 1, 14, 44, 0, tzinfo=timezone.utc)
    held = _resolve(
        _carelink(180, carelink_at),
        _phone("210 mg/dL", "Active Insulin 1.05 U", when=repost),
        now=repost + timedelta(seconds=20),
        fallback=_hybrid(),
        previous_phone_mgdl=210,
        previous_phone_first_seen=first_seen,
        previous_readings=[(carelink_at, 180), (first_seen, 210)],
    )
    advanced = _resolve(
        _carelink(180, carelink_at),
        _phone("210 mg/dL", "Active Insulin 0.95 U", when=later),
        now=later + timedelta(seconds=10),
        fallback=_hybrid(),
        previous_phone_mgdl=210,
        previous_phone_first_seen=first_seen,
    )
    changed_value = _resolve(
        _carelink(180, carelink_at),
        _phone("↓ 214 mg/dL", "Active Insulin 0.95 U", when=changed),
        now=changed + timedelta(seconds=10),
        fallback=_hybrid(),
        previous_phone_mgdl=210,
        previous_phone_first_seen=first_seen,
    )

    assert held[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert held[SENSOR_KEY_LASTSG_MGDL] == 210
    assert held[SENSOR_KEY_LASTSG_TIMESTAMP] == first_seen
    assert held[SENSOR_KEY_LASTSG_TREND] == "NONE"
    assert held[SENSOR_KEY_ACTIVE_INSULIN] == 1.05
    assert advanced[SENSOR_KEY_LASTSG_TIMESTAMP] == later
    assert advanced[SENSOR_KEY_ACTIVE_INSULIN] == 0.95
    assert changed_value[SENSOR_KEY_LASTSG_MGDL] == 214
    assert changed_value[SENSOR_KEY_LASTSG_TIMESTAMP] == changed
    assert changed_value[SENSOR_KEY_LASTSG_TREND] == "DOWN"


def test_hybrid_keeps_carelink_iob_when_phone_has_none():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 40, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 41, tzinfo=timezone.utc)
    result = _resolve(
        _carelink(120, carelink_at),
        _phone("↓ 105 mg/dL", "Active Insulin — U", when=phone_at),
        now=now,
        fallback=_hybrid(),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 3.0


def test_limit_and_simulate_parsers():
    assert parse_limit("180") == 180
    assert parse_limit(70.5) == 70.5
    assert parse_limit("unavailable") is None
    assert parse_limit("unknown") is None
    assert parse_limit(None) is None
    assert parse_limit(True) is None
    assert parse_limit("high") is None
    assert is_on_state("on") is True
    assert is_on_state(" ON ") is True
    assert is_on_state("off") is False
    assert is_on_state(None) is False
    assert is_on_state(True) is False


def test_legacy_fallback_settings_get_default_snooze_minutes():
    settings = fallback_settings({"cl_token": "token"}, {})
    assert settings.high_snooze_minutes == 40
    assert settings.low_snooze_minutes == 15
    assert settings.high_snooze_entity == ""
    assert settings.low_snooze_entity == ""
    cleaned = clean_fallback_options(
        {
            CONF_FALLBACK_HIGH_SNOOZE_MINUTES: 300,
            CONF_FALLBACK_LOW_SNOOZE_MINUTES: -4,
        }
    )
    assert cleaned[CONF_FALLBACK_HIGH_SNOOZE_MINUTES] == 240
    assert cleaned[CONF_FALLBACK_LOW_SNOOZE_MINUTES] == 0
    assert clean_fallback_options({CONF_FALLBACK_HIGH_SNOOZE_MINUTES: "nope"})[
        CONF_FALLBACK_HIGH_SNOOZE_MINUTES
    ] == 40


def test_classify_glucose_alert_message_ids():
    assert classify_glucose_alert("BC_SID_HIGH_SG_CHECK_BG") == "high"
    assert classify_glucose_alert("BC_SID_SG_APPROACH_HIGH_LIMIT_CHECK_BG") == "high"
    assert classify_glucose_alert("BC_SID_LOW_SD_CHECK_BG") == "low"
    assert classify_glucose_alert("BC_SID_LOW_SG_CHECK_BG") == "low"
    assert classify_glucose_alert("BC_MESSAGE_SG_UNDER_50_MG_DL") == "low"
    assert classify_glucose_alert(SIMULATED_HIGH_ID) == "high"
    assert classify_glucose_alert(SIMULATED_LOW_ID) == "low"
    assert classify_glucose_alert("BC_MESSAGE_PUMP_BATTERY_OUT_LIMIT") is None
    assert classify_glucose_alert(None) is None


def test_resolve_snooze_minutes_prefers_valid_entity_then_default():
    assert parse_snooze_minutes("20") == 20
    assert parse_snooze_minutes(0) == 0
    assert parse_snooze_minutes("unavailable") is None
    assert parse_snooze_minutes(-1) is None
    assert resolve_snooze_minutes("25", 40) == 25
    assert resolve_snooze_minutes("0", 40) == 0
    assert resolve_snooze_minutes("unavailable", 40) == 40
    assert resolve_snooze_minutes(None, 15) == 15
    assert resolve_snooze_minutes("nope", 15) == 15


def test_carelink_pump_alarm_is_recorded_per_direction():
    tracker = empty_last_alert_tracker()
    high_at = NOW - timedelta(minutes=6)
    low_at = NOW - timedelta(minutes=3)
    note_carelink_glucose_alerts(
        tracker,
        {
            SENSOR_KEY_LAST_ALARM: high_at,
            SENSOR_KEY_LAST_ALARM_ATTRS: {"messageId": "BC_SID_HIGH_SG_CHECK_BG"},
            SENSOR_KEY_ACTIVE_NOTIFICATION: high_at,
            SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS: {
                "messageId": "BC_SID_SG_APPROACH_HIGH_LIMIT_CHECK_BG"
            },
        },
    )
    note_carelink_glucose_alerts(
        tracker,
        {
            SENSOR_KEY_LAST_ALARM: low_at,
            SENSOR_KEY_LAST_ALARM_ATTRS: {"messageId": "BC_SID_LOW_SG_CHECK_BG"},
        },
    )
    note_carelink_glucose_alerts(
        tracker,
        {
            SENSOR_KEY_LAST_ALARM: NOW,
            SENSOR_KEY_LAST_ALARM_ATTRS: {
                "messageId": "BC_MESSAGE_PUMP_BATTERY_OUT_LIMIT"
            },
        },
    )
    assert tracker["high"] == high_at
    assert tracker["low"] == low_at


def _high_fallback(when, last_alert_ts, **overrides):
    values = {
        "carelink_failed": True,
        "high_limit": 180,
        "low_limit": 70,
        "high_snooze_minutes": 40,
        "low_snooze_minutes": 15,
        "last_alert_ts": last_alert_ts,
        "now": when,
    }
    values.update(overrides)
    return _resolve(None, _phone("↑ 210 mg/dL", when=when - timedelta(minutes=1)), **values)


def _low_fallback(when, last_alert_ts, **overrides):
    values = {
        "carelink_failed": True,
        "high_limit": 180,
        "low_limit": 70,
        "high_snooze_minutes": 40,
        "low_snooze_minutes": 15,
        "last_alert_ts": last_alert_ts,
        "now": when,
    }
    values.update(overrides)
    return _resolve(None, _phone("↓ 65 mg/dL", when=when - timedelta(minutes=1)), **values)


def test_real_pump_high_alarm_suppresses_simulated_fallback_alert():
    tracker = empty_last_alert_tracker()
    tracker["high"] = NOW - timedelta(minutes=6)
    result = _high_fallback(NOW, tracker)
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}
    assert tracker["high"] == NOW - timedelta(minutes=6)


def test_real_pump_low_alarm_suppresses_simulated_fallback_alert():
    tracker = empty_last_alert_tracker()
    tracker["low"] = NOW - timedelta(minutes=6)
    result = _low_fallback(NOW, tracker)
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}


def test_simulated_alert_fires_once_snooze_elapses():
    tracker = empty_last_alert_tracker()
    tracker["high"] = NOW - timedelta(minutes=40)
    result = _high_fallback(NOW, tracker)
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_HIGH_ID
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["snooze_minutes"] == 40
    assert tracker["high"] == NOW


def test_simulated_alert_fires_then_clears_on_next_poll_during_snooze():
    tracker = empty_last_alert_tracker()
    first = _high_fallback(NOW, tracker)
    second = _high_fallback(NOW + timedelta(minutes=1), tracker)
    later = _high_fallback(NOW + timedelta(minutes=40), tracker)

    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["message"] == SIMULATED_HIGH_ALERT
    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["source"] == DATA_SOURCE_PHONE_FALLBACK
    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["glucose_mgdl"] == 210
    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["limit_mgdl"] == 180
    assert second[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert second[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}
    assert later[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
    assert later[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_HIGH_ID


def test_rapid_boundary_oscillation_does_not_repeat_low_alert():
    tracker = empty_last_alert_tracker()
    low = _resolve(
        None,
        _phone("69 mg/dL", when=NOW - timedelta(minutes=1)),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
        high_snooze_minutes=40,
        low_snooze_minutes=15,
        last_alert_ts=tracker,
        now=NOW,
    )
    inside = _resolve(
        None,
        _phone("70 mg/dL", when=NOW),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
        high_snooze_minutes=40,
        low_snooze_minutes=15,
        last_alert_ts=tracker,
        now=NOW + timedelta(minutes=1),
    )
    low_again = _resolve(
        None,
        _phone("69 mg/dL", when=NOW + timedelta(minutes=1)),
        carelink_failed=True,
        high_limit=180,
        low_limit=70,
        high_snooze_minutes=40,
        low_snooze_minutes=15,
        last_alert_ts=tracker,
        now=NOW + timedelta(minutes=2),
    )

    assert low[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_LOW_ID
    assert inside[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert tracker["low"] == NOW
    assert low_again[SENSOR_KEY_ACTIVE_NOTIFICATION] is None
    assert low_again[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS] == {}


def test_snooze_zero_keeps_legacy_immediate_alert_behavior():
    tracker = empty_last_alert_tracker()
    first = _high_fallback(NOW, tracker, high_snooze_minutes=0)
    second = _high_fallback(NOW + timedelta(minutes=1), tracker, high_snooze_minutes=0)

    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
    assert first[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["snooze_minutes"] == 0
    assert second[SENSOR_KEY_ACTIVE_NOTIFICATION] is not None
    assert second[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == SIMULATED_HIGH_ID


def test_hybrid_still_never_fires_simulated_alerts_with_snooze_tracker():
    carelink_at = datetime(2026, 6, 1, 14, 35, tzinfo=timezone.utc)
    phone_at = datetime(2026, 6, 1, 14, 40, tzinfo=timezone.utc)
    now = datetime(2026, 6, 1, 14, 41, tzinfo=timezone.utc)
    tracker = empty_last_alert_tracker()
    result = _resolve(
        _carelink(120, carelink_at),
        _phone("↑ 210 mg/dL", "Active Insulin 1.4 U", when=phone_at),
        now=now,
        fallback=_hybrid(),
        high_limit=180,
        low_limit=70,
        high_snooze_minutes=0,
        low_snooze_minutes=0,
        last_alert_ts=tracker,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION] == carelink_at
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS]["messageId"] == (
        "BC_SID_HIGH_SG_CHECK_BG"
    )
    assert result[SENSOR_KEY_ACTIVE_NOTIFICATION_ATTRS].get("message") != (
        SIMULATED_HIGH_ALERT
    )
    assert tracker["high"] is None
    assert tracker["low"] is None


def test_unparseable_minimed_status_is_detected():
    disconnected = _phone("--- mg/dL", "Reconnecting to pump…")
    connecting = _phone("Connecting")
    valid = _phone("↑ 142 mg/dL")
    other_app = _phone("Hello", package="com.whatsapp", channel="messages")

    assert classify_phone_status(disconnected) == "unparseable"
    assert phone_notification_is_unparseable(connecting) is True
    assert classify_phone_status(valid) == "valid"
    assert classify_phone_status(other_app) == "absent"
    assert phone_notification_is_unparseable(other_app) is False


def test_reconnect_settle_skips_fresh_cached_notification():
    reconnect_at = NOW - timedelta(seconds=10)
    previous = PhoneReading(
        mgdl=120,
        mmol=round(120 * MGDL_TO_MMOL, 2),
        trend="NONE",
        active_insulin=1.0,
        timestamp=NOW - timedelta(minutes=6),
    )
    skipped = read_phone_reading(
        _phone("120 mg/dL", when=reconnect_at),
        None,
        STALE_MINUTES,
        NOW,
        cached=previous,
        awaiting_settle=True,
    )
    accepted = read_phone_reading(
        _phone("118 mg/dL", when=NOW - timedelta(seconds=25)),
        None,
        STALE_MINUTES,
        NOW,
        cached=previous,
        awaiting_settle=True,
    )

    assert skipped is not None and skipped.mgdl == 120
    assert skipped.timestamp == previous.timestamp
    assert accepted is not None and accepted.mgdl == 118
    assert phone_reading_is_settled(accepted, NOW) is True
    assert phone_reading_is_settled(
        PhoneReading(120, 6.66, "NONE", 1.0, reconnect_at), NOW
    ) is False


def test_reconnect_settle_accepts_same_glucose_after_window():
    settled_at = NOW - timedelta(seconds=25)
    result = _resolve(
        None,
        _phone("120 mg/dL", when=settled_at),
        carelink_failed=True,
        phone_awaiting_settle=True,
        previous_phone_mgdl=120,
        previous_phone_first_seen=NOW - timedelta(minutes=8),
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == settled_at


def test_reconnect_settle_does_not_publish_unsettled_reading_as_new():
    previous = PhoneReading(
        mgdl=120,
        mmol=round(120 * MGDL_TO_MMOL, 2),
        trend="NONE",
        active_insulin=1.0,
        timestamp=NOW - timedelta(minutes=6),
    )
    result = _resolve(
        None,
        _phone("120 mg/dL", when=NOW - timedelta(seconds=8)),
        carelink_failed=True,
        phone_awaiting_settle=True,
        cached_reading=previous,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == previous.timestamp


def test_normal_phone_update_is_not_delayed_without_disconnect():
    fresh = NOW - timedelta(seconds=8)
    result = _resolve(
        None,
        _phone("↓ 118 mg/dL", when=fresh),
        carelink_failed=True,
        phone_awaiting_settle=False,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_FALLBACK
    assert result[SENSOR_KEY_LASTSG_MGDL] == 118
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == fresh


def test_hybrid_reconnect_settle_keeps_carelink_until_phone_reading_settles():
    carelink_at = NOW - timedelta(minutes=6)
    unsettled = _resolve(
        _carelink(120, carelink_at),
        _phone("↓ 105 mg/dL", when=NOW - timedelta(seconds=9)),
        fallback=_hybrid(),
        phone_awaiting_settle=True,
    )
    settled_at = NOW - timedelta(seconds=25)
    settled = _resolve(
        _carelink(120, carelink_at),
        _phone("↓ 105 mg/dL", when=settled_at),
        fallback=_hybrid(),
        phone_awaiting_settle=True,
    )
    continuous = _resolve(
        _carelink(120, carelink_at),
        _phone("↓ 105 mg/dL", when=NOW - timedelta(seconds=9)),
        fallback=_hybrid(),
        phone_awaiting_settle=False,
    )

    assert unsettled[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_CARELINK
    assert unsettled[SENSOR_KEY_LASTSG_MGDL] == 120
    assert settled[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert settled[SENSOR_KEY_LASTSG_MGDL] == 105
    assert settled[SENSOR_KEY_LASTSG_TIMESTAMP] == settled_at
    assert continuous[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert continuous[SENSOR_KEY_LASTSG_MGDL] == 105


def test_hybrid_same_glucose_is_accepted_after_reconnect_settle():
    carelink_at = NOW - timedelta(minutes=8)
    settled_at = NOW - timedelta(seconds=30)
    result = _resolve(
        _carelink(120, carelink_at),
        _phone("120 mg/dL", "Active Insulin 1.1 U", when=settled_at),
        fallback=_hybrid(),
        phone_awaiting_settle=True,
    )

    assert result[SENSOR_KEY_DATA_SOURCE] == DATA_SOURCE_PHONE_HYBRID
    assert result[SENSOR_KEY_LASTSG_MGDL] == 120
    assert result[SENSOR_KEY_LASTSG_TIMESTAMP] == settled_at
    assert result[SENSOR_KEY_ACTIVE_INSULIN] == 1.1
