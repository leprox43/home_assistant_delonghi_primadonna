"""Profile slots: 21 bytes normally, 22 on striker machines."""

import os
import sys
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

# Catalog entries: a Bluetooth machine and a striker (Eletta Explore)
BT_MACHINE = "0132217030"
STRIKER = "0132217079"


def make_device(product_code):
    hass = SimpleNamespace(bus=SimpleNamespace(async_fire=lambda *a: None))
    return DelongiPrimadonna(
        {"mac": "00:11:22:33:44:55", "model": product_code, "name": "T"},
        hass,
    )


def frame(slots, mug=False):
    """Header, then name(20) + icon (+ mug) per slot; no CRC (see
    make_profile_response in test_ble_lifecycle)."""
    body = bytearray([0xD0, 0x00, 0xA4, 0xF0])
    for name, icon in slots:
        body += name.encode("utf-16-be")[:20].ljust(20, b"\x00")
        body.append(icon)
        if mug:
            body.append(0x77)
    body[1] = len(body) - 1
    return bytes(body)


def test_striker_is_detected_from_the_catalog_app_model():
    assert make_device(STRIKER)._is_striker is True
    assert make_device(BT_MACHINE)._is_striker is False
    assert make_device("unknown")._is_striker is False


async def test_striker_slots_have_a_mug_byte():
    device = make_device(STRIKER)
    slots = [("Anna", 3), ("Bob", 5), ("Cy", 7), ("Dee", 9)]

    await device._handle_data(None, frame(slots, mug=True))

    assert device.profiles == ["Anna", "Bob", "Cy", "Dee"]
    assert device.profile_icons == {1: 3, 2: 5, 3: 7, 4: 9}


async def test_21_byte_stride_would_corrupt_striker_names():
    """What the bug looked like: the second name started one byte early."""
    device = make_device(BT_MACHINE)
    await device._handle_data(
        None, frame([("Anna", 3), ("Bob", 5)], mug=True)
    )

    assert device.profiles[0] == "Anna"
    assert device.profiles[1] != "Bob"


async def test_regular_machines_keep_the_21_byte_stride():
    device = make_device(BT_MACHINE)

    await device._handle_data(
        None, frame([("Anna", 3), ("Bob", 5), ("Cy", 7)])
    )

    assert device.profiles[:3] == ["Anna", "Bob", "Cy"]
    assert device.profile_icons == {1: 3, 2: 5, 3: 7}
