"""Delongi primadonna device description"""
import asyncio
import copy

try:
    from enum import StrEnum
except ImportError:  # pragma: no cover - fallback for older Home Assistant
    from homeassistant.backports.enum import StrEnum

import logging
import time
import uuid
from binascii import crc_hqx, hexlify
from dataclasses import dataclass
from datetime import datetime
from enum import IntFlag

from bleak.exc import BleakDBusError, BleakError
from bleak_retry_connector import (BleakClientWithServiceCache,
                                   establish_connection)
from homeassistant.components import bluetooth
from homeassistant.const import CONF_MAC, CONF_MODEL, CONF_NAME
from homeassistant.core import HomeAssistant

from .const import (ALARM_BITS_IGNORED_BY_APP, ALARM_BITS_MAINTENANCE,
                    AMERICANO_OFF, AMERICANO_ON, AVAILABLE_PROFILES,
                    BASE_COMMAND, BEVERAGE_NONE, BYTES_AUTOPOWEROFF_COMMAND,
                    BYTES_LOAD_PROFILES, BYTES_LOAD_SWITCHES, BYTES_POWER,
                    BYTES_POWER_OFF, BYTES_STATISTICS_COMMAND,
                    BYTES_SWITCH_COMMAND, BYTES_TIME_COMMAND,
                    BYTES_WATER_HARDNESS_COMMAND,
                    BYTES_WATER_TEMPERATURE_COMMAND, COFFE_OFF, COFFE_ON,
                    COFFEE_GROUNDS_CONTAINER_CLEAN,
                    COFFEE_GROUNDS_CONTAINER_DETACHED,
                    COFFEE_GROUNDS_CONTAINER_FULL, COMMAND_NAMES,
                    CONTROLL_CHARACTERISTIC, DEBUG, DEFAULT_DEVICE_NAME,
                    DEFAULT_IMAGE_URL, DEVICE_READY, DEVICE_STATUS,
                    DEVICE_TURNOFF, DOMAIN, DOPPIO_OFF, DOPPIO_ON,
                    ESPRESSO2_OFF, ESPRESSO2_ON, ESPRESSO_OFF, ESPRESSO_ON,
                    HOTWATER_OFF, HOTWATER_ON, LONG_OFF, LONG_ON,
                    MACHINE_STATUS, NAME_CHARACTERISTIC, NOZZLE_STATE,
                    PARAM_AUTO_POWER_OFF, PARAM_SWITCHES, PARAM_WATER_HARDNESS,
                    PARAM_WATER_TEMPERATURE, START_COFFEE, STEAM_OFF, STEAM_ON,
                    SWITCH_BIT_AUTO_START_OFF, SWITCH_BIT_CUP_LIGHT,
                    SWITCH_BIT_CUP_WARMER, SWITCH_BIT_ENERGY_SAVE,
                    SWITCH_BIT_SOUNDS, WATER_SHORTAGE, WATER_TANK_DETACHED)
from .machine_switch import MachineSwitch, is_switch_set, parse_switches
from .model import get_machine_model
from .recipe_data import (RecipeChecksums, RecipeRange, parse_recipe_checksums,
                          parse_recipe_quantities, parse_recipe_ranges)

_LOGGER = logging.getLogger(__name__)

# Seconds between two status requests (0x75), see #287.
STATUS_UPDATE_INTERVAL = 25
# Seconds between two reads of the settings parameters.
SETTINGS_INTERVAL = 300
# Pause before a command is resent after the machine answered "busy"
# (0xE1); the app waits 100 ms (C2442d in APK v4.9.6).
BUSY_RETRY_DELAY = 0.1
# Longest a status request may take before it is abandoned, so a BLE call
# that never returns cannot block every later poll.
STATUS_UPDATE_TIMEOUT = 20


class DeviceNotVisible(BleakError):
    """Home Assistant has no connectable Bluetooth device for the address.

    Raised when ``bluetooth.async_ble_device_from_address`` returns nothing.
    That is what a machine that is switched off looks like, which makes it
    the common case and not worth a warning on every poll. The same lookup
    also comes back empty for a mistyped MAC, a dead adapter, an offline
    Bluetooth proxy and a Bluetooth integration that is not loaded, so the
    condition is "not visible", not "off". A user action that fails because
    of it is still reported at error level by ``send_command``.

    Subclasses BleakError so existing handlers keep working.
    """


START_BYTE = 0xD0

# Sub-states of machine state 7 that are not a dispense. 0 is idle. 13 is
# "dispensing complete" for the app (BrewBeveragesViewModel.E(), the
# icn_dispensing_complete icon). 14 is not in the app; it was captured as
# the frame after a finished or cancelled drink, with 100 % progress
# (DEBUG_NOTES.md), so it is treated the same way.
SUBSTATE_NOT_DISPENSING = (0, 13, 14)


@dataclass
class MonitorData:
    """Monitor Data structure"""
    switches: int
    alarms: int
    status: int
    sub_status: int
    nozzle_state: int
    percentage: int = 0


def describe_command(message) -> str:
    """Name a command for log messages, falling back to its type byte."""
    if len(message) < 3:
        return 'unknown'
    return COMMAND_NAMES.get(message[2], f'0x{message[2]:02x}')


def parse_monitor_data(data: bytes) -> MonitorData | None:
    """Parse Monitor Data packet (v1 0x70 or v2 0x75)"""
    if len(data) < 3:
        return None

    answer_id = data[2]

    # Defaults
    switches = 0
    alarms = 0
    status = 0
    sub_status = 0
    nozzle_state = -1
    percentage = 0

    if answer_id == 0x75:  # MonitorDataV2
        if len(data) < 14:
            return None
        # Switches: Bytes 5, 6 (Little Endian)
        switches = data[5] + (data[6] << 8)

        # Alarms: Bytes 7, 8, 12, 13 (Little Endian in blocks)
        # Based on MonitorDataV2.b():
        # iS = z.S(bArr[7]) + (z.S(bArr[8]) << 8) + (z.S(bArr[12]) << 16) + \
        # (z.S(bArr[13]) << 24)
        alarms = (data[7]
                  + (data[8] << 8)
                  + (data[12] << 16)
                  + (data[13] << 24))

        # Status/State: Byte 9
        status = data[9]

        # SubStatus: Byte 10
        sub_status = data[10]

        # Nozzle State: Byte 4 (from MonitorDataV2.a())
        nozzle_state = data[4]

        # Dispensing progress: byte 11 carries the percentage
        # (see longshot MonitorV2Response)
        percentage = data[11]

    elif answer_id == 0x70:  # MonitorData (v1)
        if len(data) < 11:
            return None

        # Switches: none. MonitorData.g() returns null in the app for v1
        # frames, and byte 9 is the sub-state.
        switches = 0

        # Alarms: Bytes 4, 5
        # Based on MonitorData.b(): bArr[4] + (bArr[5] << 8)
        alarms = data[4] + (data[5] << 8)

        # Status/State: Byte 8
        # Based on MonitorData.f(): bArr[8]
        status = data[8]

        # SubStatus: Byte 9
        # Based on MonitorData.e(): bArr[9]
        sub_status = data[9]

        # Nozzle State: a() returns -1 for v1.
        nozzle_state = -1

    else:
        return None

    return MonitorData(
        switches, alarms, status, sub_status, nozzle_state, percentage
    )


