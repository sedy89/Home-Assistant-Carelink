"""Keep last valid pump battery and reservoir when CareLink reports a disconnect.

When the phone loses Bluetooth to the pump, CareLink can report ``0`` for both
pump battery and reservoir. Those zeros are not real empty/dead values. A
genuine ``0%`` reservoir is kept when the pump is still connected.
"""
from __future__ import annotations

from typing import Any

from .const import (
    BINARY_SENSOR_KEY_CONDUIT_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE,
    BINARY_SENSOR_KEY_PUMP_COMM_STATE,
    SENSOR_KEY_ACTIVE_INSULIN,
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_RESERVOIR_AMOUNT,
    SENSOR_KEY_RESERVOIR_LEVEL,
    SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
    UNAVAILABLE,
)

PUMP_LEVEL_CACHE_KEYS = (
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_RESERVOIR_LEVEL,
    SENSOR_KEY_RESERVOIR_AMOUNT,
    SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
)


def empty_pump_level_cache() -> dict[str, float | int | None]:
    """Return a fresh last-valid pump battery and reservoir cache."""
    return {key: None for key in PUMP_LEVEL_CACHE_KEYS}


def apply_disconnected_pump_level_guard(
    parsed: dict,
    recent: dict | None = None,
    previous: dict | None = None,
) -> tuple[dict, dict]:
    """Replace bogus disconnected zeros and remember genuine connected values.

    Returns the sanitized payload and the updated last-valid cache. Missing
    last-valid values become ``None``, matching the integration's unavailable
    sensor pattern.
    """
    data = dict(parsed)
    cache = empty_pump_level_cache()
    if isinstance(previous, dict):
        for key in PUMP_LEVEL_CACHE_KEYS:
            cache[key] = previous.get(key)

    recent = recent if isinstance(recent, dict) else {}
    battery = _effective_battery_percent(data, recent)
    if battery is not None:
        data[SENSOR_KEY_PUMP_BATTERY_LEVEL] = battery

    if _should_hold_pump_levels(data, recent, battery):
        for key in PUMP_LEVEL_CACHE_KEYS:
            current = _as_number(data.get(key))
            if current is None or current == 0:
                held = cache.get(key)
                data[key] = held if held is not None else UNAVAILABLE
        return data, cache

    _remember_connected_levels(cache, data, battery)
    return data, cache


def pump_link_disconnected(parsed: dict, recent: dict | None = None) -> bool:
    """True when CareLink reports the pump or conduit link is down."""
    recent = recent if isinstance(recent, dict) else {}
    flags = (
        _flag(parsed, recent, BINARY_SENSOR_KEY_PUMP_COMM_STATE, "pumpCommunicationState"),
        _flag(parsed, recent, BINARY_SENSOR_KEY_CONDUIT_IN_RANGE, "conduitInRange"),
        _flag(
            parsed,
            recent,
            BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
            "conduitMedicalDeviceInRange",
        ),
    )
    return any(value is False for value in flags)


def pump_link_connected(parsed: dict, recent: dict | None = None) -> bool:
    """True when CareLink reports an active pump communication path."""
    recent = recent if isinstance(recent, dict) else {}
    flags = (
        _flag(parsed, recent, BINARY_SENSOR_KEY_PUMP_COMM_STATE, "pumpCommunicationState"),
        _flag(parsed, recent, BINARY_SENSOR_KEY_CONDUIT_IN_RANGE, "conduitInRange"),
        _flag(
            parsed,
            recent,
            BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
            "conduitMedicalDeviceInRange",
        ),
    )
    return any(value is True for value in flags)


