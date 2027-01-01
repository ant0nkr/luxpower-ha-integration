"""Shared holding registers must preserve unrelated settings on every write."""

import pytest

from custom_components.lxp_modbus.entity_descriptions.number_types import NUMBER_TYPES
from custom_components.lxp_modbus.entity_descriptions.selectbox_types import SELECTBOX_TYPES


@pytest.mark.parametrize(
    "name,original,value,expected",
    [
        ("Fan 1 Max Speed", 0x8C8D, 99, 0x8CC7),
        ("Fan 2 Max Speed", 0x8D8C, 20, 0x298C),
        ("Fan 1 Speed Slope", 0x8C8C, 1, 0x8C8D),
        ("Fan 2 Speed Slope", 0x8C8C, 1, 0x8D8C),
    ],
)
def test_fan_write_preserves_other_fields(name, original, value, expected):
    controls = {
        d["name"]: d for d in [*NUMBER_TYPES, *SELECTBOX_TYPES]
        if d["register"] == 178
    }
    assert len(controls) == 4
    for key, desc in controls.items():
        assert desc["extract"](0x8C8C) == (70 if "Max Speed" in key else 0)
    updated = controls[name]["compose"](original, value)
    assert updated == expected
    for key, desc in controls.items():
        assert desc["extract"](updated) == (value if key == name else desc["extract"](original))
