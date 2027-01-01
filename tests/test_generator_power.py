"""Generator power on Bcaa and inverters with a dedicated GEN register."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.lxp_modbus.entity_descriptions.sensor_types import SENSOR_TYPES
from custom_components.lxp_modbus.profiles import entry_descriptions, select_profile
from custom_components.lxp_modbus.sensor import ModbusBridgeSensor


def generator_sensor(model, registers, hold=None):
    coordinator = MagicMock()
    coordinator.data = {"input": registers, "hold": hold or {}}
    entry = SimpleNamespace(data={"model": model} if model else {})
    data = {"settings": entry.data, "profile": select_profile(coordinator.data)}
    desc = next(d for d in entry_descriptions(data, SENSOR_TYPES) if d["name"] == "Generator Power")
    return ModbusBridgeSensor(coordinator, entry, desc, "lxp", None)


def test_bcaa_generator_power_tracks_the_selected_input():
    # Live Bcaa snapshot: input 123 was counting seconds, not watts.
    registers = {27: 2914, 69: 40736, 77: 1, 122: 5066, 123: 22446}
    sensor = generator_sensor(None, registers, {7: 0x4263, 8: 0x6161, 19: 6})
    assert sensor.unique_id == "lxp_123_generator_power"
    assert sensor.native_unit_of_measurement == "W"
    assert sensor.native_value == 2914
    first = sensor._source_fingerprint()

    registers[123] += 35
    assert sensor._source_fingerprint() == first
    registers[27] = 3021
    assert sensor.native_value == 3021
    second = sensor._source_fingerprint()
    assert second != first

    # Mains returned but the generator is still spinning. Only bit 0 selects GEN.
    registers[77] = 2
    assert sensor.native_value == 0
    assert sensor._source_fingerprint() != second
    registers[77] = 3
    assert sensor.native_value == 3021


@pytest.mark.parametrize("registers, expected", [
    ({77: 0}, 0),
    ({77: 1, 27: 0}, 0),
    ({77: 1, 27: 2914}, 2914),
    ({27: 2914, 123: 22446}, None),
    ({77: 1, 123: 22446}, None),
    ({77: 0xFFFF, 27: 2914}, None),
    ({77: 1, 27: 0xFFFF}, None),
])
def test_bcaa_missing_or_unimplemented_inputs(registers, expected):
    assert generator_sensor("Bcaa", registers).native_value == expected


@pytest.mark.parametrize("model", [None, "Bcaa2", "Other"])
def test_other_models_keep_register_123(model):
    registers = {27: 2914, 77: 0, 123: 1250}
    sensor = generator_sensor(model, registers)
    assert sensor.unique_id == "lxp_123_generator_power"
    assert sensor.native_value == 1250
    registers.pop(123)
    assert sensor.native_value is None


@pytest.mark.parametrize("hold", [
    {19: 99},
    {7: 0x6663, 8: 0x6161},
    {7: 0x4263, 8: 0x6161, 19: 99},
    {7: 0x6663, 8: 0x6161, 19: 6},
    {7: 0x6663, 8: 0x6161, 19: 22},
])
def test_live_identity_overrides_saved_bcaa(hold):
    sensor = generator_sensor("Bcaa", {77: 0, 123: 1250}, hold)
    assert sensor.native_value == 1250
