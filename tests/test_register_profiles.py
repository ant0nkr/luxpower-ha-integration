"""Model-family register profiles (#187).

The unit tests check profile selection and filtering against a real capture
(tests/fixtures/profiles/). The end-to-end tests run the integration's own setup
against a fake dongle that serves that capture, and check what reaches the entity
registry: on first setup, with entities that already exist, across a reload, and for
an inverter no profile covers.
"""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from fake_dongle import FakeDongle
from custom_components.lxp_modbus.const import (
    CONF_BATTERY_ENTITIES,
    CONF_CONNECTION_RETRIES,
    CONF_DONGLE_SERIAL,
    CONF_ENTITY_PREFIX,
    CONF_HOST,
    CONF_INVERTER_SERIAL,
    CONF_POLL_INTERVAL,
    CONF_PORT,
    CONF_RATED_POWER,
    CONF_UNSUPPORTED_ENTITIES,
    DOMAIN,
)
from custom_components.lxp_modbus.diagnostics import async_get_config_entry_diagnostics
from custom_components.lxp_modbus.entity_descriptions.number_types import NUMBER_TYPES
from custom_components.lxp_modbus.entity_descriptions.selectbox_types import SELECTBOX_TYPES
from custom_components.lxp_modbus.entity_descriptions.sensor_types import SENSOR_TYPES
from custom_components.lxp_modbus.entity_descriptions.switch_types import SWITCH_TYPES
from custom_components.lxp_modbus.entity_descriptions.time_types import TIME_TYPES
from custom_components.lxp_modbus.profiles import (
    ALWAYS_KEEP,
    BASE_PROFILE,
    PROFILES,
    SNA_EU,
    SNA5000,
    UNSUPPORTED_DISABLE,
    UNSUPPORTED_HIDE,
    UNSUPPORTED_KEEP,
    apply_profile,
    select_profile,
)

FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
SNA_CAPTURE = FIXTURES / "luxpower_sna12000_eu_fcaa.json"

ALL_DESCRIPTIONS = {
    "sensor": SENSOR_TYPES,
    "number": NUMBER_TYPES,
    "select": SELECTBOX_TYPES,
    "switch": SWITCH_TYPES,
    "time": TIME_TYPES,
}


def load_capture(path=SNA_CAPTURE):
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["hold"] = {int(reg): value for reg, value in raw["hold"].items()}
    raw["input"] = {int(reg): value for reg, value in raw["input"].items()}
    return raw


@pytest.fixture(scope="module")
def capture():
    return load_capture()


# --- Evidence -------------------------------------------------------------------------

class TestEvidence:
    """Every profile is backed by a capture, and the capture backs every claim."""

    @pytest.mark.parametrize("profile", PROFILES, ids=lambda p: p.key)
    def test_every_profile_has_a_capture(self, profile):
        assert profile.evidence
        for name in profile.evidence:
            raw = load_capture(FIXTURES / name)
            for key in ("model", "firmware", "device_type", "source", "hold", "input"):
                assert key in raw, f"{name} lacks {key}"
            assert raw["device_type"] in profile.device_types
            assert raw["model"] in profile.models

    def test_capture_selects_its_profile(self, capture):
        selection = select_profile(capture)

        assert selection.profile is SNA_EU
        assert not selection.is_fallback
        assert selection.device_type == 22
        assert selection.model == "fcaa"
        assert selection.firmware == capture["firmware"]

    def test_unsupported_registers_read_zero_in_every_read(self, capture):
        """A register is only marked unsupported if it never held a value."""
        zero_hold = set(capture["always_zero"]["hold"])
        zero_input = set(capture["always_zero"]["input"])

        assert SNA_EU.unsupported_hold <= zero_hold, SNA_EU.unsupported_hold - zero_hold
        assert SNA_EU.unsupported_input <= zero_input, SNA_EU.unsupported_input - zero_input

    def test_capture_is_redacted(self, capture):
        """The serial number registers carry ASCII zeros, not a real serial."""
        for reg in range(2, 7):
            assert capture["hold"][reg] == 0x3030
        for reg in range(115, 120):
            assert capture["input"][reg] == 0x3030


