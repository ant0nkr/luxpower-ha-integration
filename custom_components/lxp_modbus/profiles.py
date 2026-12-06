"""Model-family register profiles (#187).

The integration ships one register map and one set of entity descriptions for every
supported inverter. A profile records how one model family differs from that base map,
backed by evidence from real hardware: a fixture with the model, firmware and a raw
register capture (tests/fixtures/profiles/).

This first version covers availability only: which entities a family does not
implement. It does not change how any register is decoded.

Rules:
* A profile is selected from the first poll, by device type code (hold 19) and model
  code (hold 7-8). Both must match a verified capture.
* Anything else (unknown device type or model, no settings read yet) gets the base
  profile, which changes nothing: unverified models never lose an entity.
* Unique IDs do not depend on the profile, so entities that stay keep their entity ID
  and history.

What the integration does with an entity the profile marks as unsupported is the
"unsupported_entities" option:
* "keep"    - create it anyway (behaviour before profiles)
* "disable" - create it disabled. Like the PV-string handling, this only affects
              entities that are not registered yet; existing ones keep their state.
* "hide"    - do not create it. Already registered entities stay in the registry (and
              keep their history) as "no longer provided" until the user removes them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re

from .const import CONF_UNSUPPORTED_ENTITIES, DEFAULT_UNSUPPORTED_ENTITIES
from .utils import decode_model_from_registers, format_firmware_version

_LOGGER = logging.getLogger(__name__)

UNSUPPORTED_KEEP = "keep"
UNSUPPORTED_DISABLE = "disable"
UNSUPPORTED_HIDE = "hide"
UNSUPPORTED_MODES = [UNSUPPORTED_KEEP, UNSUPPORTED_DISABLE, UNSUPPORTED_HIDE]

H_DEVICE_TYPE = 19
H_MODEL = (7, 8)

# Diagnostic entities read 0 when all is well; no profile may remove them.
ALWAYS_KEEP = frozenset({
    "Internal Fault Code", "Exception Reason 1", "Exception Reason 2",
    "Charge Discharge Disable Reason",
})


@dataclass(frozen=True)
class RegisterProfile:
    """How one model family differs from the base register map."""

    key: str
    name: str
    device_types: frozenset[int] = frozenset()
    models: frozenset[str] = frozenset()
    unsupported_hold: frozenset[int] = frozenset()
    unsupported_input: frozenset[int] = frozenset()
    unsupported_names: tuple[re.Pattern, ...] = ()
    evidence: tuple[str, ...] = field(default=())

    def matches(self, device_type, model) -> bool:
        return device_type in self.device_types and model in self.models

    def unsupported_reason(self, desc: dict) -> str | None:
        """Why this family does not implement the entity, or None to keep it."""
        name = desc.get("name", "")
        if name in ALWAYS_KEEP:
            return None
        for pattern in self.unsupported_names:
            if pattern.search(name):
                return f"{self.name}: no '{pattern.pattern}' values"
        reg, reg_type = desc.get("register"), desc.get("register_type")
        if not isinstance(reg, int):
            return None
        if reg_type == "hold" and reg in self.unsupported_hold:
            return f"{self.name}: hold register {reg} not implemented"
        if reg_type == "input" and reg in self.unsupported_input:
            return f"{self.name}: input register {reg} not implemented"
        return None


BASE_PROFILE = RegisterProfile(key="base", name="LuxPower base map")

# LuxPower SNA12000 EU: off-grid, single-phase. Evidence:
# tests/fixtures/profiles/luxpower_sna12000_eu_fcaa.json (firmware CFAA-000D0E).
SNA_EU = RegisterProfile(
    key="luxpower_sna_eu",
    name="LuxPower SNA EU",
    device_types=frozenset({22}),
    models=frozenset({"fcaa"}),
    # Grid-tie features this off-grid unit does not have: QV/PF/Volt-Watt curves,
    # frequency derating, peak shaving, WattNode CTs, SOC calibration, LCD settings.
    # Each reads 0 in every capture and is marked empty in the SNA cloud register map.
    unsupported_hold=frozenset({
        92, 93, 94, 95, 96, 97, 115, 117, 124, 132, 134, 135, 136, 138, 139, 140, 141,
        142, 143, 171, 172, 173, 174, 175, 181, 182, 183, 184, 185, 186, 187, 188, 189,
        190, 191, 192, 193, 199, 202, 205, 206, 207, 208, 209, 210, 211, 212, 224, 225,
        232, 235, 236, 242, 244, 245, 248, 249, 250, 252, 260,
    }),
    # The 7-day calendar (hold 500+) stays: it is mostly 0, but hold 602 and 608 hold
    # values, so the capture does not show it is unused.
    unsupported_input=frozenset({71, 114, 139, 214, 215, 216}),
    # Single-phase 230 V: no S/T phases and no split phase. Input 14/21/22 hold other
    # data on this model (5635.3 V / 513.6 V / 417.7 V if read as voltages).
    unsupported_names=(re.compile(r"\b[ST]-Phase\b"), re.compile(r"\bL[12]N\b")),
    evidence=("luxpower_sna12000_eu_fcaa.json",),
)

PROFILES: tuple[RegisterProfile, ...] = (SNA_EU,)


@dataclass(frozen=True)
class ProfileSelection:
    """The profile chosen for one config entry, and why."""

    profile: RegisterProfile
    reason: str
    device_type: int | None = None
    model: str | None = None
    firmware: str | None = None

    @property
    def is_fallback(self) -> bool:
        return self.profile is BASE_PROFILE

    def as_diagnostics(self) -> dict:
        return {
            "key": self.profile.key,
            "name": self.profile.name,
            "fallback": self.is_fallback,
            "reason": self.reason,
            "device_type": self.device_type,
            "model": self.model,
            "firmware": self.firmware,
            "evidence": list(self.profile.evidence),
        }


def select_profile(data: dict | None) -> ProfileSelection:
    """Pick the profile for the inverter that produced this poll."""
    hold = (data or {}).get("hold") or {}
    if H_DEVICE_TYPE not in hold or not all(reg in hold for reg in H_MODEL):
        return ProfileSelection(BASE_PROFILE, "settings registers not read yet")

    device_type = hold[H_DEVICE_TYPE]
    model = decode_model_from_registers(hold)
    firmware = format_firmware_version(hold)
    for profile in PROFILES:
        if profile.matches(device_type, model):
            return ProfileSelection(
                profile, f"device type {device_type} and model '{model}' match",
                device_type, model, firmware,
            )
    return ProfileSelection(
        BASE_PROFILE, f"no verified profile for device type {device_type}, model '{model}'",
        device_type, model, firmware,
    )


def apply_profile(descriptions, selection: ProfileSelection | None, mode: str | None,
                  label: str = "") -> list:
    """Drop or disable the descriptions the selected profile does not support.

    The shared descriptions are never modified: a disabled one is a copy.
    """
    if selection is None or selection.is_fallback or mode not in (
        UNSUPPORTED_DISABLE, UNSUPPORTED_HIDE
    ):
        return list(descriptions)

    result, unsupported = [], 0
    for desc in descriptions:
        reason = selection.profile.unsupported_reason(desc)
        if reason is None:
            result.append(desc)
            continue
        unsupported += 1
        _LOGGER.debug("Profile %s (%s): %s -> %s", selection.profile.key, mode,
                      desc.get("name"), reason)
        if mode == UNSUPPORTED_DISABLE:
            result.append({**desc, "enabled": False})
    if unsupported:
        _LOGGER.info("Profile %s: %d %s entities %s", selection.profile.key, unsupported,
                     label, "not created" if mode == UNSUPPORTED_HIDE else "disabled by default")
    return result


def entry_descriptions(entry_data: dict, descriptions, label: str = "") -> list:
    """The descriptions a platform should create for one config entry."""
    mode = (entry_data.get("settings") or {}).get(
        CONF_UNSUPPORTED_ENTITIES, DEFAULT_UNSUPPORTED_ENTITIES
    )
    return apply_profile(descriptions, entry_data.get("profile"), mode, label)
