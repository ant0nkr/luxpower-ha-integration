"""Serial numbers typed in the config flow are normalized before use."""
import pytest
import voluptuous as vol

from custom_components.lxp_modbus.config_flow import validate_serial


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("ba12345678", "BA12345678"),
        ("  Ba12345678 ", "BA12345678"),
        ("3352670123", "3352670123"),
    ],
)
def test_validate_serial_normalizes(raw, expected):
    assert validate_serial(raw) == expected


@pytest.mark.parametrize("raw", ["ba1234567", "ba123456789", ""])
def test_validate_serial_rejects_wrong_length(raw):
    with pytest.raises(vol.Invalid):
        validate_serial(raw)
