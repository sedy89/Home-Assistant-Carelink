"""The options form schema must serialize for the Home Assistant frontend."""
from __future__ import annotations

import inspect
import sys
import types

import voluptuous as vol


def _module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        sys.modules[name] = module
    module.__path__ = []
    return module


def _install_import_stubs() -> None:
    """Allow importing the config flow without a Home Assistant install."""
    for name in ("httpx", "aiofiles"):
        _module(name)

    config_entries = _module("homeassistant.config_entries")
    core = _module("homeassistant.core")
    data_entry_flow = _module("homeassistant.data_entry_flow")
    exceptions = _module("homeassistant.exceptions")
    helpers = _module("homeassistant.helpers")
    selector = _module("homeassistant.helpers.selector")

    class EntitySelectorConfig(dict):
        def __init__(self, config=None, **kwargs):
            data = dict(config or {})
            data.update(kwargs)
            super().__init__(data)

    class EntitySelector:
        def __init__(self, config=None):
            self.config = config or {}

        def __call__(self, value):
            return value

    selector.EntitySelector = EntitySelector
    selector.EntitySelectorConfig = EntitySelectorConfig
    helpers.selector = selector

    class ConfigFlow:
        def __init_subclass__(cls, domain=None, **kwargs):
            super().__init_subclass__(**kwargs)

    class OptionsFlow:
        pass

    class ConfigEntry:
        pass

    class HomeAssistantError(Exception):
        pass

    config_entries.ConfigFlow = ConfigFlow
    config_entries.OptionsFlow = OptionsFlow
    config_entries.ConfigEntry = ConfigEntry
    core.HomeAssistant = object
    core.callback = lambda func: func
    data_entry_flow.FlowResult = dict
    exceptions.HomeAssistantError = HomeAssistantError


_install_import_stubs()

from custom_components.carelink.config_flow import (  # noqa: E402
    STEP_USER_DATA_SCHEMA,
    CarelinkOptionsFlow,
    ConfigFlow,
    build_fallback_schema,
)
from custom_components.carelink.phone_fallback import FallbackSettings  # noqa: E402


def _schema_nodes(node, seen: set[int]):
    marker = id(node)
    if marker in seen:
        return
    seen.add(marker)
    yield node
    if isinstance(node, vol.Schema):
        yield from _schema_nodes(node.schema, seen)
        return
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _schema_nodes(key, seen)
            yield from _schema_nodes(value, seen)
        return
    if isinstance(node, (list, tuple, set)):
        for item in node:
            yield from _schema_nodes(item, seen)
        return
    validators = getattr(node, "validators", None)
    if isinstance(validators, tuple):
        for item in validators:
            yield from _schema_nodes(item, seen)
    inner = getattr(node, "schema", None)
    if inner is not None:
        yield from _schema_nodes(inner, seen)
    coerced = getattr(node, "type", None)
    if inspect.isfunction(coerced) or inspect.ismethod(coerced):
        yield coerced


def assert_schema_has_no_custom_callables(schema: vol.Schema) -> None:
    """Fail when a form schema contains a function Home Assistant cannot serialize."""
    for node in _schema_nodes(schema, set()):
        if inspect.isfunction(node) or inspect.ismethod(node):
            raise AssertionError(f"unserializable callable in form schema: {node!r}")


def test_config_and_options_schemas_are_serializable():
    assert_schema_has_no_custom_callables(STEP_USER_DATA_SCHEMA)
    assert_schema_has_no_custom_callables(build_fallback_schema())
    assert_schema_has_no_custom_callables(
        build_fallback_schema(
            FallbackSettings(
                phone_notification_entity="sensor.phone_last_notification",
                phone_active_notifications_entity="sensor.phone_active_notification_count",
                stale_minutes=12,
                high_limit_entity="input_number.high_glucose_limit",
                low_limit_entity="input_number.low_glucose_limit",
                simulate_entity="input_boolean.simulate_carelink_outage",
                high_snooze_entity="input_number.high_alert_snooze",
                low_snooze_entity="sensor.low_alert_snooze",
                high_snooze_minutes=40,
                low_snooze_minutes=15,
                phone_hybrid_mode=False,
            )
        )
    )


def test_fallback_schema_includes_limit_and_snooze_selectors():
    schema = build_fallback_schema()
    domains = {}
    defaults = {}
    for marker in schema.schema:
        key = str(getattr(marker, "schema", marker))
        validator = schema.schema[marker]
        config = getattr(validator, "config", None)
        if isinstance(config, dict) and "domain" in config:
            domains[key] = list(config["domain"])
        if hasattr(marker, "default"):
            defaults[key] = marker.default()
    assert domains["fallback_high_limit_entity"] == ["sensor", "input_number", "number"]
    assert domains["fallback_low_limit_entity"] == ["sensor", "input_number", "number"]
    assert domains["fallback_high_snooze_entity"] == ["input_number", "number", "sensor"]
    assert domains["fallback_low_snooze_entity"] == ["input_number", "number", "sensor"]
    assert defaults["fallback_high_snooze_minutes"] == 40
    assert defaults["fallback_low_snooze_minutes"] == 15
    zero = build_fallback_schema(
        FallbackSettings(high_snooze_minutes=0, low_snooze_minutes=0)
    )
    for marker in zero.schema:
        key = str(getattr(marker, "schema", marker))
        if key == "fallback_high_snooze_minutes":
            assert marker.default() == 0
        if key == "fallback_low_snooze_minutes":
            assert marker.default() == 0


def test_fallback_schema_includes_hybrid_toggle_defaulting_off():
    schema = build_fallback_schema()
    keys = []
    for marker in schema.schema:
        key = getattr(marker, "schema", marker)
        keys.append(str(key))
        if str(key) == "phone_hybrid_mode":
            assert marker.default() is False
    assert "phone_hybrid_mode" in keys
    enabled = build_fallback_schema(
        FallbackSettings(
            phone_notification_entity="sensor.phone_last_notification",
            phone_hybrid_mode=True,
        )
    )
    for marker in enabled.schema:
        key = getattr(marker, "schema", marker)
        if str(key) == "phone_hybrid_mode":
            assert marker.default() is True


def test_options_flow_does_not_assign_config_entry():
    source = inspect.getsource(CarelinkOptionsFlow)
    factory = inspect.getsource(ConfigFlow.async_get_options_flow)
    assert "self.config_entry =" not in source
    assert "OptionsFlowWithConfigEntry" not in source
    assert "entry = self.config_entry" in source
    assert "CarelinkOptionsFlow()" in factory
    assert "CarelinkOptionsFlow(config_entry)" not in factory
