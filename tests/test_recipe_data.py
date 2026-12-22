"""0xA3 / 0xA6 / 0xB0 answers are decoded and kept on the device.

The frames are built from the layouts of the app's parsers (C2442d.L(),
u0() and X() in APK v4.9.6); there is no real capture of these answers in
the repo yet.
"""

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
from delonghi_primadonna.recipe_data import RecipeRange  # noqa: E402
from delonghi_primadonna.recipe_data import (  # noqa: E402
    parse_recipe_checksums, parse_recipe_quantities, parse_recipe_ranges)

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}


def frame(answer_id: int, payload: bytes) -> bytes:
    body = bytearray([0xD0, len(payload) + 5, answer_id, 0xF0]) + payload
    body += crc_hqx(bytes(body), 0x1D0F).to_bytes(2, "big")
    return bytes(body)


def test_checksums():
    """Four profiles, then the custom recipes and the names checksums."""
    payload = bytes.fromhex("0102 0304 0506 0708 0910 a1a2")
    result = parse_recipe_checksums(frame(0xA3, payload))

    assert result.quantities == [0x0102, 0x0304, 0x0506, 0x0708]
    assert result.custom_recipes == 0x0910
    assert result.names == 0xA1A2


def test_checksums_with_the_default_six_profiles():
    payload = bytes(range(12)) + bytes.fromhex("beef cafe")
    result = parse_recipe_checksums(frame(0xA3, payload))

    assert len(result.quantities) == 6
    assert (result.custom_recipes, result.names) == (0xBEEF, 0xCAFE)


def test_quantities_mix_narrow_and_wide_tags():
    """Profile 1, beverage 7: coffee 40 ml (wide), taste 3, milk 82 (wide)."""
    payload = bytes.fromhex("01 07  01 0028  02 03  09 0052  0b 01")
    profile, beverage, tags = parse_recipe_quantities(frame(0xA6, payload))

    assert (profile, beverage) == (1, 7)
    assert tags == {0x01: 40, 0x02: 3, 0x09: 82, 0x0B: 1}


def test_ranges_mix_narrow_and_wide_tags():
    payload = bytes.fromhex(
        "07  00 00 02 03  01 0014 0028 00fa  02 01 03 05"
    )
    beverage, ranges = parse_recipe_ranges(frame(0xB0, payload))

    assert beverage == 7
    assert ranges == {
        0x00: RecipeRange(0, 2, 3),
        0x01: RecipeRange(20, 40, 250),
        0x02: RecipeRange(1, 3, 5),
    }


def test_wrong_or_truncated_frames_give_nothing():
    assert parse_recipe_checksums(b"") is None
    assert parse_recipe_quantities(frame(0xA3, b"\x01\x02")) is None
    assert parse_recipe_ranges(frame(0xA6, b"\x01")) is None
    assert parse_recipe_checksums(frame(0xA3, b"\x01\x02")) is None
    # A wide tag cut short by the end of the frame stops the decoding
    # instead of reading the CRC as data
    _, _, tags = parse_recipe_quantities(
        frame(0xA6, bytes.fromhex("0107 0100"))
    )
    assert tags == {}


async def test_device_keeps_what_it_receives():
    hass = SimpleNamespace(bus=SimpleNamespace(async_fire=lambda *a: None))
    device = DelongiPrimadonna(CONFIG, hass)

    await device._handle_data(
        None, frame(0xA3, bytes.fromhex("0001 0002 0003 0004"))
    )
    await device._handle_data(
        None, frame(0xA6, bytes.fromhex("01 05 02 04"))
    )
    await device._handle_data(
        None, frame(0xB0, bytes.fromhex("05 02 01 03 05"))
    )

    assert device.recipe_checksums.quantities == [1, 2]
    assert device.recipe_quantities == {(1, 5): {0x02: 4}}
    assert device.recipe_ranges == {5: {0x02: RecipeRange(1, 3, 5)}}
