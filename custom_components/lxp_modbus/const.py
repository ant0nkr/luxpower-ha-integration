from typing import Final
from homeassistant.const import Platform

DOMAIN = "lxp_modbus"

PLATFORMS: Final = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.TIME,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.SWITCH,
]

CONF_HOST = "host"
CONF_PORT = "port"
CONF_DONGLE_SERIAL = "dongle_serial"
CONF_INVERTER_SERIAL = "inverter_serial"
CONF_POLL_INTERVAL = "poll_interval"
CONF_ENTITY_PREFIX = "entity_prefix"
CONF_RATED_POWER = "rated_power"
CONF_READ_ONLY = "read_only"
CONF_REGISTER_BLOCK_SIZE = "register_block_size"
CONF_CONNECTION_RETRIES = "connection_retries"
CONF_ENABLE_DEVICE_GROUPING = "enable_device_grouping"
CONF_BATTERY_ENTITIES = "battery_entities"
CONF_BATTERY_VOLTAGE_CLASS = "battery_voltage_class"
CONF_UNSUPPORTED_ENTITIES = "unsupported_entities"

INTEGRATION_TITLE = "LuxPower Inverter (Modbus)"


DEFAULT_POLL_INTERVAL = 60  # seconds
DEFAULT_ENTITY_PREFIX = ""
DEFAULT_RATED_POWER = 5000
DEFAULT_READ_ONLY = False
DEFAULT_PORT = 8000
DEFAULT_REGISTER_BLOCK_SIZE = 125
DEFAULT_CONNECTION_RETRIES = 3
DEFAULT_ENABLE_DEVICE_GROUPING = True
# What to do with entities the inverter's model-family profile does not implement
# (see profiles.py). "disable" only affects entities that are not registered yet.
DEFAULT_UNSUPPORTED_ENTITIES = "disable"
DEFAULT_BATTERY_ENTITIES = "none"  # User must explicitly enable; not all batteries provide data

# The voltage limits in the entity descriptions were all written for 48 V battery
# systems. The newer lineup also has 12 V and 24 V models, where those limits are
# meaningless: a 24 V user cannot set 25.6 V through a 38.5-52.0 V range.
DEFAULT_BATTERY_VOLTAGE_CLASS = 48
BATTERY_VOLTAGE_CLASSES = [12, 24, 48]
REFERENCE_BATTERY_VOLTAGE_CLASS = 48  # what the declared ranges assume

# Legacy firmware may only support smaller block sizes
LEGACY_REGISTER_BLOCK_SIZE = 40
TOTAL_REGISTERS = 750 # Total number of registers available

# Packet recovery constants
MAX_PACKET_RECOVERY_ATTEMPTS = 3
MAX_PACKET_SIZE = 1024  # Maximum reasonable packet size in bytes
PACKET_RECOVERY_TIMEOUT = 2  # Timeout for packet recovery operations

RESPONSE_OVERHEAD: Final = 37  # Minimum response length from inverter (protocol overhead)
WRITE_RESPONSE_LENGTH = 76  # Based on documentation for a single write ack

BATTERY_INFO_START_REGISTER = 5000  # Start of battery info register range

# Communication timeouts (seconds)
READ_TIMEOUT = 3
WRITE_READ_TIMEOUT = 5  # Timeout waiting for a write acknowledgement
WRITE_RETRY_DELAY = 1
# Connection retries happen inside a single poll, so the total backoff has to stay
# well below the poll interval. The retry sleep is taken outside the shared lock so
# it never blocks a user-initiated write.
INITIAL_RETRY_DELAY = 2
MAX_RETRY_DELAY = 10
RETRY_BACKOFF_MULTIPLIER = 1.5

# Number of consecutive poll failures tolerated before entities are marked
# unavailable. Small window so a flaky dongle does not cause UI flapping, while
# stale values are never presented as live for long.
MAX_CACHED_DATA_FAILURES = 2

# A register the inverter does not implement reads back with all bits set
UNIMPLEMENTED_REGISTER_VALUE = 0xFFFF

# Standard Modbus exception codes. The inverter answers a rejected write with the
# function code OR'd with 0x80 and one of these; retrying such a write cannot help,
# because the inverter has understood the request and refused it.
MODBUS_EXCEPTION_MESSAGES = {
    1: "illegal function - the inverter does not support this operation",
    2: "illegal data address - this register is not writable on this model",
    3: "illegal data value - the inverter rejected this value",
    4: "device failure - the inverter reported an internal error",
    5: "acknowledge - the inverter accepted the request but is still processing it",
    6: "device busy - the inverter is busy, try again later",
    8: "memory parity error",
    10: "gateway path unavailable",
    11: "gateway target device failed to respond",
}

# Hold registers hold configuration: they only change when something writes them,
# so re-reading them on every poll doubles the request count for no new data. They
# are refreshed every Nth poll, and always immediately after a successful write.
HOLD_REGISTER_POLL_EVERY = 5

# A sensor derived from hold registers is only as fresh as the last settings pass. Once its
# source registers have gone this many settings passes without a read, they are stale and
# not just sparsely read: the connection is down, or the pass keeps failing. The sensor then
# goes unavailable, so a dead source does not look healthy. A settings pass is every
# HOLD_REGISTER_POLL_EVERY polls, and each poll takes about HELD_POLL_ALLOWANCE_SECONDS on
# top of the poll interval, because the next one is scheduled after it finishes.
HELD_SOURCE_STALE_CYCLES = 3
HELD_POLL_ALLOWANCE_SECONDS = 10

# Some batteries report nothing on the battery register block even though the
# inverter reports packs connected (non-LuxPower BMS). Rather than give up, the
# block is polled less often after repeated empty responses, and every poll again
# as soon as any data appears.
BATTERY_EMPTY_POLLS_BEFORE_BACKOFF = 5
BATTERY_BACKOFF_POLL_EVERY = 10

# Serial number validation
SERIAL_LENGTH = 10
