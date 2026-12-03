"""Czujniki: strefa, tryb magazynu, docelowy SOC, najbliższe zmiany."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import CONF_METER_WINTER_TIME, CONF_SOC_ENTITY
from .coordinator import G13Coordinator
from .entity import G13Entity
from .planner import Mode
from .zones import Zone, day_schedule


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator: G13Coordinator = entry.runtime_data
    async_add_entities(
        [
            ZoneSensor(coordinator),
            BatterySocSensor(coordinator),
            ModeSensor(coordinator),
            TargetSocSensor(coordinator),
            NeedSensor(coordinator),
            NextChangeSensor(coordinator),
            NextCheapSensor(coordinator),
            ExpensiveLoadSensor(coordinator),
            RcePriceSensor(coordinator),
        ]
    )


class ZoneSensor(G13Entity, SensorEntity):
    """Aktualna strefa taryfy."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [zone.value for zone in Zone]
    _attr_icon = "mdi:clock-time-four-outline"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "zone")

    @property
    def native_value(self) -> str:
        return self.coordinator.data.zone.value

    @property
    def extra_state_attributes(self) -> dict:
        winter = bool(self.coordinator.conf.get(CONF_METER_WINTER_TIME, False))
        return {
            "plan_dnia": day_schedule(dt_util.now(), winter),
            "nastepna_zmiana": self.coordinator.data.next_change.isoformat(),
        }


class ModeSensor(G13Entity, SensorEntity):
    """Tryb pracy magazynu wyznaczony przez planer."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [mode.value for mode in Mode]
    _attr_icon = "mdi:home-battery"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "mode")

    @property
    def native_value(self) -> str:
        return self.coordinator.data.mode.value

    @property
    def extra_state_attributes(self) -> dict:
        plan = self.coordinator.data
        return {
            "opis": plan.reason,
            "docelowy_soc": plan.floor_soc,
            "ladowanie_z_sieci": plan.grid_charge,
            "sprzedaz": plan.selling,
            "potrzeba_kwh": plan.need_kwh,
            "prognoza_pv_kwh": plan.pv_kwh,
            "sterowanie_wlaczone": bool(self.coordinator.settings.get("enabled")),
            "zuzycie_z_historii": plan.load_from_history,
            "planowana_sprzedaz": [
                dt_util.as_local(slot).strftime("%H:%M") for slot in plan.sell_slots
            ],
            "uwagi": self.coordinator.problems,
        }


class TargetSocSensor(G13Entity, SensorEntity):
    """Poziom SOC wpisywany do programów falownika."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:battery-sync"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "target_soc")

    @property
    def native_value(self) -> int:
        return self.coordinator.data.floor_soc


class NeedSensor(G13Entity, SensorEntity):
    """Energia, którą magazyn musi pokryć do następnej taniej strefy."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "need")

    @property
    def native_value(self) -> float:
        return self.coordinator.data.need_kwh


class NextChangeSensor(G13Entity, SensorEntity):
    """Kiedy zmieni się strefa."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "next_change")

    @property
    def native_value(self) -> datetime:
        return self.coordinator.data.next_change


class NextCheapSensor(G13Entity, SensorEntity):
    """Kiedy zacznie się następna strefa zalecanego poboru."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "next_cheap")

    @property
    def native_value(self) -> datetime:
        return self.coordinator.data.next_cheap_start


class BatterySocSensor(G13Entity, SensorEntity):
    """Aktualny poziom naładowania magazynu (kopia wskazanej encji, odświeżana na bieżąco)."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "battery_soc")
        self._source: str | None = coordinator.conf.get(CONF_SOC_ENTITY)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._source:

            @callback
            def _changed(_event: Event) -> None:
                self.async_write_ha_state()

            self.async_on_remove(
                async_track_state_change_event(self.hass, [self._source], _changed)
            )

    @property
    def native_value(self) -> float | None:
        state = self.hass.states.get(self._source) if self._source else None
        if state is None:
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    @property
    def extra_state_attributes(self) -> dict:
        return {"zrodlo": self._source}


class ExpensiveLoadSensor(G13Entity, SensorEntity):
    """Prognozowane zużycie domu w drogich godzinach do następnej taniej strefy."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:home-clock"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "expensive_load")

    @property
    def native_value(self) -> float:
        return self.coordinator.data.expensive_load_kwh

    @property
    def extra_state_attributes(self) -> dict:
        model = self.coordinator.load_model
        attrs = {
            "zrodlo": "historia" if self.coordinator.data.load_from_history else "stale_zuzycie_dobowe"
        }
        if model is not None:
            attrs.update(model.summary())
        return attrs


class RcePriceSensor(G13Entity, SensorEntity):
    """Bieżąca cena RCE (z PSE albo ze wskazanego czujnika)."""

    _attr_native_unit_of_measurement = "zł/kWh"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_icon = "mdi:cash-multiple"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "rce_price")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.rce_price

    @property
    def extra_state_attributes(self) -> dict:
        today = dt_util.now().date()
        by_day: dict[str, list[float]] = {"dzis": [], "jutro": []}
        for start, price in self.coordinator.prices:
            local = dt_util.as_local(start)
            if local.date() == today:
                by_day["dzis"].append(price)
            elif local.date() > today:
                by_day["jutro"].append(price)
        attrs: dict = {
            "planowana_sprzedaz": [
                dt_util.as_local(slot).strftime("%H:%M")
                for slot in self.coordinator.data.sell_slots
            ]
        }
        for name, values in by_day.items():
            if values:
                attrs[f"max_{name}"] = round(max(values), 3)
                attrs[f"min_{name}"] = round(min(values), 3)
        return attrs
