"""EPS and grid loads are independent readings, including during bypass."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.lxp_modbus.entity_descriptions.sensor_types import SENSOR_TYPES
from custom_components.lxp_modbus.sensor import ModbusBridgeSensor


@pytest.mark.parametrize(
    "name,register,group,watts",
    [
        ("EPS Load Power", 211, "EPS", 1660),
        ("Grid Load Power", 212, "Grid", 1594),
    ],
)
def test_load_power_sources(name, register, group, watts):
    desc, = (d for d in SENSOR_TYPES if d["name"] == name)
    assert desc["device_group"] == group
    assert desc["enabled"] and not desc["master_only"]
    # Issue #201. Both older output sensors read zero during bypass.
    readings = {24: 0, 114: 0, 170: 3254, 211: 1660, 212: 1594}
    coordinator = MagicMock()
    coordinator.data = {"input": readings}
    sensor = ModbusBridgeSensor(coordinator, SimpleNamespace(data={}), desc, "lxp", None)
    assert sensor.device_class == "power"
    assert sensor.state_class == "measurement"
    assert sensor.native_unit_of_measurement == "W"
    assert sensor.native_value == watts
    readings[register] = 0
    assert sensor.native_value == 0
    readings[register] = 0xFFFF
    assert sensor.native_value is None
    del readings[register]
    assert sensor.native_value is None