# --- Selection and fallback -----------------------------------------------------------

class TestSelection:
    def test_no_data_falls_back_to_base(self):
        for data in (None, {}, {"hold": {}}, {"hold": {19: 22}}):
            selection = select_profile(data)
            assert selection.profile is BASE_PROFILE
            assert selection.is_fallback

    def test_unknown_device_type_falls_back(self, capture):
        hold = {**capture["hold"], 19: 99}

        selection = select_profile({"hold": hold})

        assert selection.is_fallback
        assert "99" in selection.reason

    def test_same_device_type_other_model_falls_back(self, capture):
        """The device type alone is not enough: the model code must match too."""
        hold = {**capture["hold"], 7: 0x6661}   # "fa" instead of "fc"

        assert select_profile({"hold": hold}).is_fallback

    def test_diagnostics_shape(self, capture):
        diag = select_profile(capture).as_diagnostics()

        assert diag["key"] == SNA_EU.key
        assert diag["fallback"] is False
        assert diag["evidence"] == list(SNA_EU.evidence)
        json.dumps(diag)


# --- Filtering --------------------------------------------------------------------------

class TestApplyProfile:
    @pytest.mark.parametrize("filename", SNA5000.evidence)
    def test_bcaa_keeps_all_entities_even_in_hide_mode(self, filename):
        data = load_capture(FIXTURES / filename)
        assert set(data["hold"]) == {7, 8, 9, 10, 19}
        assert set(data["input"]) == {27, 69, 77, 122, 123}
        selection = select_profile(data)
        assert selection.profile is SNA5000
        assert selection.firmware == data["firmware"]
        assert data["input"][123] > 0
        assert selection.profile.generator_power(data["input"]) == 0
        for descriptions in ALL_DESCRIPTIONS.values():
            assert apply_profile(descriptions, selection, UNSUPPORTED_HIDE) == list(descriptions)

    def test_zero_readings_alone_do_not_remove_inputs(self, capture):
        selection = select_profile(capture)
        kept = apply_profile(SENSOR_TYPES, selection, UNSUPPORTED_HIDE)
        inputs = {d.get("register") for d in kept if d["register_type"] == "input"}
        assert {71, 114, 139, 214, 215, 216} <= inputs

    def test_hold_exclusions_do_not_hide_load_inputs(self, capture):
        kept = apply_profile(SENSOR_TYPES, select_profile(capture), UNSUPPORTED_HIDE)
        assert {"EPS Load Power", "Grid Load Power"} <= {d["name"] for d in kept}

    def test_fallback_changes_nothing_in_any_mode(self):
        selection = select_profile({"hold": {19: 99, 7: 0, 8: 0}})
        for mode in (UNSUPPORTED_KEEP, UNSUPPORTED_DISABLE, UNSUPPORTED_HIDE):
            for descriptions in ALL_DESCRIPTIONS.values():
                assert apply_profile(descriptions, selection, mode) == list(descriptions)

    def test_keep_changes_nothing(self, capture):
        selection = select_profile(capture)
        assert apply_profile(SENSOR_TYPES, selection, UNSUPPORTED_KEEP) == list(SENSOR_TYPES)

    def test_hide_drops_only_unsupported(self, capture):
        selection = select_profile(capture)
        for descriptions in ALL_DESCRIPTIONS.values():
            kept = apply_profile(descriptions, selection, UNSUPPORTED_HIDE)
            expected = [d for d in descriptions if SNA_EU.unsupported_reason(d) is None]
            assert kept == expected

    def test_disable_keeps_every_entity_but_disables_unsupported(self, capture):
        selection = select_profile(capture)
        result = apply_profile(SENSOR_TYPES, selection, UNSUPPORTED_DISABLE)

        assert len(result) == len(SENSOR_TYPES)
        for before, after in zip(SENSOR_TYPES, result):
            if SNA_EU.unsupported_reason(before):
                assert after["enabled"] is False
                assert {k: v for k, v in after.items() if k != "enabled"} == \
                       {k: v for k, v in before.items() if k != "enabled"}
            else:
                assert after is before

    def test_shared_descriptions_are_not_modified(self, capture):
        selection = select_profile(capture)
        snapshot = [dict(d) for d in NUMBER_TYPES]

        apply_profile(NUMBER_TYPES, selection, UNSUPPORTED_DISABLE)
        apply_profile(NUMBER_TYPES, selection, UNSUPPORTED_HIDE)

        assert [dict(d) for d in NUMBER_TYPES] == snapshot

    def test_profile_marks_something_on_each_affected_platform(self, capture):
        selection = select_profile(capture)
        for platform in ("sensor", "number", "select", "time"):
            kept = apply_profile(ALL_DESCRIPTIONS[platform], selection, UNSUPPORTED_HIDE)
            assert len(kept) < len(ALL_DESCRIPTIONS[platform]), platform

    def test_fault_diagnostics_are_never_removed(self, capture):
        """These read 0 when nothing is wrong, which is no evidence they are unused."""
        selection = select_profile(capture)
        names = {d["name"] for d in apply_profile(SENSOR_TYPES, selection, UNSUPPORTED_HIDE)}
        present = {d["name"] for d in SENSOR_TYPES} & ALWAYS_KEEP

        assert present and present <= names

    def test_single_phase_unit_has_no_three_phase_sensors(self, capture):
        selection = select_profile(capture)
        names = {d["name"] for d in apply_profile(SENSOR_TYPES, selection, UNSUPPORTED_HIDE)}

        assert not any("S-Phase" in n or "T-Phase" in n for n in names)
        assert "Grid Voltage" in names


