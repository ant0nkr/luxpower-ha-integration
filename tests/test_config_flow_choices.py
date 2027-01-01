"""Tests for the integer radio-button fields in the config and options flows.

The HA frontend radio group turns a numeric value into a string and then
compares it with ``===`` against each option's value. With ``vol.In([125, 40])``
the options stay numbers, so the saved choice was never shown as selected when
the dialog was reopened. The fields now go through the form as strings and are
stored as ints.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous_serialize
from homeassistant.helpers import config_validation as cv

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from custom_components.lxp_modbus import config_flow
from custom_components.lxp_modbus.config_flow import (
    LxpModbusConfigFlow,
    LxpModbusOptionsFlow,
)
from custom_components.lxp_modbus.const import (
    CONF_BATTERY_VOLTAGE_CLASS,
    CONF_DONGLE_SERIAL,
    CONF_HOST,
    CONF_INVERTER_SERIAL,
    CONF_PORT,
    CONF_POLL_INTERVAL,
    CONF_RATED_POWER,
    CONF_REGISTER_BLOCK_SIZE,
    CONF_UNSUPPORTED_ENTITIES,
    LEGACY_REGISTER_BLOCK_SIZE,
)

STORED = {
    CONF_HOST: "192.168.1.50",
    CONF_PORT: 8000,
    CONF_DONGLE_SERIAL: "BA12345678",
    CONF_INVERTER_SERIAL: "1234567890",
    CONF_POLL_INTERVAL: 60,
    CONF_RATED_POWER: 5000,
    CONF_REGISTER_BLOCK_SIZE: LEGACY_REGISTER_BLOCK_SIZE,  # 40
    CONF_BATTERY_VOLTAGE_CLASS: 24,
}


def _serialize(schema) -> dict:
    """Serialize a schema the way HA sends it to the frontend, keyed by name."""
    fields = voluptuous_serialize.convert(schema, custom_serializer=cv.custom_serializer)
    return {field["name"]: field for field in fields}


def _field_value(field):
    """The value the frontend shows: suggested value first, then the default."""
    suggested = (field.get("description") or {}).get("suggested_value")
    return suggested if suggested is not None else field.get("default")


def _options_flow(entry_data):
    flow = LxpModbusOptionsFlow()
    flow.hass = MagicMock()
    flow.hass.config_entries.async_reload = AsyncMock()
    entry = MagicMock()
    entry.data = dict(entry_data)
    entry.options = {}
    flow.handler = "test_entry_id"
    return flow, entry


@pytest.mark.asyncio
async def test_options_form_preselects_saved_choices():
    """Reopening the dialog shows the saved values as one of the option values."""
    flow, entry = _options_flow(STORED)
    with patch.object(LxpModbusOptionsFlow, "config_entry", entry):
        result = await flow.async_step_init()

    fields = _serialize(result["data_schema"])
    for key, expected in (
        (CONF_REGISTER_BLOCK_SIZE, "40"),
        (CONF_BATTERY_VOLTAGE_CLASS, "24"),
    ):
        selector = fields[key]["selector"]["select"]
        option_values = [
            opt["value"] if isinstance(opt, dict) else opt for opt in selector["options"]
        ]
        assert all(isinstance(value, str) for value in option_values)
        # Strict equality, as in the frontend radio group
        assert _field_value(fields[key]) == expected
        assert expected in option_values


@pytest.mark.asyncio
async def test_user_form_defaults_are_option_values():
    """The first setup form selects the default choices."""
    result = await LxpModbusConfigFlow().async_step_user()

    fields = _serialize(result["data_schema"])
    assert _field_value(fields[CONF_REGISTER_BLOCK_SIZE]) == "125"
    assert _field_value(fields[CONF_BATTERY_VOLTAGE_CLASS]) == "48"
    assert _field_value(fields[CONF_UNSUPPORTED_ENTITIES]) == "keep"


@pytest.mark.asyncio
async def test_options_submit_stores_ints():
    """A submitted string choice is validated by the schema and stored as int."""
    flow, entry = _options_flow({**STORED, CONF_REGISTER_BLOCK_SIZE: 125})
    with patch.object(LxpModbusOptionsFlow, "config_entry", entry):
        form = await flow.async_step_init()
        submitted = {
            **{k: v for k, v in STORED.items()},
            CONF_DONGLE_SERIAL: " ba12345678 ",
            CONF_INVERTER_SERIAL: "inv1234567 ",
            CONF_REGISTER_BLOCK_SIZE: "40",
            CONF_BATTERY_VOLTAGE_CLASS: "12",
            CONF_UNSUPPORTED_ENTITIES: "hide",
        }
        # HA validates the submitted data against the form schema first
        user_input = form["data_schema"](submitted)
        with patch.object(config_flow, "async_fetch_model", AsyncMock(return_value="LXP")):
            result = await flow.async_step_init(user_input)

    assert result["type"] == "create_entry"
    saved = flow.hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert saved[CONF_DONGLE_SERIAL] == "BA12345678"
    assert saved[CONF_INVERTER_SERIAL] == "INV1234567"
    assert saved[CONF_REGISTER_BLOCK_SIZE] == 40
    assert saved[CONF_BATTERY_VOLTAGE_CLASS] == 12
    assert saved[CONF_UNSUPPORTED_ENTITIES] == "hide"


@pytest.mark.asyncio
async def test_user_submit_stores_ints():
    """The first setup saves the choices as ints."""
    flow = LxpModbusConfigFlow()
    flow.hass = MagicMock()
    form = await flow.async_step_user()
    user_input = form["data_schema"]({
        **STORED,
        CONF_DONGLE_SERIAL: " ba12345678 ",
        CONF_INVERTER_SERIAL: "inv1234567 ",
        CONF_REGISTER_BLOCK_SIZE: "40",
        CONF_BATTERY_VOLTAGE_CLASS: "24",
    })
    with patch.object(config_flow, "async_fetch_model", AsyncMock(return_value="LXP")), \
            patch.object(flow, "async_create_entry", side_effect=lambda **kw: kw) as create:
        await flow.async_step_user(user_input)

    data = create.call_args.kwargs["data"]
    assert data[CONF_DONGLE_SERIAL] == "BA12345678"
    assert data[CONF_INVERTER_SERIAL] == "INV1234567"
    assert data[CONF_REGISTER_BLOCK_SIZE] == 40
    assert data[CONF_BATTERY_VOLTAGE_CLASS] == 24


@pytest.mark.parametrize("value", ["100", "36"])
def test_submit_rejects_unknown_choice(value):
    """A value that is not one of the options is still rejected."""
    import voluptuous as vol

    with pytest.raises(vol.Invalid):
        config_flow.int_choice_selector([125, 40])(value)
