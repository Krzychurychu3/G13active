"""Przełączniki: sterowanie automatyczne, sprzedaż, użycie magazynu w pozostałych godzinach."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DEFAULT_SETTINGS, SET_ENABLED, SET_SELL, SET_USE_NEUTRAL
from .coordinator import G13Coordinator
from .entity import G13Entity

SWITCHES = (
    (SET_ENABLED, "mdi:robot"),
    (SET_SELL, "mdi:transmission-tower-export"),
    (SET_USE_NEUTRAL, "mdi:battery-clock"),
)


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator: G13Coordinator = entry.runtime_data
    async_add_entities(SettingSwitch(coordinator, key, icon) for key, icon in SWITCHES)


class SettingSwitch(G13Entity, SwitchEntity, RestoreEntity):
    """Przełącznik ustawienia; stan przetrwa restart."""

    def __init__(self, coordinator: G13Coordinator, key: str, icon: str) -> None:
        super().__init__(coordinator, key)
        self._key = key
        self._attr_icon = icon

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self.coordinator.settings[self._key] = last.state == "on"
        else:
            self.coordinator.settings[self._key] = DEFAULT_SETTINGS[self._key]
        await self.coordinator.async_request_refresh()

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.settings[self._key])

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_set_setting(self._key, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_set_setting(self._key, False)
        self.async_write_ha_state()
