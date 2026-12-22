"""Select entities for Delonghi Primadonna."""

import logging
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .base_entity import DelonghiDeviceEntity
from .const import (BEVERAGE_NONE, DOMAIN, PARAM_AUTO_POWER_OFF,
                    PARAM_WATER_HARDNESS, PARAM_WATER_TEMPERATURE,
                    POWER_OFF_OPTIONS)
from .device import BeverageEntityFeature, DelongiPrimadonna

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback
):
    """Set up select entities for a config entry."""

    delongh_device: DelongiPrimadonna = hass.data[DOMAIN][entry.unique_id]
    async_add_entities(
        [
            BeverageSelect(delongh_device, hass),
            EnergySaveModeSelect(delongh_device, hass),
            ProfileSelect(delongh_device, hass),
            WaterHardnessSelect(delongh_device, hass),
            WaterTemperatureSelect(delongh_device, hass)
        ]
    )
    return True


class SettingsBackedSelect:
    """Select whose value is a device parameter that can be read back.

    The option shown is the one the machine last reported (or the one
    just written), so a change made on the machine itself reaches Home
    Assistant. Until a value is known it falls back to the restored state.
    """

    _param_id: int

    async def async_update(self) -> None:
        """Refresh the settings parameters from the device."""
        if self.device.connected:
            self.device.schedule_settings_update()

    def _option_for(self, value: int) -> str | None:
        """Return the option for a parameter value, None if unknown."""
        options = self._attr_options
        return options[value] if 0 <= value < len(options) else None

    @property
    def current_option(self) -> str | None:
        """Return the option read from the device, else the last known."""
        value = self.device.parameters.get(self._param_id)
        if value is not None:
            option = self._option_for(value)
            if option is not None:
                return option
        return self._attr_current_option


class ProfileSelect(DelonghiDeviceEntity, SelectEntity, RestoreEntity):
    """Implementation for profile selection."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = 'profile'
    _attr_icon = 'mdi:account'

    def __init__(self, delongh_device: DelongiPrimadonna, hass: HomeAssistant):
        super().__init__(delongh_device, hass)
        self._attr_current_option = delongh_device.profiles[0]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_current_option = last_state.state

    @property
    def options(self) -> list[str]:
        """Return a set of selectable options."""
        return self.device.profiles

    @property
    def current_option(self) -> str | None:
        """Return the currently active profile from the device."""
        pid = self.device.active_profile_id
        if pid is not None:
            name = self.device.profile_name(pid)
            if name is not None:
                return name
        return self._attr_current_option

    @property
    def entity_category(self, **kwargs: Any) -> None:
        """Return the category of the entity."""
        return EntityCategory.CONFIG

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        profile_id = self.device.profile_id(option)
        _LOGGER.debug("Select profile '%s' id=%s", option, profile_id)
        self.hass.async_create_task(self.device.select_profile(profile_id))
        self._attr_current_option = option


class BeverageSelect(DelonghiDeviceEntity, SelectEntity, RestoreEntity):
    """Beverage start implementation by the select"""

    _attr_current_option = BEVERAGE_NONE
    _attr_translation_key = 'make_beverage'
    _attr_icon = 'mdi:coffee'
    _attr_supported_features: BeverageEntityFeature \
        = BeverageEntityFeature.MAKE_BEVERAGE

    @property
    def options(self) -> list[str]:
        """Return available beverages from machine model."""
        return self.device.available_beverages

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            if last_state.state in self.device.available_beverages:
                self._attr_current_option = last_state.state

    async def async_select_option(self, option: str) -> None:
        """Select beverage action"""
        self.hass.async_create_task(self.device.beverage_start(option))


class EnergySaveModeSelect(
    SettingsBackedSelect, DelonghiDeviceEntity, SelectEntity, RestoreEntity
):
    """Energy save mode management"""

    _attr_options = list(POWER_OFF_OPTIONS.keys())
    _attr_current_option = list(POWER_OFF_OPTIONS.keys())[3]
    _attr_translation_key = 'energy_save_mode'
    _param_id = PARAM_AUTO_POWER_OFF
    _attr_icon = 'mdi:power-plug-off'

    @property
    def entity_category(self, **kwargs: Any) -> None:
        """Return the category of the entity."""
        return EntityCategory.CONFIG

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_current_option = last_state.state

    async def async_select_option(self, option: str) -> None:
        """Select energy save mode action"""
        power_off_interval = POWER_OFF_OPTIONS.get(option)
        self.hass.async_create_task(
            self.device.set_auto_power_off(power_off_interval)
        )
        self._attr_current_option = option


class WaterHardnessSelect(
    SettingsBackedSelect, DelonghiDeviceEntity, SelectEntity, RestoreEntity
):
    """Water hardness management"""

    _attr_options = ['Soft', 'Medium', 'Hard', 'Very Hard']
    _attr_current_option = 'Soft'
    _attr_translation_key = 'water_hardness'
    _param_id = PARAM_WATER_HARDNESS
    _attr_icon = 'mdi:water'

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_current_option = last_state.state

    @property
    def entity_category(self, **kwargs: Any) -> None:
        """Return the category of the entity."""
        return EntityCategory.CONFIG

    async def async_select_option(self, option: str) -> None:
        """Select water hardness action"""
        water_hardness = self._attr_options.index(option)
        self.hass.async_create_task(
            self.device.set_water_hardness(water_hardness)
        )
        self._attr_current_option = option


class WaterTemperatureSelect(
    SettingsBackedSelect, DelonghiDeviceEntity, SelectEntity, RestoreEntity
):
    """Water temperature management"""

    _attr_options = ['Low', 'Medium', 'High', 'Highest']
    _attr_current_option = 'Low'
    _attr_translation_key = 'water_temperature'
    _param_id = PARAM_WATER_TEMPERATURE
    _attr_icon = 'mdi:thermometer'
    _attr_supported_features: BeverageEntityFeature = BeverageEntityFeature(1)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_current_option = last_state.state

    @property
    def entity_category(self, **kwargs: Any) -> None:
        """Return the category of the entity."""
        return EntityCategory.CONFIG

    async def async_select_option(self, option: str) -> None:
        """Select water temperature action"""
        water_temperature = self._attr_options.index(option)
        self.hass.async_create_task(
            self.device.set_water_temperature(water_temperature)
        )
        self._attr_current_option = option
