"""Parameter answers (0x95 / 0xD2) are decoded in full."""

import os
import sys
from binascii import crc_hqx
from types import SimpleNamespace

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
from delonghi_primadonna.device import parse_parameters  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}


def answer(answer_id: int, start: int, *values: int) -> bytes:
    """Build a parameter answer with a valid CRC."""
    body = bytearray([0xD0, 7 + 4 * len(values), answer_id, 0x0F,
                      start >> 8, start & 0xFF])
    for value in values:
        body += value.to_bytes(4, "big")
    body += b"\x00\x00"
    crc = crc_hqx(bytes(body[:-2]), 0x1D0F).to_bytes(2, "big")
    body[-2:] = crc
    return bytes(body)


def test_single_value():
    assert parse_parameters(answer(0x95, 0x3F, 0x1C)) == {0x3F: 0x1C}


def test_consecutive_values_increment_the_id():
    frame = answer(0x95, 0x3D, 2, 3, 4)
    assert parse_parameters(frame) == {0x3D: 2, 0x3E: 3, 0x3F: 4}


def test_values_are_32_bit_big_endian():
    assert parse_parameters(answer(0x95, 0x32, 0x01020304)) == {
        0x32: 0x01020304
    }


def test_truncated_or_foreign_frames_give_nothing():
    assert parse_parameters(b"") == {}
    assert parse_parameters(b"\xd0\x05\x75\x0f\xda\x25") == {}
    # A length byte that promises more values than the frame holds
    frame = bytearray(answer(0x95, 0x3F, 1))
    frame[1] = 0x20
    assert parse_parameters(bytes(frame)) == {0x3F: 1}


async def test_device_keeps_every_value():
    device = DelongiPrimadonna(CONFIG, None)
    device._handle_parameter_data(answer(0x95, 0x3D, 1, 2, 0x1C))

    assert device.parameters == {0x3D: 1, 0x3E: 2, 0x3F: 0x1C}
    # 0x3f in the middle of a longer answer still feeds the switches
    assert device.switches.sounds is True
    assert device.switches.cup_light is True
    assert device.switches.energy_save is True
    assert device._switches_raw == 0x1C


async def test_d2_answers_use_the_same_decoder():
    hass = SimpleNamespace(bus=SimpleNamespace(async_fire=lambda *a: None))
    device = DelongiPrimadonna(CONFIG, hass)
    await device._handle_data(None, answer(0xD2, 0x32, 2))

    assert device.parameters == {0x32: 2}


async def test_switch_values_are_unchanged_for_a_single_value():
    device = DelongiPrimadonna(CONFIG, None)
    device._handle_parameter_data(answer(0x95, 0x3F, 0x08))

    assert device.switches.cup_light is True
    assert device.switches.sounds is False
    assert device.switches.energy_save is False
