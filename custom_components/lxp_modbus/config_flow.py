import logging
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    DOMAIN,
    CONF_HOST,
    CONF_PORT,
    CONF_DONGLE_SERIAL,
    CONF_INVERTER_SERIAL,
    CONF_POLL_INTERVAL,
    CONF_ENTITY_PREFIX,
    CONF_RATED_POWER,
    CONF_READ_ONLY,
    CONF_REGISTER_BLOCK_SIZE,
    CONF_CONNECTION_RETRIES,
    CONF_ENABLE_DEVICE_GROUPING,
    CONF_BATTERY_ENTITIES,
    CONF_BATTERY_VOLTAGE_CLASS,
    CONF_UNSUPPORTED_ENTITIES,
    BATTERY_VOLTAGE_CLASSES,
    DEFAULT_BATTERY_VOLTAGE_CLASS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_ENTITY_PREFIX,
    DEFAULT_RATED_POWER,
    DEFAULT_READ_ONLY,
    DEFAULT_REGISTER_BLOCK_SIZE,
    DEFAULT_CONNECTION_RETRIES,
    DEFAULT_ENABLE_DEVICE_GROUPING,
    DEFAULT_BATTERY_ENTITIES,
    DEFAULT_UNSUPPORTED_ENTITIES,
    LEGACY_REGISTER_BLOCK_SIZE,
    SERIAL_LENGTH,
)
from .profiles import UNSUPPORTED_MODES
from .classes.inverter_discovery import (
    CannotConnect,
    InvalidResponse,
    get_inverter_model_from_device,
)

_LOGGER = logging.getLogger(__name__)

REGISTER_BLOCK_SIZES = [DEFAULT_REGISTER_BLOCK_SIZE, LEGACY_REGISTER_BLOCK_SIZE]

INT_CHOICE_FIELDS = (CONF_REGISTER_BLOCK_SIZE, CONF_BATTERY_VOLTAGE_CLASS)


def int_choice_selector(choices) -> SelectSelector:
    """Radio-button selector for a fixed set of integer choices."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[str(choice) for choice in choices],
            mode=SelectSelectorMode.LIST,
        )
    )


def coerce_int_choices(user_input: dict) -> dict:
    """Convert the integer choice fields submitted by the form back to int."""
    for key in INT_CHOICE_FIELDS:
        if user_input.get(key) is not None:
            user_input[key] = int(user_input[key])
    return user_input


def form_values(values: dict | None) -> dict | None:
    """Copy of stored values with the integer choice fields as strings."""
    if values is None:
        return None
    values = dict(values)
    for key in INT_CHOICE_FIELDS:
        if values.get(key) is not None:
            values[key] = str(values[key])
    return values


async def async_fetch_model(user_input, errors) -> str | None:
    """Read the inverter model, recording a specific error when it fails."""
    try:
        return await get_inverter_model_from_device(
            user_input[CONF_HOST],
            user_input[CONF_PORT],
            user_input[CONF_DONGLE_SERIAL],
            user_input[CONF_INVERTER_SERIAL],
        )
    except CannotConnect as err:
        _LOGGER.debug("Inverter discovery could not connect: %s", err)
        errors["base"] = "cannot_connect"
    except InvalidResponse as err:
        _LOGGER.debug("Inverter discovery got an unusable response: %s", err)
        errors["base"] = "invalid_response"
    except Exception:  # noqa: BLE001 - surfaced to the user as a generic failure
        _LOGGER.exception("Unexpected error reading the inverter model")
        errors["base"] = "model_fetch_failed"
    return None


def validate_serial(value):
    """Validate that the serial number is exactly SERIAL_LENGTH characters."""
    value = str(value).strip().upper()
    if len(value) != SERIAL_LENGTH:
        raise vol.Invalid(f"Serial number must be exactly {SERIAL_LENGTH} characters.")
    return value

def validate_connection_retries(value):
    """Validate that the connection retries value is between 1 and 10."""
    value = int(value)
    if value < 1 or value > 10:
        raise vol.Invalid("Connection retry attempts must be between 1 and 10.")
    return value

class LxpModbusConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the initial setup flow for the component."""
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        """Get the options flow for this handler."""
        return LxpModbusOptionsFlow()

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            coerce_int_choices(user_input)
            try:
                user_input[CONF_DONGLE_SERIAL] = validate_serial(user_input[CONF_DONGLE_SERIAL])
                user_input[CONF_INVERTER_SERIAL] = validate_serial(user_input[CONF_INVERTER_SERIAL])
                
                # Validate connection retries
                try:
                    validate_connection_retries(user_input.get(CONF_CONNECTION_RETRIES, DEFAULT_CONNECTION_RETRIES))
                except vol.Invalid:
                    errors[CONF_CONNECTION_RETRIES] = "invalid_connection_retries"
                
                if not errors:
                    model = await async_fetch_model(user_input, errors)
                    if model:
                        user_input["model"] = model
                        title = user_input.get(CONF_ENTITY_PREFIX) or "Luxpower Inverter"
                        return self.async_create_entry(title=title, data=user_input)
            except vol.Invalid:
                errors["base"] = "invalid_serial"
        data_schema = vol.Schema({
            vol.Required(CONF_HOST): str,
            vol.Required(CONF_PORT, default=8000): int,
            vol.Required(CONF_DONGLE_SERIAL): str,
            vol.Required(CONF_INVERTER_SERIAL): str,
            vol.Required(CONF_POLL_INTERVAL, default=DEFAULT_POLL_INTERVAL): vol.All(int, vol.Range(min=2, max=600)),
            vol.Optional(CONF_ENTITY_PREFIX, default=DEFAULT_ENTITY_PREFIX): str,
            vol.Required(CONF_RATED_POWER, default=DEFAULT_RATED_POWER): vol.All(int, vol.Range(min=1000, max=100000)),
            vol.Optional(CONF_READ_ONLY, default=DEFAULT_READ_ONLY): bool,
            vol.Optional(CONF_REGISTER_BLOCK_SIZE, default=str(DEFAULT_REGISTER_BLOCK_SIZE)): int_choice_selector(REGISTER_BLOCK_SIZES),
            vol.Required(CONF_CONNECTION_RETRIES, default=DEFAULT_CONNECTION_RETRIES): vol.All(int, vol.Range(min=1, max=10)),
            vol.Optional(CONF_ENABLE_DEVICE_GROUPING, default=DEFAULT_ENABLE_DEVICE_GROUPING): bool,
            vol.Optional(CONF_BATTERY_ENTITIES, default=DEFAULT_BATTERY_ENTITIES): str,
            vol.Required(CONF_BATTERY_VOLTAGE_CLASS, default=str(DEFAULT_BATTERY_VOLTAGE_CLASS)): int_choice_selector(BATTERY_VOLTAGE_CLASSES),
            vol.Required(CONF_UNSUPPORTED_ENTITIES, default=DEFAULT_UNSUPPORTED_ENTITIES): vol.In(UNSUPPORTED_MODES),
        })
        return self.async_show_form(step_id="user", data_schema=self.add_suggested_values_to_schema(data_schema, form_values(user_input)), errors=errors)

