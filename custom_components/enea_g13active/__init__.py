"""Enea G13active – zarządca magazynu energii i poboru."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import G13Coordinator

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

type G13ConfigEntry = ConfigEntry[G13Coordinator]


async def async_setup_entry(hass: HomeAssistant, entry: G13ConfigEntry) -> bool:
    """Uruchom integrację."""
    coordinator = G13Coordinator(hass, entry)
    await coordinator.async_start()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: G13ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: G13ConfigEntry) -> bool:
    """Wyłącz integrację."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
