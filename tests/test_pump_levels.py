"""Unit tests for disconnected pump battery and reservoir guarding."""
from __future__ import annotations

from custom_components.carelink.const import (
    BINARY_SENSOR_KEY_CONDUIT_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE,
    BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE,
    BINARY_SENSOR_KEY_PUMP_COMM_STATE,
    SENSOR_KEY_ACTIVE_INSULIN,
    SENSOR_KEY_PUMP_BATTERY_LEVEL,
    SENSOR_KEY_RESERVOIR_AMOUNT,
    SENSOR_KEY_RESERVOIR_LEVEL,
    SENSOR_KEY_RESERVOIR_REMAINING_UNITS,
)
from custom_components.carelink.pump_levels import (
    apply_disconnected_pump_level_guard,
    empty_pump_level_cache,
    pump_link_connected,
    pump_link_disconnected,
)


def _parsed(**overrides):
    data = {
        SENSOR_KEY_PUMP_BATTERY_LEVEL: 80,
        SENSOR_KEY_RESERVOIR_LEVEL: 40,
        SENSOR_KEY_RESERVOIR_AMOUNT: 40,
        SENSOR_KEY_RESERVOIR_REMAINING_UNITS: 80.0,
        SENSOR_KEY_ACTIVE_INSULIN: 1.25,
        BINARY_SENSOR_KEY_PUMP_COMM_STATE: True,
        BINARY_SENSOR_KEY_CONDUIT_IN_RANGE: True,
        BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE: True,
        BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE: True,
    }
    data.update(overrides)
    return data


def _recent(**overrides):
    payload = {
        "pumpBatteryLevelPercent": 80,
        "medicalDeviceBatteryLevelPercent": 80,
        "reservoirLevelPercent": 40,
        "reservoirRemainingUnits": 80.0,
        "reservoirAmount": 40,
        "pumpCommunicationState": True,
        "conduitInRange": True,
        "conduitMedicalDeviceInRange": True,
        "conduitSensorInRange": True,
        "activeInsulin": {"amount": 1.25},
    }
    payload.update(overrides)
    return payload