class LxpModbusOptionsFlow(config_entries.OptionsFlow):
    """Handle an options flow (reconfiguration) for the component."""

    async def async_step_init(self, user_input=None):
        """Manage the options."""
        errors = {}
        # self.config_entry is automatically available here
        current_config = {**self.config_entry.data, **self.config_entry.options}

        if user_input is not None:
            coerce_int_choices(user_input)
            try:
                user_input[CONF_DONGLE_SERIAL] = validate_serial(user_input[CONF_DONGLE_SERIAL])
                user_input[CONF_INVERTER_SERIAL] = validate_serial(user_input[CONF_INVERTER_SERIAL])
                
                # Validate connection retries
                try:
                    validate_connection_retries(user_input.get(CONF_CONNECTION_RETRIES, DEFAULT_CONNECTION_RETRIES))
                except vol.Invalid:
                    errors[CONF_CONNECTION_RETRIES] = "invalid_connection_retries"
                
                if not errors:
                    model = await async_fetch_model(user_input, errors)
                    if model:
                        new_data = {**current_config, **user_input}
                        new_data["model"] = model
                        
                        self.hass.config_entries.async_update_entry(
                            self.config_entry, data=new_data, options={}
                        )
                        await self.hass.config_entries.async_reload(self.config_entry.entry_id)
                        return self.async_create_entry(title="", data={})

            except vol.Invalid:
                errors["base"] = "invalid_serial"
        
        options_schema = vol.Schema({
            vol.Required(CONF_HOST, default=current_config.get(CONF_HOST)): str,
            vol.Required(CONF_PORT, default=current_config.get(CONF_PORT)): int,
            vol.Required(CONF_DONGLE_SERIAL, default=current_config.get(CONF_DONGLE_SERIAL)): str,
            vol.Required(CONF_INVERTER_SERIAL, default=current_config.get(CONF_INVERTER_SERIAL)): str,
            vol.Required(CONF_POLL_INTERVAL, default=current_config.get(CONF_POLL_INTERVAL)): vol.All(int, vol.Range(min=2, max=600)),
            vol.Optional(CONF_ENTITY_PREFIX, default=current_config.get(CONF_ENTITY_PREFIX, '')): vol.All(str),
            vol.Required(CONF_RATED_POWER, default=current_config.get(CONF_RATED_POWER)): vol.All(int, vol.Range(min=1000, max=100000)),
            vol.Optional(CONF_READ_ONLY, default=DEFAULT_READ_ONLY): bool,
            vol.Optional(CONF_REGISTER_BLOCK_SIZE, default=str(current_config.get(CONF_REGISTER_BLOCK_SIZE, DEFAULT_REGISTER_BLOCK_SIZE))): int_choice_selector(REGISTER_BLOCK_SIZES),
            vol.Required(CONF_CONNECTION_RETRIES, default=current_config.get(CONF_CONNECTION_RETRIES, DEFAULT_CONNECTION_RETRIES)): vol.All(int, vol.Range(min=1, max=10)),
            vol.Optional(CONF_ENABLE_DEVICE_GROUPING, default=current_config.get(CONF_ENABLE_DEVICE_GROUPING, DEFAULT_ENABLE_DEVICE_GROUPING)): bool,
            vol.Optional(CONF_BATTERY_ENTITIES, default=current_config.get(CONF_BATTERY_ENTITIES, DEFAULT_BATTERY_ENTITIES)): str,
            vol.Required(CONF_BATTERY_VOLTAGE_CLASS, default=str(current_config.get(CONF_BATTERY_VOLTAGE_CLASS, DEFAULT_BATTERY_VOLTAGE_CLASS))): int_choice_selector(BATTERY_VOLTAGE_CLASSES),
            vol.Required(CONF_UNSUPPORTED_ENTITIES, default=current_config.get(CONF_UNSUPPORTED_ENTITIES, DEFAULT_UNSUPPORTED_ENTITIES)): vol.In(UNSUPPORTED_MODES),
        })

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(options_schema, form_values(current_config)),
            errors=errors,
        )