def parse_parameters(data: bytes) -> dict[int, int]:
    """Decode a parameter answer (0x95 or 0xD2) into {id: value}.

    The start id is bytes 4-5; it is followed by (len - 7) / 4 consecutive
    32-bit big-endian values whose ids increment by one
    (C2442d.q0() in APK v4.9.6).
    """
    if len(data) < 12 or data[0] != START_BYTE:
        return {}
    start = (data[4] << 8) | data[5]
    count = (data[1] - 7) // 4
    # Never read past the frame, even if the length byte says more
    count = min(count, (len(data) - 8) // 4)
    return {
        start + index: int.from_bytes(
            data[6 + index * 4:10 + index * 4], byteorder='big'
        )
        for index in range(count)
    }


def build_parameter_read(start: int, count: int) -> list[int]:
    """Build a read request for ``count`` consecutive parameters.

    Same layout as the app's r0() (C2442d): 0x95 for up to 4 parameters,
    0xA1 for 5-10, both answered with 0x95. The CRC bytes are zeros and
    are filled in by send_command.
    """
    count = min(count, 10)
    return [
        0x0d, 0x08, 0x95 if count <= 4 else 0xA1,
        0x0f if start < 1000 else 0xF0,
        (start >> 8) & 0xFF, start & 0xFF, count, 0x00, 0x00,
    ]


class BeverageEntityFeature(IntFlag):
    """Supported features of the beverage entity"""

    MAKE_BEVERAGE = 1
    SET_TEMPERATURE = 2
    SET_INTENCE = 4


class AvailableBeverage(StrEnum):
    """Coffee machine available beverages"""

    NONE = BEVERAGE_NONE
    STEAM = 'steam'
    LONG = 'long'
    COFFEE = 'coffee'
    DOPIO = 'dopio'
    HOTWATER = 'hot_water'
    ESPRESSO = 'espresso'
    AMERICANO = 'americano'
    ESPRESSO2 = 'espresso2'


class NotificationType(StrEnum):
    """Coffee machine notification types"""

    STATUS = 'status'
    PROCESS = 'process'


class BeverageCommand:
    """Coffee machine beverage commands"""

    def __init__(self, on, off):
        self.on = on
        self.off = off


class BeverageNotify:
    """Coffee machine beverage notifications"""

    def __init__(self, kind, description):
        self.kind = str(kind)
        self.description = str(description)


class DeviceSwitches:
    """All binary switches for the device"""

    def __init__(self):
        self.sounds = False
        self.energy_save = False
        self.cup_light = False
        self.filter = False
        self.is_on = False
        # Read-only bits of the settings parameter; None until it is read
        self.cup_warmer: bool | None = None
        self.auto_start: bool | None = None


# How long a statistics (0xA2) reply is awaited. The machine answers in
# about 200 ms when it answers at all; the generic 10 s only made a range it
# never answers hold the BLE lock for that long.
STATISTICS_REPLY_TIMEOUT = 3

# (first id, count) of each statistics range, in the order they are read
STATISTICS_RANGES = (
    (100, 10),
    # Extended maintenance counters. Kept at 110 as on master: 110-119
    # covers 111, the milk cleaning counter that sensor.py actually reads.
    (110, 10),
    # Coffee beverage totals (3000-3009)
    (3000, 10),
    # Cold milk, choco and tea statistics (3017=cold milk, 3021=choco,
    # 3025=tea)
    (3017, 10),
    # Optional additional coffee totals (3077 is combined with 3000 for
    # total coffee)
    (3077, 4),
)

# Longest frame the machine accepts in one write; see send_command
MAX_WRITE_LENGTH = 20

BEVERAGE_COMMANDS = {
    AvailableBeverage.NONE: BeverageCommand(DEBUG, DEBUG),
    AvailableBeverage.STEAM: BeverageCommand(STEAM_ON, STEAM_OFF),
    AvailableBeverage.LONG: BeverageCommand(LONG_ON, LONG_OFF),
    AvailableBeverage.COFFEE: BeverageCommand(COFFE_ON, COFFE_OFF),
    AvailableBeverage.DOPIO: BeverageCommand(DOPPIO_ON, DOPPIO_OFF),
    AvailableBeverage.HOTWATER: BeverageCommand(HOTWATER_ON, HOTWATER_OFF),
    AvailableBeverage.ESPRESSO: BeverageCommand(ESPRESSO_ON, ESPRESSO_OFF),
    AvailableBeverage.AMERICANO: BeverageCommand(AMERICANO_ON, AMERICANO_OFF),
    AvailableBeverage.ESPRESSO2: BeverageCommand(ESPRESSO2_ON, ESPRESSO2_OFF),
}

# Map recipe IDs from MachinesModels.json to existing hardcoded commands
RECIPE_ID_TO_BEVERAGE = {
    1: AvailableBeverage.ESPRESSO,     # Espresso Coffee
    2: AvailableBeverage.COFFEE,       # Regular Coffee
    3: AvailableBeverage.LONG,         # Long Coffee
    4: AvailableBeverage.ESPRESSO2,    # 2X Espresso Coffee
    5: AvailableBeverage.DOPIO,        # Doppio+
    6: AvailableBeverage.AMERICANO,    # Americano
    16: AvailableBeverage.HOTWATER,    # Hot Water
    17: AvailableBeverage.STEAM,       # Steam
}


def _build_stop_command(recipe_id: int) -> list[int]:
    """Build a stop command for any recipe ID."""
    return [0x0D, 0x08, 0x83, 0xF0, recipe_id & 0xFF, 0x02, 0x06, 0x00, 0x00]


# Byte 5 of a 0x83 beverage frame says what to do with the beverage.
# Coffee Link sets the top bit in one untraced case, so mask it off.
BEVERAGE_TRIGGER_START = 0x01
BEVERAGE_TRIGGER_SAVE = 0x00


def _is_beverage_start(frame) -> bool:
    """Whether a frame starts a beverage, which is not safe to repeat.

    Stops (trigger 0x02, as _build_stop_command sends) and saves
    (trigger 0x00) can be sent twice without harm.
    """
    return (
        len(frame) > 5
        and frame[2] == 0x83
        and frame[5] & 0x7F == BEVERAGE_TRIGGER_START
    )


def _build_start_command(recipe_id: int, coffee_qty: int = 0,
                         milk_qty: int = 0) -> list[int]:
    """Build a generic start command for a recipe.

    The command structure varies by recipe type, but this covers the common
    coffee-only and milk-drink patterns observed from the DeLonghi protocol.
    """
    rid = recipe_id & 0xFF

    if milk_qty <= 0:
        # Coffee-only format
        return [
            0x0D, 0x0D, 0x83, 0xF0, rid, 0x01,
            0x01, 0x00, coffee_qty & 0xFF,
            0x00, 0x00, 0x06, 0x00, 0x00,
        ]

    # Milk drink format (observed for cappuccino-like beverages)
    milk_lo = milk_qty & 0xFF
    milk_hi = (milk_qty >> 8) & 0xFF
    return [
        0x0D, 0x0F, 0x83, 0xF0, rid, 0x01,
        0x01, 0x00, coffee_qty & 0xFF,
        0x02, 0x02, milk_hi, milk_lo,
        0x06, 0x00, 0x00,
    ]


DEVICE_NOTIFICATION = {
    str(bytearray(DEVICE_READY)): BeverageNotify(
        NotificationType.STATUS, 'DeviceOK'
    ),
    str(bytearray(DEVICE_TURNOFF)): BeverageNotify(
        NotificationType.STATUS, 'DeviceOFF'
    ),
    str(bytearray(WATER_TANK_DETACHED)): BeverageNotify(
        NotificationType.STATUS, 'NoWaterTank'
    ),
    str(bytearray(WATER_SHORTAGE)): BeverageNotify(
        NotificationType.STATUS, 'NoWater'
    ),
    str(bytearray(COFFEE_GROUNDS_CONTAINER_DETACHED)): BeverageNotify(
        NotificationType.STATUS, 'NoGroundsContainer'
    ),
    str(bytearray(COFFEE_GROUNDS_CONTAINER_FULL)): BeverageNotify(
        NotificationType.STATUS, 'GroundsContainerFull'
    ),
    str(bytearray(COFFEE_GROUNDS_CONTAINER_CLEAN)): BeverageNotify(
        NotificationType.STATUS, 'GroundsContainerFull'
    ),
    str(bytearray(START_COFFEE)): BeverageNotify(
        NotificationType.STATUS, 'START_COFFEE'
    ),
}


class DelongiPrimadonna:
    """Delongi Primadonna class"""

    def __init__(self, config: dict, hass: HomeAssistant) -> None:
        """Initialize device"""
        self._device_status = None
        self._client = None
        self._hass = hass
        self._device = None
        self._connecting = False
        self.mac = config.get(CONF_MAC)
        self.name = config.get(CONF_NAME)
        self.product_code = config.get(CONF_MODEL)
        self.hostname = ''
        self.friendly_name = ''
        self.cooking = BEVERAGE_NONE
        self.connected = False
        self.notify = False
        self.steam_nozzle = NOZZLE_STATE[-1]
        self.service = 0
        self.status = 'ready'
        self.switches = DeviceSwitches()
        self.active_switches: list[MachineSwitch] = []
        # Presence of the milk carafe and the chocolate container. Only
        # 0x75 frames carry them, so they stay None (unknown) until one
        # arrives. A set bit means present (AbstractC2443e raises the
        # "insert carafe" alert when it is clear).
        self.milk_carafe_present: bool | None = None
        self.chocolate_container_present: bool | None = None
        self.sync_time = False
        self.is_dispensing = False
        self.dispensing_percentage = 0
        self.last_time_sync = 0.0
        self._lock = asyncio.Lock()
        self._rx_buffer = bytearray()
        self._response_event = None
        self._expected_statistics_start: int | None = None
        self._last_response: bytes | None = None
        self._busy_reply = False
        self._last_beverage_trigger: int | None = None
        self.statistics: dict[int, int | float] = {}
        self._last_stats_request = 0.0
        # True once a monitor frame has told us whether the machine is on
        self._monitor_received = False
        self._stats_lock = asyncio.Lock()
        self._switches_raw: int | None = None
        # Last value read for each parameter id (0x95 / 0xD2 answers)
        self.parameters: dict[int, int] = {}
        self._last_settings_request = 0.0
        # Recipe data as the machine reports it (0xA3 / 0xA6 / 0xB0). Not
        # used by any entity yet; see recipe_data.py.
        self.recipe_checksums: RecipeChecksums | None = None
        # (profile id, beverage id) -> {tag: value}
        self.recipe_quantities: dict[tuple[int, int], dict[int, int]] = {}
        # beverage id -> {tag: RecipeRange}
        self.recipe_ranges: dict[int, dict[int, RecipeRange]] = {}
        self._last_switches_request = 0.0
        self._statistics_task: asyncio.Task | None = None
        self._status_task: asyncio.Task | None = None
        self._settings_task: asyncio.Task | None = None
        self._last_status_request: float | None = None
        self._initialization_task: asyncio.Task | None = None
        machine = get_machine_model(self.product_code)
        self.model = (
            machine.name if machine and machine.name else 'Prima Donna'
        )
        self.image_url = (
            machine.image_url if machine and machine.image_url
            else DEFAULT_IMAGE_URL
        )
        # Striker machines (the app's EcamMachine.c(), the catalog's
        # appModelId) send a 22-byte profile slot instead of 21. None of
        # them is BLE-only today, so none is in the config flow's list.
        self._is_striker = 'striker' in (
            (machine.appModelId if machine else None) or ''
        ).lower()
        self._n_profiles = (
            machine.nProfiles
            if machine and machine.nProfiles
            else len(AVAILABLE_PROFILES)
        )
        # Per-device profile mapping so each instance keeps its own
        # names even when multiple machines are configured. The
        # module-level AVAILABLE_PROFILES is only used here as a
        # fallback source of default names; it is never mutated.
        self._profiles: dict[int, str] = {
            pid: AVAILABLE_PROFILES.get(pid, f"Profile {pid}")
            for pid in range(1, self._n_profiles + 1)
        }
        # Icon id of each profile, as read from the machine
        self.profile_icons: dict[int, int] = {}
        self.active_profile_id: int | None = None
        self.profiles = list(self._profiles.values())
        self._profiles_loaded = False

        # Build dynamic beverage list from machine recipes
        # name -> {id, coffee_qty, milk_qty}
        self._recipe_map: dict[str, dict] = {}
        self.available_beverages: list[str] = [BEVERAGE_NONE]
        if machine and machine.recipes:
            custom_idx = 0
            for recipe in machine.recipes:
                rname = recipe.name.value if recipe.name else None
                if rname and recipe.id is not None:
                    rid = int(recipe.id)
                    # Deduplicate: custom recipes get numbered names
                    if rname == "Custom":
                        custom_idx += 1
                        rname = f"Custom {custom_idx}"
                    elif rname in self._recipe_map:
                        rname = f"{rname} ({rid})"
                    self._recipe_map[rname] = {
                        'id': rid,
                        'coffee_qty': recipe.coffee_qty or 0,
                        'milk_qty': recipe.milk_qty or 0,
                    }
                    self.available_beverages.append(rname)
        if len(self.available_beverages) <= 1:
            # Fallback to legacy enum if no recipes
            self.available_beverages = [*AvailableBeverage]

    def set_initialization_task(self, task: asyncio.Task) -> None:
        """Track the device initialization task."""
        self._initialization_task = task

    async def cancel_initialization(self) -> None:
        """Cancel and wait for device initialization."""
        task = self._initialization_task
        self._initialization_task = None

        if task is None or task.done():
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def schedule_statistics_update(self) -> None:
        """Schedule a statistics update when needed."""
        task = self._statistics_task
        if task is not None and not task.done():
            return

        if time.monotonic() - self._last_stats_request < 60:
            return

        self._statistics_task = self._hass.async_create_background_task(
            self._run_statistics_update(),
            "delonghi statistics update",
        )

    def schedule_status_update(self) -> None:
        """Schedule a status request (0x75) when needed.

        Called by every entity that polls the machine state, so the
        status keeps refreshing whichever of them are enabled. Attempts
        are throttled, failed ones included, and never run twice at once.
        """
        task = self._status_task
        if task is not None and not task.done():
            return

        if (
            self._last_status_request is not None
            and time.monotonic() - self._last_status_request
            < STATUS_UPDATE_INTERVAL
        ):
            return

        self._last_status_request = time.monotonic()
        self._status_task = self._hass.async_create_background_task(
            self._run_status_update(),
            "delonghi status update",
        )

    async def _run_status_update(self) -> None:
        """Run a managed status update."""
        try:
            await asyncio.wait_for(
                self.get_device_name(), STATUS_UPDATE_TIMEOUT
            )
        except asyncio.TimeoutError:
            _LOGGER.warning(
                "Status update took more than %s s, abandoned",
                STATUS_UPDATE_TIMEOUT,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Status update failed")

    async def cancel_status_update(self) -> None:
        """Cancel and wait for a pending status update."""
        task = self._status_task
        self._status_task = None

        if task is None or task.done():
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def schedule_switches_update(self) -> None:
        """Read the settings parameter 0x3f in the background when due."""
        if time.monotonic() - self._last_switches_request < 30:
            return
        self._schedule_settings_read(
            self.update_switches, "delonghi switches update"
        )

    def schedule_settings_update(self) -> None:
        """Read hardness, temperature and auto power-off in the background."""
        if time.monotonic() - self._last_settings_request < SETTINGS_INTERVAL:
            return
        self._schedule_settings_read(
            self.update_settings, "delonghi settings update"
        )

    def _schedule_settings_read(self, read, name: str) -> None:
        """Run a settings read outside of the entity update.

        Entity updates must not wait for the BLE lock, which a statistics
        request can hold for seconds (Home Assistant logs an update that
        takes over 10 s). One read is in flight at a time; one that is
        skipped is retried by the next poll.
        """
        task = self._settings_task
        if task is not None and not task.done():
            return

        self._settings_task = self._hass.async_create_background_task(
            self._run_settings_read(read), name
        )

    async def _run_settings_read(self, read) -> None:
        """Run a managed settings read."""
        try:
            await read()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Settings read failed")

    async def cancel_settings_update(self) -> None:
        """Cancel and wait for a pending settings read."""
        task = self._settings_task
        self._settings_task = None

        if task is None or task.done():
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _run_statistics_update(self) -> None:
        """Run a managed statistics update."""
        try:
            await self.update_statistics()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Statistics update failed")

    async def cancel_statistics_update(self) -> None:
        """Cancel and wait for a pending statistics update."""
        task = self._statistics_task
        self._statistics_task = None

        if task is None or task.done():
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def disconnect(self):
        """Disconnect from the device."""
        _LOGGER.info("Disconnect from %s", self.mac)
        async with self._lock:
            client = self._client
            if client is not None and client.is_connected:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=5)
                except (
                    asyncio.TimeoutError,
                    Exception,
                ) as error:  # noqa: BLE001
                    _LOGGER.warning(
                        "Forced disconnect [%s]: %s",
                        type(error).__name__,
                        error
                    )
                finally:
                    self._client = None
                    self.connected = False
            else:
                self._client = None
                self.connected = False

    async def _connect(self):
        """Connect to the device."""
        if self._client is not None and self._client.is_connected:
            return

        self._client = None
        self.connected = False
        self._connecting = True
        try:
            self._device = bluetooth.async_ble_device_from_address(
                self._hass, self.mac, connectable=True
            )
            if not self._device:
                raise DeviceNotVisible(
                    f"{self.mac} is not currently visible to a "
                    f"connectable Bluetooth adapter"
                )

            _LOGGER.info("Connect to %s", self.mac)
            client = await establish_connection(
                BleakClientWithServiceCache,
                self._device,
                self.name or self.mac,
                max_attempts=3,
            )
            self._client = client

            try:
                self._rx_buffer.clear()
                await asyncio.wait_for(
                    client.start_notify(
                        uuid.UUID(CONTROLL_CHARACTERISTIC),
                        self._process_raw_data,
                    ),
                    timeout=10,
                )
                self.connected = True
            except asyncio.CancelledError:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=5)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    self._client = None
                raise
            except Exception:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=5)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    self._client = None
                raise

        except Exception as error:
            self.connected = False
            _LOGGER.log(
                logging.DEBUG
                if isinstance(error, DeviceNotVisible)
                else logging.WARNING,
                "BLE connect error: %s (type: %s)",
                error,
                type(error).__name__,
            )
            raise
        finally:
            self._connecting = False

    def _make_switch_command(self):
        """Make hex command.

        Uses the last settings byte read from the device as base so
        that bits not managed by this integration (e.g. the cup warmer
        on some models) are preserved instead of being overwritten.
        """
        base = (
            self._switches_raw
            if self._switches_raw is not None
            else int(BASE_COMMAND, 2)
        )
        for bit, enabled in (
            (SWITCH_BIT_ENERGY_SAVE, self.switches.energy_save),
            (SWITCH_BIT_CUP_LIGHT, self.switches.cup_light),
            (SWITCH_BIT_SOUNDS, self.switches.sounds),
        ):
            base = base | bit if enabled else base & ~bit
        self._switches_raw = base
        hex_command = BYTES_SWITCH_COMMAND.copy()
        hex_command[9] = base
        return hex_command

    def _handle_parameter_data(self, value: bytes) -> None:
        """Handle a parameter read response (0x95, or 0xD2).

        Layout: d0 <len> 95 0f <param_hi> <param_lo> then one 32-bit
        big-endian value per consecutive parameter id, then the crc16.
        Every value is stored in ``self.parameters``. Parameter 0x3f
        carries the settings bitmask; its low byte mirrors what
        BYTES_SWITCH_COMMAND writes.
        """
        parameters = parse_parameters(value)
        if not parameters:
            return
        self.parameters.update(parameters)
        _LOGGER.debug(
            'Parameters: %s',
            {f'0x{pid:02x}': val for pid, val in parameters.items()},
        )
        if PARAM_SWITCHES not in parameters:
            return
        raw = parameters[PARAM_SWITCHES] & 0xFF
        self._switches_raw = raw
        self.switches.cup_light = bool(raw & SWITCH_BIT_CUP_LIGHT)
        self.switches.sounds = bool(raw & SWITCH_BIT_SOUNDS)
        self.switches.energy_save = bool(raw & SWITCH_BIT_ENERGY_SAVE)
        self.switches.cup_warmer = bool(raw & SWITCH_BIT_CUP_WARMER)
        self.switches.auto_start = not raw & SWITCH_BIT_AUTO_START_OFF
        _LOGGER.debug('Settings parameter 0x3f = 0x%02x', raw)

    async def update_switches(self) -> None:
        """Request the settings parameter with throttling."""
        current_time = time.monotonic()
        if current_time - self._last_switches_request < 30:
            return
        self._last_switches_request = current_time
        await self.send_command(BYTES_LOAD_SWITCHES.copy())

    async def update_settings(self) -> None:
        """Read back water hardness, temperature and auto power-off.

        The selects for these were write-only, so a change made on the
        machine never reached Home Assistant. 0x32 is read on its own and
        0x3d-0x3f together, which also refreshes the switches carried by
        0x3f. Throttled like update_switches.
        """
        current_time = time.monotonic()
        if current_time - self._last_settings_request < SETTINGS_INTERVAL:
            return
        self._last_settings_request = current_time
        try:
            await self.send_command(
                build_parameter_read(PARAM_WATER_HARDNESS, 1)
            )
            await self.send_command(
                build_parameter_read(PARAM_WATER_TEMPERATURE, 3)
            )
        except asyncio.CancelledError:
            # Interrupted before it finished: let the next poll retry
            self._last_settings_request = 0.0
            raise

    async def _event_trigger(self, value):
        """
        Trigger event
        :param value: event value
        """
        event_data = {'data': str(hexlify(value, ' '))}

        notification_message = (
            str(hexlify(value, ' '))
            .replace(' ', ', 0x')
            .replace("b'", '[0x')
            .replace("'", ']')
        )

        if str(bytearray(value)) in DEVICE_NOTIFICATION:
            notification_message = DEVICE_NOTIFICATION.get(
                str(bytearray(value))
            ).description
            event_data.setdefault(
                'type', DEVICE_NOTIFICATION.get(str(bytearray(value))).kind
            )
            event_data.setdefault(
                'description',
                DEVICE_NOTIFICATION.get(str(bytearray(value))).description,
            )
        self._hass.bus.async_fire(f'{DOMAIN}_event', event_data)

        if self.notify:
            answer_id = f"{value[2]:02x}"
            await self._hass.services.async_call(
                'persistent_notification',
                'create',
                {
                    'message': notification_message,
                    'title': f'{self.name} {answer_id}',
                    'notification_id': f'{self.mac}_err_{uuid.uuid4()}',
                },
            )
        _LOGGER.debug('Event triggered: %s', event_data)

    @staticmethod
    def _has_valid_crc(packet: bytes) -> bool:
        """Return whether an assembled BLE packet has a valid CRC."""
        if len(packet) < 4:
            return False

        expected_crc = int.from_bytes(packet[-2:], byteorder='big')
        actual_crc = crc_hqx(packet[:-2], 0x1D0F)
        return actual_crc == expected_crc

    async def _process_raw_data(self, sender, value):
        """Assemble incoming BLE packets and pass complete messages."""
        self._rx_buffer.extend(value)

        while True:
            if len(self._rx_buffer) < 2:
                return
            try:
                start_index = self._rx_buffer.index(START_BYTE)
            except ValueError:
                self._rx_buffer.clear()
                return

            if start_index > 0:
                del self._rx_buffer[:start_index]

            if len(self._rx_buffer) < 2:
                return

            msg_len = self._rx_buffer[1] + 1

            if len(self._rx_buffer) < msg_len:
                return

            packet = bytes(self._rx_buffer[:msg_len])

            if not self._has_valid_crc(packet):
                _LOGGER.debug(
                    "Discarding invalid BLE frame candidate: %s",
                    hexlify(packet, " "),
                )
                del self._rx_buffer[0]
                continue

            del self._rx_buffer[:msg_len]
            await self._handle_data(sender, packet)

    async def _handle_data(self, sender, value):
        """Handle notifications from the device."""
        answer_id = value[2] if len(value) > 2 else None
        expected_statistics_start = self._expected_statistics_start
        response_start = (
            ((value[4] << 8) | value[5])
            if answer_id == 0xA2 and len(value) >= 12
            else None
        )
        statistics_response_matches = (
            expected_statistics_start is not None
            and response_start is not None
            and response_start >= expected_statistics_start
        )

        if answer_id in [0x75, 0x70]:
            monitor_data = parse_monitor_data(value)
            if monitor_data:
                self._handle_monitor_data(monitor_data, answer_id, value)
        elif answer_id == 0xA4:
            parsed = {}
            try:
                parsed = self._parse_profile_slots(list(value))
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Failed to parse profile response: %s", err)
            if parsed:
                self._profiles.update(
                    {pid: name for pid, (name, _) in parsed.items()}
                )
                self.profile_icons.update(
                    {
                        pid: icon for pid, (_, icon) in parsed.items()
                        if icon is not None
                    }
                )
            _LOGGER.debug(
                "Available profiles: %s",
                self._profiles
            )
            self.profiles = list(self._profiles.values())
        elif answer_id == 0xA9:
            profile_id = value[4] if len(value) > 4 else None
            status = value[5] if len(value) > 5 else None
            _LOGGER.debug(
                "Profile change response id=%s status=%s raw=%s",
                profile_id,
                status,
                hexlify(value, " "),
            )
            if profile_id is not None and status == 0:
                self.active_profile_id = profile_id
        elif answer_id == 0xA2:
            if statistics_response_matches:
                await self._parse_statistics(value)
            else:
                _LOGGER.debug(
                    "Ignoring unexpected statistics response: "
                    "expected start >= %s, got %s",
                    expected_statistics_start,
                    response_start,
                )
        elif answer_id in (0x95, 0xD2):
            self._handle_parameter_data(value)
        elif answer_id in (0x83, 0x90, 0xE2):
            self._check_acknowledgement(answer_id, value)
        elif answer_id in (0xA3, 0xA6, 0xB0):
            self._handle_recipe_data(answer_id, value)

        if (
            answer_id == 0xE1
            and self._response_event is not None
            and not self._response_event.is_set()
        ):
            # Busy: not the reply to anything. Wake the sender so it can
            # resend, but do not let it count as an answer.
            self._busy_reply = True
            self._response_event.set()
        elif (
            self._response_event is not None
            and not self._response_event.is_set()
        ):
            response_matches = (
                statistics_response_matches
                if expected_statistics_start is not None
                else answer_id != 0xA2
            )
            if response_matches:
                self._response_event.set()

        hex_value = hexlify(value, ' ')

        if self._device_status != hex_value:
            _LOGGER.debug(
                'Received data: %s from %s',
                hex_value,
                sender
            )
            await self._event_trigger(value)

        self._device_status = hex_value

    def _handle_recipe_data(self, answer_id: int, value: bytes) -> None:
        """Keep the recipe answers (0xA3, 0xA6, 0xB0) and log them."""
        if answer_id == 0xA3:
            checksums = parse_recipe_checksums(value)
            if checksums is not None:
                self.recipe_checksums = checksums
                _LOGGER.debug('Recipe checksums: %s', checksums)
        elif answer_id == 0xA6:
            quantities = parse_recipe_quantities(value)
            if quantities is not None:
                profile, beverage, tags = quantities
                self.recipe_quantities[(profile, beverage)] = tags
                _LOGGER.debug(
                    'Recipe quantities, profile %d beverage %d: %s',
                    profile, beverage,
                    {f'0x{tag:02x}': val for tag, val in tags.items()},
                )
        else:
            ranges = parse_recipe_ranges(value)
            if ranges is not None:
                beverage, tags = ranges
                self.recipe_ranges[beverage] = tags
                _LOGGER.debug(
                    'Recipe ranges, beverage %d: %s', beverage,
                    {f'0x{tag:02x}': r for tag, r in tags.items()},
                )

    def _check_acknowledgement(self, answer_id: int, value: bytes) -> None:
        """Log a warning when the machine reports that it refused a command.

        Layouts from the app's answer dispatcher (C2442d.L()):
        0x83 byte 4 is the save result and byte 5 the prepare result, 0 is
        success; 0x90 carries the parameter id in bytes 4-5 and the result
        in byte 6; 0xE2 carries the result in byte 4.
        """
        if answer_id == 0x83 and len(value) > 5:
            saved, prepared = value[4] == 0, value[5] == 0
            _LOGGER.debug('Beverage answer: saved=%s prepared=%s',
                          saved, prepared)
            # A start is judged on the prepare result and a save on the
            # save result; a stop answers with neither, so it is not judged.
            trigger = self._last_beverage_trigger
            if (trigger == BEVERAGE_TRIGGER_START and not prepared) or (
                trigger == BEVERAGE_TRIGGER_SAVE and not saved
            ):
                _LOGGER.warning(
                    'The machine refused the beverage command: %s',
                    hexlify(value, ' '),
                )
        elif answer_id == 0x90 and len(value) > 6 and value[6] != 0:
            _LOGGER.warning(
                'The machine refused to write parameter 0x%02x: %s',
                (value[4] << 8) | value[5],
                hexlify(value, ' '),
            )
        elif answer_id == 0xE2 and len(value) > 4 and value[4] != 0:
            _LOGGER.warning(
                'The machine refused to set the clock: %s',
                hexlify(value, ' '),
            )

    def _handle_monitor_data(
        self, monitor_data: MonitorData, answer_id: int, raw_packet: bytes
    ) -> None:
        """Apply parsed monitor data to device state."""
        # Power state
        if (
            self._monitor_received
            and not self.switches.is_on
            and monitor_data.status > 0
        ):
            # Woke up: read the statistics now rather than after the
            # throttle of a read made while it was off
            self._last_stats_request = 0.0
        self._monitor_received = True
        self.switches.is_on = monitor_data.status > 0

        # Dispensing: steam (5), milk preparation (10), hot water (11) and
        # the coffee (16) and milk (17) delivery states the official app
        # shows on its brewing screen are their own states; 7 covers both
        # idle and dispensing, and the progress counter is what tells them
        # apart - the same rule longshot uses for EcamStatus::Busy. State 5
        # was measured 2026-08-22: a 96 s
        # steam dispense reported 5 throughout, never 7. Maintenance programs
        # (descaling 4, milk cleaning 12, filter change 14) also report
        # progress but are deliberately not counted as dispensing.
        self.is_dispensing = (
            monitor_data.status in (5, 10, 11, 16, 17)
            or (
                monitor_data.status == 7
                and monitor_data.sub_status not in SUBSTATE_NOT_DISPENSING
            )
        )
        self.dispensing_percentage = (
            monitor_data.percentage if self.is_dispensing else 0
        )

        # Nozzle state (only present in v2 / 0x75 packets)
        if monitor_data.nozzle_state != -1:
            self.steam_nozzle = NOZZLE_STATE.get(
                monitor_data.nozzle_state, NOZZLE_STATE[-1]
            )

        # Alarm bitmask — feeds the Descale binary sensor (bit 2)
        self.service = monitor_data.alarms

        # Display status: the first alarm the app would show, or the
        # machine state. self.service above keeps every bit.
        machine_status = MACHINE_STATUS.get(
            monitor_data.status,
            f"State {monitor_data.status}"
        )
        shown = [
            bit for bit in range(32)
            if (monitor_data.alarms >> bit) & 1
            and bit not in ALARM_BITS_IGNORED_BY_APP
        ]
        # Maintenance reminders alone do not hide a ready or dispensing
        # machine; any other alarm still overrides the state.
        only_reminders = all(bit in ALARM_BITS_MAINTENANCE for bit in shown)
        if shown and not (
            only_reminders
            and (monitor_data.status == 7 or self.is_dispensing)
        ):
            self.status = DEVICE_STATUS.get(shown[0], 'unknown_alarm')
        else:
            self.status = machine_status

        # Active switches (v2 only; v1 uses different byte offsets)
        if answer_id == 0x75:
            self.active_switches = parse_switches(raw_packet)
            self.milk_carafe_present = is_switch_set(
                raw_packet, MachineSwitch.IFD_CARAFFE
            )
            self.chocolate_container_present = is_switch_set(
                raw_packet, MachineSwitch.CIOCCO_TANK
            )

    def _parse_profile_slots(
        self,
        data: list[int],
    ) -> dict[int, tuple[str, int | None]]:
        """Parse the profile slots: {id: (name, icon id)}.

        Slots without a name are left out, the icon id of a slot that is
        cut short by the end of the frame is None.
        """

        b = bytes(data)
        if len(b) < 4 or b[0] != 0xD0:
            raise ValueError("Wrong start byte")

        slots: dict[int, tuple[str, int | None]] = {}
        NAME_SIZE = 20
        NAME_HEADER = 4
        # A slot is the name, an icon byte and, on striker machines, a mug
        # byte (K0 against J0 in C2442d of APK v4.9.6)
        slot_size = NAME_SIZE + (2 if self._is_striker else 1)
        idx = NAME_HEADER
        for profile_index in range(1, self._n_profiles + 1):
            if idx + NAME_SIZE > len(b):
                break
            raw = b[idx:idx + NAME_SIZE]
            icon = b[idx + NAME_SIZE] if idx + NAME_SIZE < len(b) else None
            idx += slot_size
            # Names are UTF-16-BE and NUL-terminated inside their slot.
            # Cut at the terminator instead of decoding the padding, which
            # is what produced the UnicodeDecodeError on the whole reply.
            end = len(raw)
            for pos in range(0, len(raw) - 1, 2):
                if raw[pos] == 0 and raw[pos + 1] == 0:
                    end = pos
                    break
            name = raw[:end].decode("utf-16-be", errors="ignore").strip()
            if not name:
                # An empty slot says nothing about the ones after it.
                continue
            slots.setdefault(profile_index, (name, icon))
        return slots

    def _parse_profile_response(
        self,
        data: list[int],
    ) -> dict[int, str]:
        """Parse profile names sent by the machine."""
        return {
            pid: name
            for pid, (name, _) in self._parse_profile_slots(data).items()
        }

    async def power_on(self) -> None:
        """Turn the device on."""
        await self.send_command(BYTES_POWER)

    async def power_off(self) -> None:
        """Put the device into standby."""
        await self.send_command(BYTES_POWER_OFF)

    async def cup_light_on(self) -> None:
        """Turn the cup light on."""
        self.switches.cup_light = True
        await self.send_command(self._make_switch_command())

    async def cup_light_off(self) -> None:
        """Turn the cup light off."""
        self.switches.cup_light = False
        await self.send_command(self._make_switch_command())

    async def energy_save_on(self):
        """Enable energy save mode"""
        self.switches.energy_save = True
        await self.send_command(self._make_switch_command())

    async def energy_save_off(self):
        """Enable energy save mode"""
        self.switches.energy_save = False
        await self.send_command(self._make_switch_command())

    async def sound_alarm_on(self):
        """Enable sound alarm"""
        self.switches.sounds = True
        await self.send_command(self._make_switch_command())

    async def sound_alarm_off(self):
        """Disable sound alarm"""
        self.switches.sounds = False
        await self.send_command(self._make_switch_command())

    async def beverage_start(self, beverage: str) -> None:
        """Start beverage by name (recipe or legacy enum)."""
        if beverage == BEVERAGE_NONE:
            return
        # Try recipe map (dynamic from machine model)
        recipe = self._recipe_map.get(beverage)
        if recipe:
            rid = recipe['id']
            # Use hardcoded command if available for this recipe ID
            legacy = RECIPE_ID_TO_BEVERAGE.get(rid)
            if legacy and legacy in BEVERAGE_COMMANDS:
                _LOGGER.info(
                    "Starting %s (recipe %d) via legacy",
                    beverage, rid,
                )
                await self.send_command(BEVERAGE_COMMANDS[legacy].on)
            else:
                _LOGGER.info(
                    "Starting %s (recipe %d) via dynamic",
                    beverage, rid,
                )
                cmd = _build_start_command(
                    rid, recipe['coffee_qty'], recipe['milk_qty']
                )
                await self.send_command(cmd)
            self.cooking = beverage
            return
        _LOGGER.warning("Unknown beverage: %s", beverage)

    async def beverage_cancel(self) -> None:
        """Cancel beverage"""
        if self.cooking == BEVERAGE_NONE:
            return
        recipe = self._recipe_map.get(self.cooking)
        if recipe:
            await self.send_command(_build_stop_command(recipe['id']))
        else:
            _LOGGER.warning("Cannot cancel unknown beverage: %s", self.cooking)
        self.cooking = BEVERAGE_NONE

    async def debug(self):
        """Send command which causes status reply"""
        await self.send_command(DEBUG)

    async def get_device_name(self):
        """
        Get device name
        :return: device name
        """
        async with self._lock:
            try:
                await self._connect()
                try:
                    self.hostname = bytes(
                        await self._client.read_gatt_char(
                            uuid.UUID(NAME_CHARACTERISTIC)
                        )
                    ).decode('utf-8')
                except BleakError as error:
                    _LOGGER.debug(
                        'Could not read NAME_CHARACTERISTIC: %s', error
                    )
                    self.hostname = self.name or DEFAULT_DEVICE_NAME
                await self._client.write_gatt_char(
                    uuid.UUID(CONTROLL_CHARACTERISTIC), bytearray(DEBUG)
                )
                self.connected = True
            except BleakDBusError as error:
                self.connected = False
                _LOGGER.warning('BleakDBusError: %s', error)
            except BleakError as error:
                self.connected = False
                _LOGGER.log(
                    logging.DEBUG
                    if isinstance(error, DeviceNotVisible)
                    else logging.WARNING,
                    'BleakError: %s', error
                )
            except asyncio.exceptions.TimeoutError as error:
                self.connected = False
                _LOGGER.info('TimeoutError: %s at device connection', error)
            except asyncio.CancelledError:
                self.connected = False
                raise

        if self.connected and not self._profiles_loaded:
            command = BYTES_LOAD_PROFILES.copy()
            command[5] = self._n_profiles
            await self.send_command(command)
            # Default to first profile until the user switches
            if self.active_profile_id is None:
                self.active_profile_id = 1
            self._profiles_loaded = True
            await self.update_settings()

    async def set_time(self, dt: datetime) -> None:
        """Set device clock from provided datetime."""
        packet = BYTES_TIME_COMMAND.copy()
        packet[4] = dt.hour & 0xFF
        packet[5] = dt.minute & 0xFF
        await self.send_command(packet)

    def profile_name(self, profile_id: int | None) -> str | None:
        """Return the name for a profile id, or None if unknown."""
        if profile_id is None:
            return None
        return self._profiles.get(profile_id)

    def profile_id(self, name: str) -> int | None:
        """Return the id for a profile name, or None if unknown."""
        for pid, profile_name in self._profiles.items():
            if profile_name == name:
                return pid
        return None

    async def select_profile(self, profile_id) -> None:
        """select a profile."""
        _LOGGER.debug("Send select profile command id=%s", profile_id)
        message = [0x0D, 0x06, 0xA9, 0xF0, profile_id, 0xD7, 0xC0]
        await self.send_command(message)

    async def set_auto_power_off(self, power_off_interval) -> None:
        """Set auto power off time."""
        message = copy.deepcopy(BYTES_AUTOPOWEROFF_COMMAND)
        message[9] = power_off_interval
        self.parameters[PARAM_AUTO_POWER_OFF] = power_off_interval
        await self.send_command(message)

    async def set_water_hardness(self, hardness_level) -> None:
        """Set water hardness"""
        message = copy.deepcopy(BYTES_WATER_HARDNESS_COMMAND)
        message[9] = hardness_level
        self.parameters[PARAM_WATER_HARDNESS] = hardness_level
        await self.send_command(message)

    async def set_water_temperature(self, temperature_level) -> None:
        """Set water temperature"""
        message = copy.deepcopy(BYTES_WATER_TEMPERATURE_COMMAND)
        message[9] = temperature_level
        self.parameters[PARAM_WATER_TEMPERATURE] = temperature_level
        await self.send_command(message)

    async def common_command(self, command: str) -> None:
        """Send custom BLE command"""
        message = [int(x, 16) for x in command.split(' ')]
        await self.send_command(message)

    async def send_command(
        self, message, retries=3, reply_timeout=10
    ) -> bool:
        """Send a command and report whether a reply arrived.

        Correlation is only exact for statistics (0xA2), which are matched
        on the requested start address. Every other command still uses the
        original "first frame after the write wins" rule, so an unrelated
        monitor frame can satisfy the wait. The return value is therefore
        only meaningful for 0xA2; ``get_statistics`` is its sole consumer.
        Do not treat True as an acknowledgement for other commands without
        adding per-answer-id correlation first (see PR #255).

        ``reply_timeout`` is how long the reply is awaited, in seconds.

        A "busy" answer (0xE1) is not a reply: the command is resent after
        a short pause, within the same attempts as a failed write.
        """
        async with self._lock:
            message_to_send = copy.deepcopy(message)
            last_error = None
            for attempt in range(retries):
                written = 0
                try:
                    await self._connect()
                    crc = crc_hqx(bytearray(message_to_send[:-2]), 0x1D0F)
                    crc_bytes = crc.to_bytes(2, byteorder='big')
                    message_to_send[-2] = crc_bytes[0]
                    message_to_send[-1] = crc_bytes[1]
                    _LOGGER.debug(
                        'Send command: %s',
                        hexlify(bytearray(message_to_send), " ")
                    )

                    self._response_event = asyncio.Event()
                    self._busy_reply = False
                    if len(message_to_send) > 5 and message_to_send[2] == 0x83:
                        self._last_beverage_trigger = (
                            message_to_send[5] & 0x7F
                        )
                    if (
                        len(message_to_send) > 5
                        and message_to_send[2] == 0xA2
                    ):
                        self._expected_statistics_start = (
                            message_to_send[4] << 8
                        ) | message_to_send[5]
                    else:
                        self._expected_statistics_start = None

                    response_received = False
                    try:
                        # The machine ignores any write longer than 20 bytes
                        # (ATT MTU 23). Coffee Link splits longer frames into
                        # 20-byte writes and the machine reassembles them by
                        # the frame's length byte, so do the same.
                        data = bytearray(message_to_send)
                        step = MAX_WRITE_LENGTH
                        try:
                            for start in range(0, len(data), step):
                                written += 1
                                await self._client.write_gatt_char(
                                    CONTROLL_CHARACTERISTIC,
                                    data[start:start + step],
                                )
                        except BaseException as error:
                            if (len(data) > step
                                    and not isinstance(error, BleakError)):
                                # Stopped partway through a frame: drop the
                                # connection, or the machine would take the
                                # next command as the rest of this one.
                                # (BleakError disconnects below anyway.)
                                self.connected = False
                                await self._drop_client()
                            raise
                        try:
                            await asyncio.wait_for(
                                self._response_event.wait(),
                                timeout=reply_timeout,
                            )
                            response_received = True
                        except asyncio.TimeoutError:
                            # A statistics range the machine does not answer
                            # is routine; update_statistics reports a cycle
                            # without any reply
                            _LOGGER.log(
                                logging.DEBUG
                                if message_to_send[2] == 0xA2
                                else logging.WARNING,
                                'Timeout waiting for a reply to the %s '
                                'command: %s',
                                describe_command(message_to_send),
                                hexlify(bytearray(message_to_send), " ")
                            )
                    finally:
                        self._response_event = None
                        self._expected_statistics_start = None

                    if self._busy_reply:
                        # The machine is busy and has not taken the command,
                        # so resending is safe, as the app does. It uses
                        # one of the attempts.
                        self._busy_reply = False
                        last_error = 'the machine reported busy'
                        _LOGGER.debug(
                            'The machine is busy, resending the %s command '
                            '(attempt %d)',
                            describe_command(message_to_send),
                            attempt + 1,
                        )
                        await asyncio.sleep(BUSY_RETRY_DELAY)
                        continue

                    return response_received
                except BleakError as error:
                    self.connected = False
                    last_error = error
                    _LOGGER.log(
                        logging.DEBUG
                        if isinstance(error, DeviceNotVisible)
                        else logging.WARNING,
                        'BleakError: %s (attempt %d)',
                        error,
                        attempt + 1
                    )
                    await self._drop_client()
                    if written and _is_beverage_start(message_to_send):
                        # The machine may already have the whole frame, and a
                        # beverage start is not safe to repeat
                        _LOGGER.warning(
                            'Not retrying the %s command: a write failed '
                            'after sending began, so the machine may '
                            'already have it',
                            describe_command(message_to_send),
                        )
                        return False
                    await asyncio.sleep(2)

            _LOGGER.error(
                'Failed to send the %s command to %s (%s) after %d '
                'attempts: %s',
                describe_command(message_to_send),
                self.name or DEFAULT_DEVICE_NAME,
                self.mac,
                retries,
                last_error,
            )
            return False

    async def _drop_client(self) -> None:
        """Disconnect and forget the BLE client."""
        if self._client is not None:
            try:
                await asyncio.wait_for(
                    self._client.disconnect(),
                    timeout=5,
                )
            except Exception:  # noqa: BLE001
                pass
        self._client = None

    async def _parse_statistics(self, data: bytes) -> None:
        """Parse statistics response"""
        if len(data) < 12:
            return

        hex_data = hexlify(data, " ").decode('utf-8')
        _LOGGER.debug("Statistics Parser. Raw: %s", hex_data)

        # The first parameter ID is implicit from bytes 4-5
        pid = (data[4] << 8) | data[5]
        val = int.from_bytes(data[6:10], byteorder='big')
        self.statistics[pid] = val
        _LOGGER.debug(
            "Statistics Parser.Parsed (Implicit): ID %s = %s", pid, val
        )

        # Subsequent parameters are in the format [ID 2B] + [Value 4B]
        current_offset = 10

        # Check if there is at least one more [ID 2B] + [Val 4B] block before
        # CRC (last 2 bytes)
        while current_offset + 6 <= len(data) - 2:
            pid = (data[current_offset] << 8) | data[current_offset + 1]
            val = int.from_bytes(
                data[current_offset + 2:current_offset + 6],
                byteorder='big'
            )
            self.statistics[pid] = val
            _LOGGER.debug(
                "Statistics Parser.Parsed (Explicit): ID %s = %s", pid, val
            )
            current_offset += 6

        # Calculate combined values for total coffee
        if 3000 in self.statistics or 3077 in self.statistics:
            total = self.statistics.get(3000, 0) + self.statistics.get(3077, 0)
            self.statistics[-3077] = total

        # Calculate combined values for total coffee with milk
        if 3001 in self.statistics or 3003 in self.statistics:
            total = self.statistics.get(3001, 0) + self.statistics.get(3003, 0)
            self.statistics[-3003] = total

        # Convert water quantity to liters (divide by 2000).
        # Use float division to preserve precision.
        if 106 in self.statistics:
            water_ml = self.statistics.get(106, 0)
            self.statistics[10106] = round(water_ml / 2000.0, 2)

    async def update_statistics(self) -> None:
        """Update statistics with throttling."""
        # Prevent concurrent updates from multiple sensors
        if self._stats_lock.locked():
            return

        async with self._stats_lock:
            # A machine in standby does not answer most ranges and its
            # counters cannot change, so after one read (which is made
            # when none has been yet) wait until it is on again.
            if (
                self._monitor_received
                and not self.switches.is_on
                and self.statistics
            ):
                return

            current_time = time.monotonic()
            # Attempt statistics polling at most once every 60 seconds,
            # including failed attempts, to avoid repeated BLE retries.
            if current_time - self._last_stats_request < 60:
                return

            self._last_stats_request = current_time
            answered = 0
            for start_index, count in STATISTICS_RANGES:
                # A range that is not answered is skipped, not fatal
                if await self.get_statistics(start_index, count):
                    answered += 1
                await asyncio.sleep(0.3)

            if not answered:
                _LOGGER.warning(
                    'The machine answered none of the %d statistics '
                    'requests',
                    len(STATISTICS_RANGES),
                )

    async def get_statistics(self, start_index: int, count: int) -> bool:
        """Get statistics from the machine"""
        message = copy.deepcopy(BYTES_STATISTICS_COMMAND)
        message[4] = (start_index >> 8) & 0xFF
        message[5] = start_index & 0xFF
        message[6] = count

        return await self.send_command(
            message, reply_timeout=STATISTICS_REPLY_TIMEOUT
        )
