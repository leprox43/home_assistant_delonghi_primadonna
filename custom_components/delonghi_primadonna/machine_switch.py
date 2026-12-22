from __future__ import annotations

from enum import Enum
from typing import List


class MachineSwitch(Enum):
    """Known machine switches."""

    WATER_SPOUT = "water_spout"
    MOTOR_UP = "motor_up"
    MOTOR_DOWN = "motor_down"
    COFFEE_WASTE_CONTAINER = "coffee_waste_container"
    WATER_TANK_ABSENT = "water_tank_absent"
    KNOB = "knob"
    WATER_LEVEL_LOW = "water_level_low"
    COFFEE_JUG = "coffee_jug"
    IFD_CARAFFE = "ifd_caraffe"
    CIOCCO_TANK = "ciocco_tank"
    CLEAN_KNOB = "clean_knob"
    DOOR_OPENED = "door_opened"
    PREGROUND_DOOR_OPENED = "preground_door_opened"
    UNKNOWN_SWITCH = "unknown_switch"
    IGNORE_SWITCH = "ignore_switch"


_SWITCH_BIT_MAP: dict[int, MachineSwitch] = {
    0: MachineSwitch.WATER_SPOUT,
    1: MachineSwitch.MOTOR_UP,
    2: MachineSwitch.MOTOR_DOWN,
    3: MachineSwitch.COFFEE_WASTE_CONTAINER,
    4: MachineSwitch.WATER_TANK_ABSENT,
    5: MachineSwitch.KNOB,
    6: MachineSwitch.WATER_LEVEL_LOW,
    7: MachineSwitch.COFFEE_JUG,
    8: MachineSwitch.IFD_CARAFFE,
    9: MachineSwitch.CIOCCO_TANK,
    10: MachineSwitch.CLEAN_KNOB,
    11: MachineSwitch.IGNORE_SWITCH,
    12: MachineSwitch.IGNORE_SWITCH,
    13: MachineSwitch.DOOR_OPENED,
    14: MachineSwitch.PREGROUND_DOOR_OPENED,
}


def switch_from_bit(index: int) -> MachineSwitch:
    """Return machine switch for a bit index."""
    return _SWITCH_BIT_MAP.get(index, MachineSwitch.UNKNOWN_SWITCH)


# The official app drops these from the list of switches it shows
# (m6/p.java IGNORE in APK v4.9.6): the motor end stops, the low water
# level and the coffee jug. Reporting them only produced spurious active
# switches. Bits 8 and 9 are presence flags, exposed as their own binary
# sensors; bit 0 follows the water spout.
APP_IGNORED_SWITCHES = (
    MachineSwitch.MOTOR_UP,
    MachineSwitch.MOTOR_DOWN,
    MachineSwitch.WATER_LEVEL_LOW,
    MachineSwitch.COFFEE_JUG,
)


def _switch_mask(data: bytes) -> int:
    """Return the 16 bit switch mask of a v2 monitor frame."""
    return data[5] | (data[6] << 8)


def is_switch_set(data: bytes, switch: MachineSwitch) -> bool | None:
    """Return whether a switch is set in a v2 monitor frame.

    None when the frame is too short to carry the switches.
    """
    if len(data) < 7:
        return None
    for bit, candidate in _SWITCH_BIT_MAP.items():
        if candidate is switch:
            return bool(_switch_mask(data) & (1 << bit))
    return None


def parse_switches(data: bytes) -> List[MachineSwitch]:
    """Parse switch states from a monitor mode response."""
    if len(data) < 7:
        return []
    mask = _switch_mask(data)
    result: List[MachineSwitch] = []
    for bit in range(16):
        if mask & (1 << bit):
            sw = switch_from_bit(bit)
            if sw not in (
                MachineSwitch.IGNORE_SWITCH,
                MachineSwitch.WATER_SPOUT,
                MachineSwitch.IFD_CARAFFE,
                MachineSwitch.CIOCCO_TANK,
                MachineSwitch.UNKNOWN_SWITCH,
                *APP_IGNORED_SWITCHES,
            ) and sw not in result:
                result.append(sw)
    return result


__all__ = [
    "APP_IGNORED_SWITCHES",
    "MachineSwitch",
    "is_switch_set",
    "parse_switches",
    "switch_from_bit",
]
