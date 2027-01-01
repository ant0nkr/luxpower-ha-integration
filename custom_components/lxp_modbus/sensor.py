import logging
import re
from datetime import time as dt_time, timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from homeassistant.const import Platform
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    CONF_READ_ONLY,
    CONF_ENTITY_PREFIX,
    CONF_BATTERY_ENTITIES,
    CONF_POLL_INTERVAL,
    DEFAULT_READ_ONLY,
    DEFAULT_ENTITY_PREFIX,
    DEFAULT_BATTERY_ENTITIES,
    DEFAULT_POLL_INTERVAL,
    HELD_POLL_ALLOWANCE_SECONDS,
    HELD_SOURCE_STALE_CYCLES,
    HOLD_REGISTER_POLL_EVERY,
    UNIMPLEMENTED_REGISTER_VALUE,
)
from .constants.hold_registers import H_PV_INPUT_MODEL
from .constants.input_registers import I_AC_INPUT_TYPE_FLAGS, I_GEN_POWER, I_PTOUSER
from .entity import ModbusBridgeEntity
from .profiles import entry_descriptions
from .utils import ALL_PV_STRINGS, active_pv_strings
from .entity_descriptions.sensor_types import SENSOR_TYPES, BATTERY_SENSOR_TYPES
from .entity_descriptions.number_types import NUMBER_TYPES
from .entity_descriptions.selectbox_types import SELECTBOX_TYPES
from .entity_descriptions.switch_types import SWITCH_TYPES
from .entity_descriptions.time_types import TIME_TYPES

_LOGGER = logging.getLogger(__name__)

_PV_STRING_NAME = re.compile(r"^PV(\d)\b")


def _bcaa_generator_power(registers: dict) -> int | None:
    """On Bcaa, input 123 counts seconds; input 27 meters the selected AC source."""
    flags = registers.get(I_AC_INPUT_TYPE_FLAGS)
    if flags is None or flags == UNIMPLEMENTED_REGISTER_VALUE:
        return None
    if not (flags & 1):
        return 0
    power = registers.get(I_PTOUSER)
    return None if power == UNIMPLEMENTED_REGISTER_VALUE else power