def test_connected_levels_are_remembered():
    data, cache = apply_disconnected_pump_level_guard(
        _parsed(), _recent(), empty_pump_level_cache()
    )

    assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert data[SENSOR_KEY_RESERVOIR_LEVEL] == 40
    assert cache[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert cache[SENSOR_KEY_RESERVOIR_LEVEL] == 40
    assert pump_link_connected(data, _recent()) is True
    assert pump_link_disconnected(data, _recent()) is False


def test_disconnected_zero_battery_and_reservoir_keep_last_valid_values():
    _, cache = apply_disconnected_pump_level_guard(
        _parsed(), _recent(), empty_pump_level_cache()
    )
    disconnected = _parsed(
        **{
            SENSOR_KEY_PUMP_BATTERY_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_AMOUNT: 0,
            SENSOR_KEY_RESERVOIR_REMAINING_UNITS: 0,
            SENSOR_KEY_ACTIVE_INSULIN: None,
            BINARY_SENSOR_KEY_PUMP_COMM_STATE: False,
            BINARY_SENSOR_KEY_CONDUIT_IN_RANGE: False,
            BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE: False,
        }
    )
    recent = _recent(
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

    data, held = apply_disconnected_pump_level_guard(disconnected, recent, cache)

    assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert data[SENSOR_KEY_RESERVOIR_LEVEL] == 40
    assert data[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] == 80
    assert held[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert held[SENSOR_KEY_RESERVOIR_LEVEL] == 40


def test_disconnected_zeros_without_history_become_unavailable():
    disconnected = _parsed(
        **{
            SENSOR_KEY_PUMP_BATTERY_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_REMAINING_UNITS: 0,
            SENSOR_KEY_ACTIVE_INSULIN: None,
            BINARY_SENSOR_KEY_PUMP_COMM_STATE: False,
            BINARY_SENSOR_KEY_CONDUIT_IN_RANGE: False,
        }
    )
    recent = _recent(
        pumpBatteryLevelPercent=0,
        medicalDeviceBatteryLevelPercent=0,
        reservoirLevelPercent=0,
        reservoirRemainingUnits=0,
        pumpCommunicationState=False,
        conduitInRange=False,
        activeInsulin={},
    )

    data, cache = apply_disconnected_pump_level_guard(
        disconnected, recent, empty_pump_level_cache()
    )

    assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] is None
    assert data[SENSOR_KEY_RESERVOIR_LEVEL] is None
    assert data[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] is None
    assert cache[SENSOR_KEY_PUMP_BATTERY_LEVEL] is None
    assert cache[SENSOR_KEY_RESERVOIR_LEVEL] is None


def test_simultaneous_zeros_are_held_when_telemetry_is_missing():
    _, cache = apply_disconnected_pump_level_guard(
        _parsed(), _recent(), empty_pump_level_cache()
    )
    missing = _parsed(
        **{
            SENSOR_KEY_PUMP_BATTERY_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_REMAINING_UNITS: 0,
            SENSOR_KEY_ACTIVE_INSULIN: None,
            BINARY_SENSOR_KEY_PUMP_COMM_STATE: None,
            BINARY_SENSOR_KEY_CONDUIT_IN_RANGE: None,
            BINARY_SENSOR_KEY_CONDUIT_PUMP_IN_RANGE: None,
            BINARY_SENSOR_KEY_CONDUIT_SENSOR_IN_RANGE: None,
        }
    )
    recent = _recent(
        pumpBatteryLevelPercent=0,
        medicalDeviceBatteryLevelPercent=0,
        reservoirLevelPercent=0,
        reservoirRemainingUnits=0,
        pumpCommunicationState=None,
        conduitInRange=None,
        conduitMedicalDeviceInRange=None,
        conduitSensorInRange=None,
        activeInsulin={},
    )

    data, _held = apply_disconnected_pump_level_guard(missing, recent, cache)

    assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 80
    assert data[SENSOR_KEY_RESERVOIR_LEVEL] == 40


def test_genuine_connected_zero_reservoir_is_kept():
    _, cache = apply_disconnected_pump_level_guard(
        _parsed(), _recent(), empty_pump_level_cache()
    )
    empty = _parsed(
        **{
            SENSOR_KEY_PUMP_BATTERY_LEVEL: 75,
            SENSOR_KEY_RESERVOIR_LEVEL: 0,
            SENSOR_KEY_RESERVOIR_AMOUNT: 0,
            SENSOR_KEY_RESERVOIR_REMAINING_UNITS: 0,
        }
    )
    recent = _recent(
        pumpBatteryLevelPercent=75,
        medicalDeviceBatteryLevelPercent=75,
        reservoirLevelPercent=0,
        reservoirRemainingUnits=0,
        reservoirAmount=0,
        pumpCommunicationState=True,
        conduitInRange=True,
    )

    data, updated = apply_disconnected_pump_level_guard(empty, recent, cache)

    assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 75
    assert data[SENSOR_KEY_RESERVOIR_LEVEL] == 0
    assert data[SENSOR_KEY_RESERVOIR_REMAINING_UNITS] == 0
    assert updated[SENSOR_KEY_RESERVOIR_LEVEL] == 0
    assert updated[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 75


def test_medical_device_battery_is_used_when_pump_percent_is_zero():
    parsed = _parsed(**{SENSOR_KEY_PUMP_BATTERY_LEVEL: 0})
    recent = _recent(
        pumpBatteryLevelPercent=0,
        medicalDeviceBatteryLevelPercent=64,
        pumpCommunicationState=True,
    )

    data, cache = apply_disconnected_pump_level_guard(
        parsed, recent, empty_pump_level_cache()
    )

    assert data[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 64
    assert cache[SENSOR_KEY_PUMP_BATTERY_LEVEL] == 64
    assert data[SENSOR_KEY_RESERVOIR_LEVEL] == 40