# --- Through the whole integration ----------------------------------------------------

PREFIX = "sna"
SERIAL = "0000000000"


def unique_id(desc, platform_suffix=""):
    id_name = desc["name"].replace(" ", "_").lower()
    return f"{PREFIX}_{desc['register']}_{id_name}{platform_suffix}"


def find(descriptions, name):
    return next(d for d in descriptions if d["name"] == name)


UNSUPPORTED_SENSOR = find(SENSOR_TYPES, "Grid Voltage S-Phase")       # input 13
UNSUPPORTED_NUMBER = find(NUMBER_TYPES, "Grid Peak Shaving Power")    # hold 206
UNSUPPORTED_TIME = find(TIME_TYPES, "Peak Shaving Start Time")        # hold 209
KEPT_SENSOR = find(SENSOR_TYPES, "Inverter State Code")         # input 0
KEPT_NUMBER = find(NUMBER_TYPES, "On-Grid Cut-Off SOC")


@pytest.fixture(autouse=True)
def fast_client():
    with patch("custom_components.lxp_modbus.classes.connection_manager.INITIAL_DATA_TIMEOUT", 0.01), \
            patch("custom_components.lxp_modbus.classes.modbus_client.READ_TIMEOUT", 0.05):
        yield


def capture_dongle(capture, overrides=None):
    hold, inp = dict(capture["hold"]), dict(capture["input"])
    hold.update(overrides or {})

    def value_of(function, register):
        source = hold if function == 3 else inp
        return source.get(register, 0)
    return FakeDongle(dongle=b"BA0000000A", serial=SERIAL.encode(), value_of=value_of)


def make_entry(hass, mode, read_only=False):
    data = {
        CONF_HOST: "192.0.2.1", CONF_PORT: 8000, CONF_DONGLE_SERIAL: "BA0000000A",
        CONF_INVERTER_SERIAL: SERIAL, CONF_POLL_INTERVAL: 60,
        CONF_ENTITY_PREFIX: PREFIX, CONF_RATED_POWER: 12000, CONF_CONNECTION_RETRIES: 1,
        CONF_BATTERY_ENTITIES: "none", "read_only": read_only,
    }
    if mode is not None:
        data[CONF_UNSUPPORTED_ENTITIES] = mode
    entry = MockConfigEntry(domain=DOMAIN, title="Inverter", data=data)
    entry.add_to_hass(hass)
    return entry


