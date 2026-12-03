"""Czujniki binarne: tani prąd / drogi prąd – do własnych automatyzacji."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import G13Coordinator
from .entity import G13Entity
from .zones import Zone


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator: G13Coordinator = entry.runtime_data
    async_add_entities(
        [
            ZoneBinarySensor(coordinator, "cheap", Zone.POBOR, "mdi:cash-check"),
            ZoneBinarySensor(coordinator, "expensive", Zone.OGRANICZANIE, "mdi:cash-remove"),
        ]
    )


class ZoneBinarySensor(G13Entity, BinarySensorEntity):
    """Włączony, gdy trwa wskazana strefa."""

    def __init__(self, coordinator: G13Coordinator, key: str, zone: Zone, icon: str) -> None:
        super().__init__(coordinator, key)
        self._zone = zone
        self._attr_icon = icon

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.zone == self._zone
