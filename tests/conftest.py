"""Load the fallback module without starting Home Assistant."""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _module(name: str) -> types.ModuleType:
    mod = sys.modules.get(name)
    if mod is None:
        mod = types.ModuleType(name)
        sys.modules[name] = mod
    mod.__path__ = []
    return mod


def _install_homeassistant_stub() -> None:
    if "homeassistant.components.sensor" in sys.modules:
        return

    _module("homeassistant")
    _module("homeassistant.components")
    sensor = _module("homeassistant.components.sensor")
    binary = _module("homeassistant.components.binary_sensor")
    _module("homeassistant.helpers")
    entity = _module("homeassistant.helpers.entity")

    class _Attrs:
        def __getattr__(self, name):
            return name

    class _Description:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    sensor.SensorDeviceClass = _Attrs()
    sensor.SensorStateClass = _Attrs()
    sensor.SensorEntityDescription = _Description
    binary.BinarySensorDeviceClass = _Attrs()
    entity.EntityCategory = _Attrs()


def _preload_package_without_init() -> None:
    """Register the package so tests do not execute integration setup."""
    package_name = "custom_components.carelink"
    if package_name in sys.modules:
        return
    parent = _module("custom_components")
    parent.__path__ = [str(ROOT / "custom_components")]
    package = types.ModuleType(package_name)
    package.__path__ = [str(ROOT / "custom_components" / "carelink")]
    package.__package__ = package_name
    sys.modules[package_name] = package


_install_homeassistant_stub()
_preload_package_without_init()
