import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    DOMAIN,
    BATTERY_VOLTAGE_CLASSES,
    CONF_BATTERY_VOLTAGE_CLASS,
    CONF_ENTITY_PREFIX,
    CONF_RATED_POWER,
    DEFAULT_BATTERY_VOLTAGE_CLASS,
    DEFAULT_ENTITY_PREFIX,
    REFERENCE_BATTERY_VOLTAGE_CLASS,
    UNIMPLEMENTED_REGISTER_VALUE,
)
from .entity import ModbusBridgeEntity
from .profiles import entry_descriptions
from .entity_descriptions.number_types import NUMBER_TYPES

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass, entry, async_add_entities):
    """Set up number entities from a config entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    entity_prefix = hass.data[DOMAIN][entry.entry_id]['settings'].get(CONF_ENTITY_PREFIX, DEFAULT_ENTITY_PREFIX)
    api_client = hass.data[DOMAIN][entry.entry_id]["api_client"]
    
    entities = [
        ModbusBridgeNumber(coordinator, entry, desc, entity_prefix, api_client)
        for desc in entry_descriptions(hass.data[DOMAIN][entry.entry_id], NUMBER_TYPES, "number")
        if not desc.get("percent_of_rated_power") or rated_power(entry)
    ]
    async_add_entities(entities)


def rated_power(entry) -> int | None:
    """Return the configured inverter rated power in watts, if it is usable.

    Entities that convert a percentage into kW are meaningless without it, so
    they are not created when it is missing or zero.
    """
    value = entry.data.get(CONF_RATED_POWER)
    return value if isinstance(value, (int, float)) and value > 0 else None

class ModbusBridgeNumber(ModbusBridgeEntity, NumberEntity):
    """Represents a number entity that reads and writes a register value."""

    def __init__(self, coordinator: DataUpdateCoordinator, entry, desc: dict, entity_prefix: str, api_client):
        """Initialize the number entity."""
        super().__init__(coordinator, entry, desc, entity_prefix, api_client)
        
        # Set number-specific attributes from the description. Battery voltage limits
        # are written for 48 V systems, so they are rescaled for 12 V and 24 V models.
        # The register scale (multiplier) is unaffected: the register is still 0.1 V.
        voltage_factor = self._battery_voltage_factor(entry, desc)
        self._attr_native_min_value = round(desc["min"] * voltage_factor, 1)
        self._attr_native_max_value = round(desc["max"] * voltage_factor, 1)
        self._attr_native_step = desc.get("step", 1)
        # "" is not the same as no unit to Home Assistant
        self._attr_native_unit_of_measurement = desc.get("unit") or None
        self._attr_icon = desc.get("icon")
        
        # Use explicit mode from description, with sensible defaults
        mode_str = desc.get("mode", "box").upper()  # Default to BOX
        self._attr_mode = getattr(NumberMode, mode_str, NumberMode.BOX)
        
        # Store the multiplier for scaling
        self._multiplier = desc.get("multiplier", 1)
        
        # Store extract and compose functions for signed values and bit manipulation
        self._extract_fn = desc.get("extract")
        self._compose_fn = desc.get("compose")

        # Some registers hold a percentage of the inverter's rated power. The
        # LuxPower app shows those settings in kW, so this presents the same
        # number the app does while the register keeps holding a percentage.
        self._rated_power = rated_power(entry) if desc.get("percent_of_rated_power") else None
        if self._rated_power:
            self._attr_native_unit_of_measurement = "kW"
            # One step is one percent of rated power. A fixed 0.1 kW step would
            # offer values the register cannot hold — on a 12 kW inverter one
            # percent is 0.12 kW — so setting 0.3 would read back as 0.24.
            self._attr_native_step = self._percent_to_kw(1)
            self._attr_native_min_value = self._percent_to_kw(desc["min"])
            self._attr_native_max_value = self._percent_to_kw(desc["max"])
            self._attr_suggested_display_precision = 2

        # A negative minimum means the register carries a signed value, so the
        # all-bits-set pattern is -1 rather than "not implemented".
        self._is_signed = self._attr_native_min_value < 0

    @staticmethod
    def _battery_voltage_factor(entry, desc: dict) -> float:
        """Return the factor to rescale a battery voltage limit by.

        1.0 for anything that is not a battery voltage, so grid, PV, bus and
        per-cell limits are never touched.
        """
        if not desc.get("battery_voltage"):
            return 1.0

        configured = entry.data.get(
            CONF_BATTERY_VOLTAGE_CLASS, DEFAULT_BATTERY_VOLTAGE_CLASS
        )
        if configured not in BATTERY_VOLTAGE_CLASSES:
            _LOGGER.warning(
                "Unknown battery voltage class %s, using %s V",
                configured, DEFAULT_BATTERY_VOLTAGE_CLASS,
            )
            configured = DEFAULT_BATTERY_VOLTAGE_CLASS

        return configured / REFERENCE_BATTERY_VOLTAGE_CLASS

    def _percent_to_kw(self, percent: float) -> float:
        """Convert a percentage of rated power to kW."""
        return round(percent * self._rated_power / 100 / 1000, 3)

    def _kw_to_percent(self, kilowatts: float) -> int:
        """Convert kW back to the percentage the register holds."""
        percent = round(kilowatts * 1000 * 100 / self._rated_power)
        return max(self._desc["min"], min(self._desc["max"], percent))

    @property
    def native_value(self) -> float | None:
        """Return the current value of the number entity."""
        register_value = self.coordinator.data.get(self._register_type, {}).get(self._register)
        if register_value is None:
            return None

        # Registers the inverter does not implement read back as all bits set, which
        # would surface as e.g. 6553.5 V. Everything else is reported as-is: a value
        # outside the documented range is still what the inverter holds — 0 commonly
        # means "not configured", and firmwares do report values the docs do not list.
        #
        # Signed registers are excluded: there 0xFFFF is -1, a perfectly ordinary
        # value (e.g. a CT power offset of -1 W).
        if not self._is_signed and register_value == UNIMPLEMENTED_REGISTER_VALUE:
            _LOGGER.debug(
                "Ignoring unimplemented register for '%s': register %s reads 0x%04X",
                self.name, self._register, register_value,
            )
            return None

        # Apply extract function if defined (for handling signed values, bit extraction, etc.)
        if self._extract_fn:
            register_value = self._extract_fn(register_value)

        if self._rated_power:
            return self._percent_to_kw(register_value)

        # Scale the raw register value for display in the UI
        scaled_value = register_value / self._multiplier

        # Return a clean int if it's a whole number, otherwise a float
        return int(scaled_value) if scaled_value == int(scaled_value) else scaled_value

    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        # Scale the UI value up to the raw integer value for writing to the register.
        # round() is required: int(58.1 * 10) is 580, not 581, because 58.1 has no
        # exact binary representation — truncating writes the wrong value.
        if self._rated_power:
            value_to_write = self._kw_to_percent(value)
        else:
            value_to_write = int(round(value * self._multiplier))

        if self._compose_fn:
            await self._async_write_register(
                lambda current: self._compose_fn(current, value_to_write)
            )
        else:
            # No compose function means this entity owns the whole register.
            await self._async_write_register(
                lambda _current: value_to_write, needs_current=False
            )
