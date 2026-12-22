"""Regressions for the switches sensor (#285)."""

import os
import sys

sys.path.append(
    os.path.abspath(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "custom_components",
        )
    )
)

from delonghi_primadonna.device import DelongiPrimadonna  # noqa: E402
from delonghi_primadonna.machine_switch import (  # noqa: E402
    APP_IGNORED_SWITCHES, MachineSwitch, parse_switches)
from delonghi_primadonna.sensor import \
    DelongiPrimadonnaSwitchesSensor  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}


def make_sensor(*switches):
    device = DelongiPrimadonna(CONFIG, None)
    device.active_switches = list(switches)
    return DelongiPrimadonnaSwitchesSensor(device, None)


def test_no_switch_is_none():
    sensor = make_sensor()
    assert sensor.native_value == "none"
    assert sensor.extra_state_attributes == {"active_switches": []}


def test_single_switch():
    sensor = make_sensor(MachineSwitch.KNOB)
    assert sensor.native_value == "knob"


def test_several_switches_report_one_valid_option():
    """Two active switches used to be joined into an invalid state."""
    sensor = make_sensor(
        MachineSwitch.KNOB, MachineSwitch.CLEAN_KNOB
    )
    assert sensor.native_value in sensor.options
    assert sensor.native_value == "clean_knob"
    assert sensor.extra_state_attributes == {
        "active_switches": ["knob", "clean_knob"],
    }


def test_alert_wins_over_other_alert_by_priority():
    sensor = make_sensor(
        MachineSwitch.KNOB,
        MachineSwitch.COFFEE_WASTE_CONTAINER,
        MachineSwitch.WATER_TANK_ABSENT,
    )
    assert sensor.native_value == "water_tank_absent"


def test_without_alert_first_active_switch_wins():
    sensor = make_sensor(MachineSwitch.KNOB, MachineSwitch.WATER_SPOUT)
    assert sensor.native_value == "knob"


def test_every_combination_is_a_valid_option():
    candidates = [
        s for s in MachineSwitch
        if s not in (
            MachineSwitch.IGNORE_SWITCH,
            MachineSwitch.UNKNOWN_SWITCH,
            *APP_IGNORED_SWITCHES,
        )
    ]
    for first in candidates:
        for second in candidates:
            sensor = make_sensor(first, second)
            assert sensor.native_value in sensor.options


def monitor_frame(mask: int, length: int = 19) -> bytes:
    data = bytearray(length)
    data[0] = 0xD0
    data[1] = length - 1
    data[2] = 0x75
    data[5] = mask & 0xFF
    data[6] = (mask >> 8) & 0xFF
    return bytes(data)


def test_switches_the_app_ignores_are_not_listed():
    """Bits 1, 2, 6 and 7 are IGNORE in the app (m6/p.java)."""
    for bit in (1, 2, 6, 7):
        assert parse_switches(monitor_frame(1 << bit)) == [], bit


def test_used_switches_are_still_listed():
    mask = (1 << 3) | (1 << 4) | (1 << 5) | (1 << 10) | (1 << 13) | (1 << 14)
    assert parse_switches(monitor_frame(mask)) == [
        MachineSwitch.COFFEE_WASTE_CONTAINER,
        MachineSwitch.WATER_TANK_ABSENT,
        MachineSwitch.KNOB,
        MachineSwitch.CLEAN_KNOB,
        MachineSwitch.DOOR_OPENED,
        MachineSwitch.PREGROUND_DOOR_OPENED,
    ]


def test_bit_11_does_not_clear_other_switches():
    """The old rule cleared bits 2 and 9 when bit 11 was set.

    It dates from a layout where bit 9 was the waste container; the app
    has no such rule, and bit 9 is now the chocolate container presence.
    """
    mask = (1 << 11) | (1 << 5)
    assert parse_switches(monitor_frame(mask)) == [MachineSwitch.KNOB]


def apply(device, mask, answer_id=0x75):
    from delonghi_primadonna.device import parse_monitor_data
    packet = monitor_frame(mask)
    device._handle_monitor_data(parse_monitor_data(packet), answer_id, packet)


def test_presence_is_unknown_until_a_v2_frame_arrives():
    device = DelongiPrimadonna(CONFIG, None)
    assert device.milk_carafe_present is None
    assert device.chocolate_container_present is None


def test_presence_follows_bits_8_and_9():
    device = DelongiPrimadonna(CONFIG, None)

    apply(device, 1 << 8)
    assert device.milk_carafe_present is True
    assert device.chocolate_container_present is False

    apply(device, 1 << 9)
    assert device.milk_carafe_present is False
    assert device.chocolate_container_present is True

    # Presence is not an active switch
    assert device.active_switches == []


def test_v1_frames_leave_presence_alone():
    device = DelongiPrimadonna(CONFIG, None)
    frame = bytearray(19)
    frame[0], frame[1], frame[2] = 0xD0, 0x12, 0x70
    frame[9] = 0xFF
    frame[10] = 0xFF
    from delonghi_primadonna.device import parse_monitor_data
    device._handle_monitor_data(
        parse_monitor_data(bytes(frame)), 0x70, bytes(frame)
    )
    assert device.milk_carafe_present is None
    assert device.chocolate_container_present is None


def test_presence_binary_sensors():
    from delonghi_primadonna.binary_sensor import \
        DelongiPrimadonnaPresenceSensor

    device = DelongiPrimadonna(CONFIG, None)
    carafe = DelongiPrimadonnaPresenceSensor(
        device, None, 'milk_carafe', 'milk_carafe_present', 'mdi:cup-water'
    )
    choco = DelongiPrimadonnaPresenceSensor(
        device, None, 'chocolate_container',
        'chocolate_container_present', 'mdi:chocolate',
    )
    assert carafe.unique_id != choco.unique_id
    assert carafe.is_on is None
    assert carafe.entity_registry_enabled_default is False

    apply(device, 1 << 8)
    assert carafe.is_on is True
    assert choco.is_on is False