def _apply_pv_availability(desc: dict, pv_strings) -> dict:
    """Disable per-string PV sensors for strings the inverter does not have.

    Returns the description unchanged when the string set is unknown, so a mapping
    we cannot interpret never hides a working sensor.
    """
    if pv_strings is None:
        return desc

    match = _PV_STRING_NAME.match(desc.get("name", ""))
    if not match or int(match.group(1)) in pv_strings:
        return desc

    return {**desc, "enabled": False}


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up sensor entities from a config entry."""
    is_read_only = entry.data.get(CONF_READ_ONLY, DEFAULT_READ_ONLY)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    entity_prefix = hass.data[DOMAIN][entry.entry_id]['settings'].get(CONF_ENTITY_PREFIX, DEFAULT_ENTITY_PREFIX)
    api_client = hass.data[DOMAIN][entry.entry_id].get("api_client")
    battery_entities_cfg = set(
        hass.data[DOMAIN][entry.entry_id]["settings"]
        .get(CONF_BATTERY_ENTITIES, DEFAULT_BATTERY_ENTITIES)
        .replace(" ", "").split(",")
    )

    # The inverter reports which PV inputs are in use. Entities for inputs it does
    # not have are created disabled rather than omitted, so an existing install keeps
    # whatever the user already had enabled.
    pv_strings = active_pv_strings((coordinator.data or {}).get("hold", {}).get(H_PV_INPUT_MODEL))
    if pv_strings is not None:
        _LOGGER.debug("Inverter reports PV strings %s in use", sorted(pv_strings) or "none")

    # Entities the inverter model does not implement are dropped or disabled here
    # (see profiles.py); unknown models get every entity.
    entry_data = hass.data[DOMAIN][entry.entry_id]

    # Create a list to hold all the entities we're about to create
    entities = [
        ModbusBridgeSensor(coordinator, entry, _apply_pv_availability(desc, pv_strings),
                           entity_prefix, api_client)
        for desc in entry_descriptions(entry_data, SENSOR_TYPES, "sensor")
    ]

    # If in read-only mode, create read-only sensors for all the control types
    if is_read_only:
        _LOGGER.info("Read-only mode: creating sensors for numbers, switches, selects, and times.")

        # Combine all control type descriptions into one list to iterate through
        readonly_types = (
            (NUMBER_TYPES, Platform.NUMBER),
            (SWITCH_TYPES, Platform.SWITCH),
            (SELECTBOX_TYPES, Platform.SELECT),
            (TIME_TYPES, Platform.TIME),
        )

        for descriptions, platform in readonly_types:
            for desc in entry_descriptions(entry_data, descriptions, f"read-only {platform}"):
                # These duplicate a percentage entity on the same register and need
                # the rated power to render, which the read-only renderer has no
                # access to. The percentage entity already covers the register.
                if desc.get("percent_of_rated_power"):
                    continue
                entities.append(ModbusBridgeReadOnlySensor(coordinator, entry, desc, entity_prefix, platform))

    # --- Battery entity setup ---
    known_batteries = set()

    def _create_battery_sensors(serial):
        """Create battery sensor entities for a given battery serial."""
        known_batteries.add(serial)
        bat_entities = []
        for generic_desc in BATTERY_SENSOR_TYPES:
            desc = dict(generic_desc)
            desc["device_group"] = f"Battery {serial}"
            bat_entities.append(
                ModbusBridgeBatterySensor(coordinator, entry, desc, entity_prefix, api_client, serial)
            )
        _LOGGER.info("Creating %d battery entities for %s", len(bat_entities), serial)
        return bat_entities

    def _check_for_new_batteries():
        """Coordinator listener: auto-discover new batteries."""
        battery = coordinator.data.get("battery", {})
        for serial in battery:
            if serial not in known_batteries:
                async_add_entities(_create_battery_sensors(serial))
            _LOGGER.debug("Battery info: %s %s", serial, battery[serial])

    # Create entities for explicitly configured battery serials
    for serial in battery_entities_cfg:
        if serial not in ('auto', 'none'):
            entities.extend(_create_battery_sensors(serial))

    async_add_entities(entities)

    # If auto-discovery is enabled, register a coordinator listener
    if 'auto' in battery_entities_cfg:
        _LOGGER.info("Battery auto-discovery enabled")
        entry.async_on_unload(
            coordinator.async_add_listener(_check_for_new_batteries)
        )

class ModbusBridgeSensor(ModbusBridgeEntity, SensorEntity):
    """Represents a standard sensor entity that gets its data from the coordinator."""

    def __init__(self, coordinator: DataUpdateCoordinator, entry, desc: dict, entity_prefix: str, api_client):
        """Initialize the sensor."""
        # Call the parent __init__ to handle all the common setup
        super().__init__(coordinator, entry, desc, entity_prefix, api_client)

        # Keep the original register-based unique ID, including on Bcaa.
        self._use_bcaa_generator_power = (
            self._register_type == "input"
            and self._register == I_GEN_POWER
            and entry.data.get("model") == "Bcaa"
        )

        # Set sensor-specific attributes from the description dictionary
        self._attr_state_class = self._desc.get("state_class")
        self._attr_suggested_display_precision = self._desc.get("suggested_display_precision")
        self._attr_entity_category = self._desc.get("entity_category")

        if "options" in self._desc:
            # This is a text sensor (like Inverter State), so it doesn't have a unit
            self._attr_device_class = None
            self._attr_native_unit_of_measurement = None
        else:
            # This is a numerical sensor.
            # An empty unit string is not the same as "no unit" to Home Assistant, so
            # normalise it: a number of descriptions carry "unit": "".
            self._attr_device_class = self._desc.get("device_class")
            self._attr_native_unit_of_measurement = self._desc.get("unit") or None

    @property
    def native_value(self):
        """Return the state of the sensor."""
        # Don't return a value until the coordinator has fetched data for the first time
        if not self.coordinator.data:
            return None

        if self._use_bcaa_generator_power:
            return _bcaa_generator_power(self.coordinator.data.get("input", {}))

        raw_val = None

        # Combined PV sensors take the set of strings the inverter reports, so unused
        # inputs (which can hold stale non-zero values) do not inflate the total.
        if "extract_pv" in self._desc:
            input_data = self.coordinator.data.get("input", {})
            hold_data = self.coordinator.data.get("hold", {})
            strings = active_pv_strings(hold_data.get(H_PV_INPUT_MODEL))
            if strings is None:
                strings = ALL_PV_STRINGS
            raw_val = self._desc["extract_pv"](input_data, strings)

        # Determine the raw (unscaled) value based on the sensor type
        elif self._register_type == "calculated":
            # For calculated sensors, call the special 'extract' lambda. A sensor that
            # declares "source": "hold" derives from the settings registers instead.
            held = self._is_held()
            source_data = self.coordinator.data.get("hold" if held else "input", {})
            calculation_func = self._desc["extract"]
            raw_val = calculation_func(source_data, self._entry)
            if held and raw_val is not None:
                raw_val = self._held_value(raw_val)
        elif self._register_type == "battery":
            battery_data = self.coordinator.data.get("battery", {}).get(self._battery_serial, {})
            value = battery_data.get(self._register)
            if value is not None:
                raw_val = self._desc["extract"](value)
        elif self._register_type == "battery_calculated":
            battery_data = self.coordinator.data.get("battery", {}).get(self._battery_serial, {})
            calculation_func = self._desc["extract"]
            raw_val = calculation_func(battery_data, self._entry)
        else:
            # For standard register-based sensors, get the value from the coordinator's data
            registers = self.coordinator.data.get(self._register_type, {})
            value = registers.get(self._register)
            if value is not None:
                # Use the 'extract' lambda to parse the value (e.g., for packed bits)
                raw_val = self._desc["extract"](value)

        # If we still couldn't determine a raw value, return an unknown state
        if raw_val is None:
            return None

        # If the sensor has an 'options' map, use it to return a text state
        if "options" in self._desc:
            return self._desc["options"].get(raw_val, self._desc.get("default", "Unknown"))

        # If the sensor has a 'scale' factor, apply it
        if "scale" in self._desc:
            scale = self._desc["scale"]
            scaled_value = raw_val * scale
            # Return a clean integer if it's a whole number, otherwise return the float
            return int(scaled_value) if scaled_value == int(scaled_value) else scaled_value

        # For any other sensor (like a code), return the raw value directly
        return raw_val

    # --- Held sensors: derived from the settings (hold) registers ---------------------
    #
    # Those registers are only re-read every HOLD_REGISTER_POLL_EVERY polls, so a value
    # derived from them is carried between reads, and expires if they stop being read.
    # A description opts in with "source": "hold", and may add "advance", a function of
    # (value, age, now) that moves the value on by the time since it was read; without
    # it the value is simply held.

    def _is_held(self) -> bool:
        return self._desc.get("register_type") == "calculated" and self._desc.get("source") == "hold"

    @property
    def available(self) -> bool:
        """A held sensor is unavailable once its source registers are stale."""
        if self._is_held() and self._held_source_age() is None:
            return False
        return super().available

    def _source_fingerprint(self):
        """A held sensor has no cheap fingerprint, so its state is written on every poll.

        Its value moves between reads, and it must be written when its source goes
        stale, neither of which a change in the source registers would show.
        """
        if self._is_held():
            return None
        if self._use_bcaa_generator_power:
            # Changes to the AC source or import matter, not ticks of register 123.
            return self.native_value
        return super()._source_fingerprint()

    def _held_value(self, value):
        """Carry a value derived from hold registers to now, or None if its source is stale."""
        age = self._held_source_age()
        if age is None:
            return None
        advance = self._desc.get("advance")
        return advance(value, age, dt_util.utcnow()) if advance else value

    def _held_source_age(self):
        """How long ago the registers this sensor derives from were read from the inverter.

        None when any of them has never been read, or when the oldest has gone more than
        HELD_SOURCE_STALE_CYCLES settings passes without a read.
        """
        read_at = (self.coordinator.data or {}).get("hold_read_at", {})
        stamps = [read_at.get(register) for register in self._desc["depends_on"]]
        if not stamps or None in stamps:
            return None

        age = dt_util.utcnow().timestamp() - min(stamps)
        poll_interval = self._entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        limit = (HELD_SOURCE_STALE_CYCLES * HOLD_REGISTER_POLL_EVERY
                 * (poll_interval + HELD_POLL_ALLOWANCE_SECONDS))
        if age > limit:
            return None
        return timedelta(seconds=max(age, 0))


class ModbusBridgeBatterySensor(ModbusBridgeSensor):
    """Represents a battery sensor entity that gets its data from the coordinator."""

    def __init__(self, coordinator: DataUpdateCoordinator, entry, desc: dict,
                 entity_prefix: str, api_client, battery_serial: str):
        """Initialize the battery sensor."""
        # Set battery serial BEFORE calling super().__init__() so entity.py can use it
        self._battery_serial = battery_serial
        super().__init__(coordinator, entry, desc, entity_prefix, api_client)


def _render_number_value(register_value, desc):
    """Render a number entity value for read-only display."""
    multiplier = desc.get("multiplier", 1)
    scaled_value = register_value / multiplier
    return int(scaled_value) if scaled_value == int(scaled_value) else scaled_value

def _render_switch_value(register_value, desc):
    """Render a switch entity value for read-only display."""
    is_on = bool(desc["extract"](register_value))
    return "On" if is_on else "Off"

def _render_select_value(register_value, desc):
    """Render a select entity value for read-only display."""
    index = desc["extract"](register_value)
    return desc["options"].get(index)

def _render_time_value(register_value, desc):
    """Render a time entity value for read-only display."""
    hour, minute = desc["extract"](register_value)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return dt_time(hour=hour, minute=minute).strftime("%H:%M:%S")

# Strategy map: platform type -> renderer function (Open/Closed Principle)
_READONLY_RENDERERS = {
    Platform.NUMBER: _render_number_value,
    Platform.SWITCH: _render_switch_value,
    Platform.SELECT: _render_select_value,
    Platform.TIME: _render_time_value,
}


class ModbusBridgeReadOnlySensor(ModbusBridgeEntity, SensorEntity):
    """A sensor that displays the read-only state of a control entity.

    Note: api_client is passed as None since this entity never writes to the inverter.
    """

    def __init__(self, coordinator: DataUpdateCoordinator, entry, desc: dict, entity_prefix: str, platform: Platform):
        """Initialize the read-only sensor."""
        super().__init__(coordinator, entry, desc, entity_prefix, None)
        self._platform = platform
        self._attr_icon = self._desc.get("icon")
        self._attr_unique_id = f"{super().unique_id}_readonly"

    @property
    def native_value(self):
        """Return the state of the sensor, formatted correctly for its original type."""
        register_value = self.coordinator.data.get(self._register_type, {}).get(self._register)
        if register_value is None:
            return None

        renderer = _READONLY_RENDERERS.get(self._platform)
        if renderer:
            return renderer(register_value, self._desc)
        return register_value

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement if it was originally a number entity."""
        if self._platform == Platform.NUMBER:
            return self._desc.get("unit") or None
        return None
