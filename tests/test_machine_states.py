"""The status sensor must reflect the state table."""

import asyncio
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
from delonghi_primadonna.device import parse_monitor_data  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}


def monitor_v2(status: int) -> bytes:
    data = bytearray(16)
    data[0] = 0xD0
    data[1] = 0x12
    data[2] = 0x75
    data[9] = status
    return bytes(data)


def status_for(state: int) -> str:
    device = DelongiPrimadonna(CONFIG, None)
    packet = monitor_v2(state)
    device._handle_monitor_data(parse_monitor_data(packet), 0x75, packet)
    return device.status


async def test_measured_states():
    """Measured on an ECAM 656.55.MS during a full descaling run."""
    assert status_for(4) == "descaling"
    assert status_for(5) == "delivering_steam"
    assert status_for(14) == "changing_filter"
    assert status_for(12) == "cleaning_milk_spout"


async def test_off_and_heating_are_not_reported_as_ready():
    """A branch above the table claimed Ready for 0, 1 and 5."""
    assert status_for(0) == "turned_off"
    assert status_for(1) == "heating"


async def test_status_2_is_shutting_down_not_washing():
    """Status 2 appears right after the power-off command.

    Measured on an ECAM 656.55.MS: ready at 19:31:23, power off sent at
    19:31:30, status 2 at 19:31:35 and nothing resembling a rinse.
    """
    assert status_for(2) == "shutting_down"


async def test_ready_still_reports_ready():
    assert status_for(7) == "ready"


async def test_coffee_and_milk_delivery_states():
    """States 16 and 17 are the app's coffee and milk delivery screens."""
    assert status_for(16) == "delivering_coffee"
    assert status_for(17) == "delivering_milk"


async def test_status_6_is_an_error_not_brewing():
    """The app treats state 6 as an abnormal stop, never as a brew."""
    assert status_for(6) == "machine_error"

    device = DelongiPrimadonna(CONFIG, None)
    packet = monitor_v2(6)
    device._handle_monitor_data(parse_monitor_data(packet), 0x75, packet)
    assert device.is_dispensing is False


def status_with_alarms(state: int, alarms: int, sub_status: int = 0):
    """Return (status, raw alarm bitmask) for a frame with these alarms."""
    data = bytearray(monitor_v2(state))
    data[7] = alarms & 0xFF
    data[8] = (alarms >> 8) & 0xFF
    data[12] = (alarms >> 16) & 0xFF
    data[13] = (alarms >> 24) & 0xFF
    data[10] = sub_status
    device = DelongiPrimadonna(CONFIG, None)
    packet = bytes(data)
    device._handle_monitor_data(parse_monitor_data(packet), 0x75, packet)
    return device.status, device.service


async def test_alarm_bits_the_app_ignores_do_not_set_the_status():
    """Bit 13 (tank_is_in_position) was seen in a real capture."""
    status, service = status_with_alarms(7, 1 << 13)
    assert status == "ready"
    # The raw bitmask keeps every bit for the descale / filter sensors
    assert service == 1 << 13

    for bit in (7, 10, 16, 20, 21, 23, 24, 26, 27, 28, 31):
        assert status_with_alarms(7, 1 << bit)[0] == "ready", bit

    # An ignored bit does not mask a real alarm above it
    assert status_with_alarms(7, (1 << 7) | (1 << 11))[0] == "empty_drip_tray"


async def test_maintenance_reminders_do_not_hide_ready_or_dispensing():
    """Bit 14 stays set after every milk drink (DEBUG_NOTES.md)."""
    for bit in (2, 3, 14):
        assert status_with_alarms(7, 1 << bit)[0] == "ready", bit
    assert status_with_alarms(7, (1 << 2) | (1 << 14))[0] == "ready"
    assert status_with_alarms(7, 1 << 14, sub_status=4)[0] == "ready"
    assert status_with_alarms(17, 1 << 14, sub_status=2)[0] == (
        "delivering_milk"
    )
    # Raw bitmask still feeds the descale binary sensor
    assert status_with_alarms(7, 1 << 2)[1] == 1 << 2


async def test_other_alarms_still_override_the_state():
    assert status_with_alarms(7, 1 << 0)[0] == "empty_water_tank"
    assert status_with_alarms(7, 1 << 1)[0] == "coffee_waste_container_full"
    assert status_with_alarms(7, 1 << 11)[0] == "empty_drip_tray"
    # A reminder next to a blocking alarm: the blocking one is shown
    assert status_with_alarms(7, (1 << 14) | (1 << 0))[0] == (
        "empty_water_tank"
    )
    # Reminders only yield to the machine state when it is ready or
    # dispensing; in other states they keep showing
    assert status_with_alarms(1, 1 << 14)[0] == "clean_knob"
    assert status_with_alarms(0, 1 << 2)[0] == "descale_alarm"


async def test_v1_frames_carry_no_switches():
    """MonitorData.g() is null for v1: bytes 9-10 are not switches."""
    data = bytearray(16)
    data[0], data[1], data[2] = 0xD0, 0x0E, 0x70
    data[8] = 7
    data[9] = 0xFF
    data[10] = 0xFF
    parsed = parse_monitor_data(bytes(data))

    assert parsed.switches == 0
    assert parsed.status == 7
    assert parsed.sub_status == 0xFF


async def run_tests():
    await test_measured_states()
    await test_off_and_heating_are_not_reported_as_ready()
    await test_status_2_is_shutting_down_not_washing()
    await test_ready_still_reports_ready()
    await test_coffee_and_milk_delivery_states()
    await test_status_6_is_an_error_not_brewing()
    await test_alarm_bits_the_app_ignores_do_not_set_the_status()
    await test_maintenance_reminders_do_not_hide_ready_or_dispensing()
    await test_other_alarms_still_override_the_state()
    await test_v1_frames_carry_no_switches()
    print("[SUCCESS] Machine states verified.")


if __name__ == "__main__":
    asyncio.run(run_tests())
