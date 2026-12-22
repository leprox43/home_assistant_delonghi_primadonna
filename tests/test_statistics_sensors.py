"""Which statistics id each counter sensor reads."""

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

from delonghi_primadonna.const import DOMAIN  # noqa: E402
from delonghi_primadonna.device import DelongiPrimadonna  # noqa: E402
from delonghi_primadonna.sensor import async_setup_entry  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}


async def build_sensors():
    device = DelongiPrimadonna(CONFIG, None)
    hass = SimpleNamespace(data={DOMAIN: {"uid": device}})
    entry = SimpleNamespace(unique_id="uid")
    added = []
    await async_setup_entry(hass, entry, added.extend)
    return device, {
        e._attr_translation_key: e for e in added
        if hasattr(e, "_param_id")
    }


async def test_coffee_with_milk_adds_up_3001_and_3003():
    """The app shows -3003 = 3001 + 3003 (APK B7/e.java)."""
    device, sensors = await build_sensors()
    sensor = sensors["total_coffee_with_milk"]
    assert sensor._param_id == -3003

    device.statistics[3001] = 10
    device.statistics[3003] = 5
    device.statistics[-3003] = 15
    assert sensor.native_value == 15


async def test_milk_cleaning_keeps_id_111():
    """111 was measured on a Dinamica Plus ECAM 370.85.SB; the app's 115 is
    not what that machine increments, so it must not be switched."""
    _, sensors = await build_sensors()
    assert sensors["milk_cleaning_count"]._param_id == 111
