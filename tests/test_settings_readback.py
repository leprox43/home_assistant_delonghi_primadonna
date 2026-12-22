"""Water hardness, temperature and auto-off are read back (0x95)."""

import os
import sys
from binascii import crc_hqx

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
from delonghi_primadonna.device import build_parameter_read  # noqa: E402
from delonghi_primadonna.select import EnergySaveModeSelect  # noqa: E402
from delonghi_primadonna.select import WaterHardnessSelect  # noqa: E402
from delonghi_primadonna.select import WaterTemperatureSelect  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}


def answer(start: int, *values: int) -> bytes:
    body = bytearray([0xD0, 7 + 4 * len(values), 0x95, 0x0F,
                      start >> 8, start & 0xFF])
    for value in values:
        body += value.to_bytes(4, "big")
    body += crc_hqx(bytes(body), 0x1D0F).to_bytes(2, "big")
    return bytes(body)


def test_read_request_layout_matches_the_known_0x3f_read():
    """Same bytes as BYTES_LOAD_SWITCHES (the existing 0x3f read)."""
    from delonghi_primadonna.const import BYTES_LOAD_SWITCHES

    assert build_parameter_read(0x3F, 1) == BYTES_LOAD_SWITCHES


def test_read_request_for_several_parameters():
    assert build_parameter_read(0x3D, 3) == [
        0x0D, 0x08, 0x95, 0x0F, 0x00, 0x3D, 0x03, 0x00, 0x00
    ]
    # 5-10 parameters use 0xA1, as in the app's r0(); more are capped at 10
    assert build_parameter_read(0x3D, 5)[2] == 0xA1
    assert build_parameter_read(0x3D, 20)[6] == 10


async def test_update_settings_reads_the_three_parameters():
    device = DelongiPrimadonna(CONFIG, None)
    sent = []

    async def send_command(message, retries=3):
        sent.append(list(message))
        return True

    device.send_command = send_command
    await device.update_settings()

    assert [(m[4] << 8 | m[5], m[6]) for m in sent] == [(0x32, 1), (0x3D, 3)]

    # Throttled: a second call right away sends nothing
    await device.update_settings()
    assert len(sent) == 2


def make_selects():
    device = DelongiPrimadonna(CONFIG, None)
    return (
        device,
        WaterHardnessSelect(device, None),
        WaterTemperatureSelect(device, None),
        EnergySaveModeSelect(device, None),
    )


async def test_selects_follow_the_values_read_from_the_machine():
    device, hardness, temperature, auto_off = make_selects()
    # Defaults until something is read
    assert hardness.current_option == "Soft"
    assert temperature.current_option == "Low"

    device._handle_parameter_data(answer(0x32, 2))
    device._handle_parameter_data(answer(0x3D, 3, 4, 0x1C))

    assert hardness.current_option == "Hard"
    assert temperature.current_option == "Highest"
    assert auto_off.current_option == "3h"
    # The same answer still feeds the 0x3f switches
    assert device.switches.sounds is True


async def test_out_of_range_value_keeps_the_last_known_option():
    device, hardness, _, _ = make_selects()
    hardness._attr_current_option = "Medium"

    device._handle_parameter_data(answer(0x32, 9))

    assert hardness.current_option == "Medium"


async def test_writing_a_setting_updates_what_the_select_shows():
    """The write is optimistic, so it must not revert to the old read."""
    device, hardness, temperature, auto_off = make_selects()

    async def send_command(message, retries=3):
        return True

    device.send_command = send_command
    device._handle_parameter_data(answer(0x32, 0))

    await device.set_water_hardness(3)
    await device.set_water_temperature(2)
    await device.set_auto_power_off(0)

    assert hardness.current_option == "Very Hard"
    assert temperature.current_option == "High"
    assert auto_off.current_option == "15min"
