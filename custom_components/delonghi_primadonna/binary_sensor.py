"""Binary sensors for Delonghi Primadonna."""

from homeassistant.components.binary_sensor import (BinarySensorDeviceClass,
                                                    BinarySensorEntity)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .base_entity import DelonghiDeviceEntity
from .const import DOMAIN
from .device import DelongiPrimadonna
from .model import get_machine_model


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback
):
    """Register binary sensor entities for a config entry."""

    delongh_device: DelongiPrimadonna = hass.data[DOMAIN][entry.unique_id]
    model = get_machine_model(delongh_device.product_code)

    # Only machines whose catalog entry has the setting get its sensor
    setting_sensors = []
    if model and model.cup_warmer_settings:
        setting_sensors.append(
            DelongiPrimadonnaSettingSensor(
                delongh_device, hass, 'cup_warmer', 'cup_warmer',
                'mdi:coffee-maker-outline',
            )
        )
    if model and model.auto_start_settings:
        setting_sensors.append(
            DelongiPrimadonnaSettingSensor(
                delongh_device, hass, 'auto_start', 'auto_start',
                'mdi:timer-play-outline',
            )
        )

    async_add_entities(
        [
            DelongiPrimadonnaDescaleSensor(delongh_device, hass),
            DelongiPrimadonnaFilterSensor(delongh_device, hass),
            DelongiPrimadonnaEnabledSensor(delongh_device, hass),
            DelongiPrimadonnaDispensingSensor(delongh_device, hass),
            *setting_sensors,
            DelongiPrimadonnaPresenceSensor(
                delongh_device, hass, 'milk_carafe',
                'milk_carafe_present', 'mdi:cup-water',
            ),
            DelongiPrimadonnaPresenceSensor(
                delongh_device, hass, 'chocolate_container',
                'chocolate_container_present', 'mdi:chocolate',
            ),
        ]
    )
    return True


class DelongiPrimadonnaEnabledSensor(
    DelonghiDeviceEntity, BinarySensorEntity
):
    """Shows whether the machine is out of standby.

    Deliberately not a RestoreEntity: is_on reads the machine state, so
    there is nothing of its own to restore, and writing a remembered value
    back into the device made it claim a state no frame had reported.
    """

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = 'enabled'

    @property
    def icon(self) -> str:
        """Return the icon of the device."""
        if self.device.switches.is_on:
            return 'mdi:coffee-maker-check'
        if self.device.connected:
            return 'mdi:coffee-maker-check-outline'
        return 'mdi:coffee-maker-outline'

    @property
    def native_value(self):
        return self.device.switches.is_on

    @property
    def is_on(self) -> bool:
        return self.device.switches.is_on


class DelongiPrimadonnaDescaleSensor(
    DelonghiDeviceEntity, BinarySensorEntity, RestoreEntity
):
    """
    Shows if the device needs descaling
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = 'descaling'

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_is_on = last_state.state == 'on'

    @property
    def native_value(self):
        return self.device.service

    @property
    def is_on(self) -> bool:
        return bool((self.device.service >> 2) % 2)

    @property
    def icon(self):
        result = 'mdi:dishwasher'
        if self.is_on:
            result = 'mdi:dishwasher-alert'
        return result


class DelongiPrimadonnaFilterSensor(
    DelonghiDeviceEntity, BinarySensorEntity, RestoreEntity
):
    """
    Shows if the filter need to be changed
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = 'filter'

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_is_on = last_state.state == 'on'

    @property
    def native_value(self):
        return self.device.service

    @property
    def is_on(self) -> bool:
        return bool((self.device.service >> 3) % 2)

    @property
    def icon(self):
        result = 'mdi:filter'
        if self.is_on:
            result = 'mdi:filter-off'
        return result


class DelongiPrimadonnaDispensingSensor(
    DelonghiDeviceEntity, BinarySensorEntity
):
    """On while the machine is dispensing a beverage."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_translation_key = 'dispensing'
    _attr_icon = 'mdi:coffee-to-go'

    @property
    def is_on(self) -> bool:
        """Return True while a beverage is being dispensed."""
        return self.device.is_dispensing

    @property
    def extra_state_attributes(self) -> dict:
        """Expose the dispensing progress percentage."""
        return {'percentage': self.device.dispensing_percentage}


class DelongiPrimadonnaPresenceSensor(
    DelonghiDeviceEntity, BinarySensorEntity
):
    """Presence of an optional accessory, read from the switch bits.

    Not every machine has a milk carafe or a chocolate container, and a
    machine without one keeps the bit clear, so these are disabled by
    default. The value is unknown until a 0x75 frame arrives: v1 (0x70)
    frames carry no switches.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        device: DelongiPrimadonna,
        hass: HomeAssistant,
        translation_key: str,
        device_attribute: str,
        icon: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, hass)
        # The default unique id is built from the class name, which both
        # instances share.
        self._attr_unique_id = f'{device.mac}_{translation_key}'
        self._attr_translation_key = translation_key
        self._attr_icon = icon
        self._device_attribute = device_attribute

    @property
    def is_on(self) -> bool | None:
        """Return True while the accessory is in place."""
        return getattr(self.device, self._device_attribute)


class DelongiPrimadonnaSettingSensor(
    DelonghiDeviceEntity, BinarySensorEntity
):
    """Read-only view of a bit of the settings parameter (0x3f).

    Only created for machines whose catalog entry declares the setting.
    The value is unknown until the parameter has been read.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        device: DelongiPrimadonna,
        hass: HomeAssistant,
        translation_key: str,
        switch_attribute: str,
        icon: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, hass)
        self._attr_unique_id = f'{device.mac}_{translation_key}'
        self._attr_translation_key = translation_key
        self._attr_icon = icon
        self._switch_attribute = switch_attribute

    async def async_update(self) -> None:
        """Refresh the settings parameter from the device."""
        if self.device.connected:
            self.device.schedule_switches_update()

    @property
    def is_on(self) -> bool | None:
        """Return the state read back from the device."""
        return getattr(self.device.switches, self._switch_attribute)