def _should_hold_pump_levels(
    parsed: dict, recent: dict, battery: float | int | None
) -> bool:
    reservoir_zero = _reservoir_reports_zero(parsed)
    battery_zero = battery is None or float(battery) == 0
    both_zero = battery_zero and reservoir_zero
    disconnected = pump_link_disconnected(parsed, recent)
    connected = pump_link_connected(parsed, recent)
    telemetry_missing = _pump_telemetry_missing(parsed, recent)

    # Genuine empty reservoir: pump is connected and battery is still above 0.
    if (
        connected
        and not disconnected
        and battery is not None
        and float(battery) > 0
        and reservoir_zero
    ):
        return False

    zeros_or_missing = battery_zero or reservoir_zero or _levels_missing(parsed)
    if disconnected and zeros_or_missing:
        return True
    if both_zero:
        # Simultaneous 0/0 is the disconnect signature even if a stale flag
        # still says connected. A live battery above 0 is required to trust 0%.
        return True
    if telemetry_missing and zeros_or_missing:
        return True
    return False


def _remember_connected_levels(
    cache: dict, parsed: dict, battery: float | int | None
) -> None:
    if battery is not None and float(battery) > 0:
        cache[SENSOR_KEY_PUMP_BATTERY_LEVEL] = battery
    for key in (
        SENSOR_KEY_RESERVOIR_LEVEL,
        SENSOR_KEY_RESERVOIR_AMOUNT,
        SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
    ):
        number = _as_number(parsed.get(key))
        if number is not None:
            cache[key] = _store_number(number)


def _effective_battery_percent(parsed: dict, recent: dict) -> float | int | None:
    """Prefer pump battery percent, then medical-device percent, like Nightscout."""
    pump = _as_number(parsed.get(SENSOR_KEY_PUMP_BATTERY_LEVEL))
    if pump is None:
        pump = _as_number(recent.get("pumpBatteryLevelPercent"))
    medical = _as_number(recent.get("medicalDeviceBatteryLevelPercent"))
    if pump is not None and pump != 0:
        return _store_number(pump)
    if medical is not None and medical != 0:
        return _store_number(medical)
    if pump is not None:
        return _store_number(pump)
    if medical is not None:
        return _store_number(medical)
    return None


def _reservoir_reports_zero(parsed: dict) -> bool:
    level = _as_number(parsed.get(SENSOR_KEY_RESERVOIR_LEVEL))
    units = _as_number(parsed.get(SENSOR_KEY_RESERVOIR_REMAINING_UNITS))
    if level == 0:
        return True
    return level is None and units == 0


def _levels_missing(parsed: dict) -> bool:
    battery = _as_number(parsed.get(SENSOR_KEY_PUMP_BATTERY_LEVEL))
    level = _as_number(parsed.get(SENSOR_KEY_RESERVOIR_LEVEL))
    units = _as_number(parsed.get(SENSOR_KEY_RESERVOIR_REMAINING_UNITS))
    return battery is None and level is None and units is None


def _pump_telemetry_missing(parsed: dict, recent: dict) -> bool:
    if not pump_link_connected(parsed, recent) and not pump_link_disconnected(
        parsed, recent
    ):
        return True
    if _active_insulin_missing(parsed, recent):
        return True
    sensor_in_range = _flag(
        parsed,
        recent,
        BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE,
        "conduitSensorInRange",
    )
    # Sensor range alone does not prove a pump disconnect. A missing sensor
    # flag is recorded so incomplete telemetry can be distinguished from a
    # connected pump that is simply out of sensor range.
    return sensor_in_range is None and not pump_link_connected(parsed, recent)


def _active_insulin_missing(parsed: dict, recent: dict) -> bool:
    if _as_number(parsed.get(SENSOR_KEY_ACTIVE_INSULIN)) is not None:
        return False
    insulin = recent.get("activeInsulin")
    if isinstance(insulin, dict):
        return _as_number(insulin.get("amount")) is None
    return True


def _flag(parsed: dict, recent: dict, parsed_key: str, recent_key: str) -> bool | None:
    if parsed_key in parsed and parsed.get(parsed_key) not in (None, "", UNAVAILABLE):
        coerced = _as_optional_bool(parsed.get(parsed_key))
        if coerced is not None:
            return coerced
    return _as_optional_bool(recent.get(recent_key))


def _as_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "on", "yes", "1"}:
            return True
        if lowered in {"false", "off", "no", "0"}:
            return False
    return None


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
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
    if number != number:
        return None
    return number


def _store_number(value: float) -> float | int:
    if abs(value - round(value)) < 1e-9:
        return int(round(value))
    return value