async def set_up(hass, entry, dongle):
    with patch("asyncio.open_connection", return_value=(dongle, dongle)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def reload(hass, entry, dongle):
    with patch("asyncio.open_connection", return_value=(dongle, dongle)):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


async def unload(hass, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def registered(hass, platform, uid):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform, DOMAIN, uid)
    return registry.async_get(entity_id) if entity_id else None


async def test_hide_does_not_create_unsupported_entities(hass, enable_custom_integrations, capture):
    entry = make_entry(hass, UNSUPPORTED_HIDE)
    await set_up(hass, entry, capture_dongle(capture))

    assert hass.data[DOMAIN][entry.entry_id]["profile"].profile is SNA_EU
    assert registered(hass, "sensor", unique_id(UNSUPPORTED_SENSOR)) is None
    assert registered(hass, "number", unique_id(UNSUPPORTED_NUMBER)) is None
    assert registered(hass, "time", unique_id(UNSUPPORTED_TIME)) is None
    assert registered(hass, "sensor", unique_id(KEPT_SENSOR)) is not None
    assert registered(hass, "number", unique_id(KEPT_NUMBER)) is not None
    await unload(hass, entry)


async def test_disable_registers_disabled(hass, enable_custom_integrations, capture):
    entry = make_entry(hass, UNSUPPORTED_DISABLE)
    await set_up(hass, entry, capture_dongle(capture))

    for platform, desc in (("sensor", UNSUPPORTED_SENSOR), ("number", UNSUPPORTED_NUMBER),
                           ("time", UNSUPPORTED_TIME)):
        reg_entry = registered(hass, platform, unique_id(desc))
        assert reg_entry is not None, desc["name"]
        assert reg_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    kept = registered(hass, "sensor", unique_id(KEPT_SENSOR))
    assert kept is not None and kept.disabled_by is None
    await unload(hass, entry)


@pytest.mark.parametrize("mode", [None, UNSUPPORTED_KEEP])
async def test_keep_creates_everything(hass, enable_custom_integrations, capture, mode):
    entry = make_entry(hass, mode)
    await set_up(hass, entry, capture_dongle(capture))

    reg_entry = registered(hass, "sensor", unique_id(UNSUPPORTED_SENSOR))
    assert reg_entry is not None and reg_entry.disabled_by is None
    await unload(hass, entry)


async def test_existing_entities_keep_their_ids_and_state(hass, enable_custom_integrations, capture):
    """An install that predates profiles: nothing the user has is renamed or switched off."""
    entry = make_entry(hass, UNSUPPORTED_DISABLE)
    registry = er.async_get(hass)
    kept = registry.async_get_or_create("sensor", DOMAIN, unique_id(KEPT_SENSOR),
                                        config_entry=entry, suggested_object_id="my_state")
    old = registry.async_get_or_create("sensor", DOMAIN, unique_id(UNSUPPORTED_SENSOR),
                                       config_entry=entry, suggested_object_id="my_s_phase")

    await set_up(hass, entry, capture_dongle(capture))

    assert registered(hass, "sensor", unique_id(KEPT_SENSOR)).entity_id == kept.entity_id
    still = registered(hass, "sensor", unique_id(UNSUPPORTED_SENSOR))
    assert still.entity_id == old.entity_id
    assert still.disabled_by is None    # disable only applies to new entities
    assert hass.states.get(kept.entity_id) is not None
    await unload(hass, entry)


async def test_hide_leaves_existing_entities_in_the_registry(hass, enable_custom_integrations, capture):
    """Hidden entities are not deleted: their history stays until the user removes them."""
    entry = make_entry(hass, UNSUPPORTED_HIDE)
    registry = er.async_get(hass)
    old = registry.async_get_or_create("sensor", DOMAIN, unique_id(UNSUPPORTED_SENSOR),
                                       config_entry=entry, suggested_object_id="my_s_phase")

    await set_up(hass, entry, capture_dongle(capture))

    still = registered(hass, "sensor", unique_id(UNSUPPORTED_SENSOR))
    assert still is not None and still.entity_id == old.entity_id
    await unload(hass, entry)


async def test_reload_gives_the_same_result(hass, enable_custom_integrations, capture):
    entry = make_entry(hass, UNSUPPORTED_HIDE)
    dongle = capture_dongle(capture)
    await set_up(hass, entry, dongle)
    before = {e.unique_id: e.entity_id
              for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}

    await reload(hass, entry, dongle)

    after = {e.unique_id: e.entity_id
             for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert after == before
    assert hass.data[DOMAIN][entry.entry_id]["profile"].profile is SNA_EU
    await unload(hass, entry)


async def test_unknown_device_type_creates_everything(hass, enable_custom_integrations, capture):
    """Hold 19 = 99: no profile, so even "hide" removes nothing."""
    entry = make_entry(hass, UNSUPPORTED_HIDE)
    await set_up(hass, entry, capture_dongle(capture, {19: 99}))

    selection = hass.data[DOMAIN][entry.entry_id]["profile"]
    assert selection.is_fallback
    reg_entry = registered(hass, "sensor", unique_id(UNSUPPORTED_SENSOR))
    assert reg_entry is not None and reg_entry.disabled_by is None
    assert registered(hass, "number", unique_id(UNSUPPORTED_NUMBER)) is not None
    await unload(hass, entry)


async def test_read_only_mirrors_follow_the_profile(hass, enable_custom_integrations, capture):
    entry = make_entry(hass, UNSUPPORTED_HIDE, read_only=True)
    await set_up(hass, entry, capture_dongle(capture))

    assert registered(hass, "sensor", unique_id(UNSUPPORTED_NUMBER, "_readonly")) is None
    assert registered(hass, "sensor", unique_id(KEPT_NUMBER, "_readonly")) is not None
    await unload(hass, entry)


async def test_diagnostics_show_the_profile(hass, enable_custom_integrations, capture):
    entry = make_entry(hass, UNSUPPORTED_HIDE)
    await set_up(hass, entry, capture_dongle(capture))

    diag = await async_get_config_entry_diagnostics(hass, entry)

    assert diag["profile"]["key"] == SNA_EU.key
    assert diag["profile"]["fallback"] is False
    assert diag["profile"]["unsupported_entities"] == UNSUPPORTED_HIDE
    assert diag["profile"]["model"] == "fcaa"
    await unload(hass, entry)


async def test_diagnostics_show_the_fallback(hass, enable_custom_integrations, capture):
    entry = make_entry(hass, None)
    await set_up(hass, entry, capture_dongle(capture, {19: 99}))

    diag = await async_get_config_entry_diagnostics(hass, entry)

    assert diag["profile"]["key"] == BASE_PROFILE.key
    assert diag["profile"]["fallback"] is True
    assert "99" in diag["profile"]["reason"]
    await unload(hass, entry)


@pytest.mark.parametrize("mode", [UNSUPPORTED_KEEP, UNSUPPORTED_DISABLE, UNSUPPORTED_HIDE])
async def test_sna5000_generator_power_in_home_assistant(hass, enable_custom_integrations, mode):
    entry = make_entry(hass, mode)
    capture = load_capture(FIXTURES / SNA5000.evidence[0])
    await set_up(hass, entry, capture_dongle(capture))
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["profile"]["key"] == SNA5000.key
    generator = registered(hass, "sensor", "sna_123_generator_power")
    assert generator.disabled_by is None
    assert float(hass.states.get(generator.entity_id).state) == 0
    assert "input_reader" not in find(SENSOR_TYPES, "Generator Power")
    await unload(hass, entry)
