"""Liczby: zużycie dobowe, korekta prognozy, minimalny SOC, minimalna cena sprzedaży."""

from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DEFAULT_SETTINGS,
    OLD_DEFAULTS,
    SET_DAILY_LOAD,
    SET_EFFICIENCY,
    SET_FORECAST_FACTOR,
    SET_GRID_CHARGE_POWER,
    SET_LOAD_MARGIN,
    SET_MIN_SOC,
    SET_PRICE_CHEAP,
    SET_PRICE_EXPENSIVE,
    SET_PRICE_NEUTRAL,
    SET_RCEM,
    SET_SELL_FACTOR,
    SET_SELL_POWER,
    SET_SELL_PRICE,
)
from .coordinator import G13Coordinator
from .entity import G13Entity

# klucz, min, max, krok, jednostka, ikona
NUMBERS = (
    (SET_DAILY_LOAD, 1, 150, 0.5, UnitOfEnergy.KILO_WATT_HOUR, "mdi:home-lightning-bolt"),
    (SET_FORECAST_FACTOR, 10, 120, 5, PERCENTAGE, "mdi:weather-partly-cloudy"),
    (SET_MIN_SOC, 5, 60, 1, PERCENTAGE, "mdi:battery-low"),
    (SET_SELL_PRICE, 0, 5, 0.05, "zł/kWh", "mdi:cash-plus"),
    (SET_LOAD_MARGIN, 0, 50, 1, PERCENTAGE, "mdi:shield-plus-outline"),
    (SET_SELL_POWER, 0.5, 30, 0.5, UnitOfPower.KILO_WATT, "mdi:transmission-tower-export"),
    (SET_GRID_CHARGE_POWER, 0.5, 30, 0.5, UnitOfPower.KILO_WATT, "mdi:transmission-tower-import"),
    (SET_PRICE_CHEAP, 0, 5, 0.001, "zł/kWh", "mdi:cash-check"),
    (SET_PRICE_NEUTRAL, 0, 5, 0.001, "zł/kWh", "mdi:cash"),
    (SET_PRICE_EXPENSIVE, 0, 5, 0.001, "zł/kWh", "mdi:cash-remove"),
    (SET_SELL_FACTOR, 0, 150, 1, PERCENTAGE, "mdi:percent"),
    (SET_RCEM, 0, 5, 0.001, "zł/kWh", "mdi:calendar-month"),
    (SET_EFFICIENCY, 60, 100, 1, PERCENTAGE, "mdi:battery-heart-variant"),
)


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator: G13Coordinator = entry.runtime_data
    async_add_entities(SettingNumber(coordinator, *spec) for spec in NUMBERS)


class SettingNumber(G13Entity, RestoreNumber):
    """Liczbowe ustawienie planera; wartość przetrwa restart."""

    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, key, low, high, step, unit, icon) -> None:
        super().__init__(coordinator, key)
        self._key = key
        self._attr_native_min_value = low
        self._attr_native_max_value = high
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = unit
        self._attr_icon = icon

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            value = float(last.native_value)
            if (
                self.coordinator.migrate_old_defaults
                and self._key in OLD_DEFAULTS
                and abs(value - OLD_DEFAULTS[self._key]) < 1e-6
            ):
                # stara wartość przykładowa -> stawka z taryfy
                value = float(DEFAULT_SETTINGS[self._key])
            self.coordinator.settings[self._key] = value
        else:
            self.coordinator.settings[self._key] = DEFAULT_SETTINGS[self._key]
        await self.coordinator.async_request_refresh()

    @property
    def native_value(self) -> float:
        return float(self.coordinator.settings[self._key])

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_setting(self._key, float(value))
        self.async_write_ha_state()
