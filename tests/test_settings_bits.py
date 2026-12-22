"""Cup warmer and auto start, read from bits of parameter 0x3f."""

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

from delonghi_primadonna.binary_sensor import \
    DelongiPrimadonnaSettingSensor  # noqa: E402
from delonghi_primadonna.binary_sensor import async_setup_entry  # noqa: E402
from delonghi_primadonna.const import DOMAIN  # noqa: E402
from delonghi_primadonna.device import DelongiPrimadonna  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}
# Catalog entries with and without the two settings
WITH_SETTINGS = "0132217030"
WITHOUT_SETTINGS = "0132215332"


def settings_answer(value: int) -> bytes:
    body = bytearray([0xD0, 0x0B, 0x95, 0x0F, 0x00, 0x3F])
    body += value.to_bytes(4, "big")
    body += crc_hqx(bytes(body), 0x1D0F).to_bytes(2, "big")
    return bytes(body)


def test_unknown_until_the_parameter_is_read():
    device = DelongiPrimadonna(CONFIG, None)
    assert device.switches.cup_warmer is None
    assert device.switches.auto_start is None


def test_cup_warmer_is_bit_0x20():
    device = DelongiPrimadonna(CONFIG, None)

    device._handle_parameter_data(settings_answer(0x20))
    assert device.switches.cup_warmer is True

    device._handle_parameter_data(settings_answer(0x1C))
    assert device.switches.cup_warmer is False


def test_auto_start_is_inverted():
    """Enabled when bit 0x01 is clear (Parameter.f() in the app)."""
    device = DelongiPrimadonna(CONFIG, None)

    device._handle_parameter_data(settings_answer(0x00))
    assert device.switches.auto_start is True

    device._handle_parameter_data(settings_answer(0x01))
    assert device.switches.auto_start is False


def test_existing_switches_are_unchanged():
    device = DelongiPrimadonna(CONFIG, None)
    device._handle_parameter_data(settings_answer(0x08))

    assert device.switches.cup_light is True
    assert device.switches.sounds is False
    assert device.switches.energy_save is False


def test_write_keeps_the_read_only_bits():
    """Cup warmer and auto start must survive a write of the others."""
    device = DelongiPrimadonna(CONFIG, None)
    device._handle_parameter_data(settings_answer(0x20 | 0x01))

    device.switches.cup_light = True
    command = device._make_switch_command()

    assert command[9] == 0x20 | 0x01 | 0x08


async def sensors_for(product_code):
    device = DelongiPrimadonna({**CONFIG, "model": product_code}, None)
    hass = SimpleNamespace(data={DOMAIN: {"uid": device}})
    added = []
    await async_setup_entry(
        hass, SimpleNamespace(unique_id="uid"), added.extend
    )
    return device, [
        e for e in added if isinstance(e, DelongiPrimadonnaSettingSensor)
    ]


async def test_sensors_only_for_machines_that_have_the_settings():
    _, with_settings = await sensors_for(WITH_SETTINGS)
    assert sorted(s._attr_translation_key for s in with_settings) == [
        "auto_start", "cup_warmer",
    ]

    _, without = await sensors_for(WITHOUT_SETTINGS)
    assert without == []


async def test_sensors_follow_the_device():
    device, sensors = await sensors_for(WITH_SETTINGS)
    by_key = {s._attr_translation_key: s for s in sensors}
    assert by_key["cup_warmer"].is_on is None

    device._handle_parameter_data(settings_answer(0x20))
    assert by_key["cup_warmer"].is_on is True
    assert by_key["auto_start"].is_on is True
