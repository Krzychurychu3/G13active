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
from .tariff import VALID_UNTIL, breakdown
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
            NextZoneSensor(coordinator),
            SourceSensor(coordinator),
            MoneySensor(coordinator, "plan_cost", "plan_cost", "mdi:cash-clock"),
            MoneySensor(coordinator, "savings", "savings", "mdi:piggy-bank-outline"),
            *(PlanEnergySensor(coordinator, *spec) for spec in PLAN_ENERGY_SENSORS),
            PreviousZoneUsageSensor(coordinator),
            CurrentZoneUsageSensor(coordinator),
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
            "cena_zakupu_z_taryfy": breakdown(self.coordinator.data.zone),
            "taryfa_wazna_do": VALID_UNTIL.isoformat(),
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
            "zalecane_zrodlo": plan.source,
            "ceny_szacowane": plan.prices_estimated,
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


class NextZoneSensor(G13Entity, SensorEntity):
    """Strefa, która zacznie się po bieżącej."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [zone.value for zone in Zone]
    _attr_icon = "mdi:clock-fast"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "next_zone")

    @property
    def native_value(self) -> str | None:
        zone = self.coordinator.data.next_zone
        return zone.value if zone else None

    @property
    def extra_state_attributes(self) -> dict:
        plan = self.coordinator.data
        return {
            "od": plan.next_change.isoformat(),
            "do": plan.next_zone_end.isoformat() if plan.next_zone_end else None,
        }


# klucz, pole planu, ikona
PLAN_ENERGY_SENSORS = (
    ("current_zone_rest_load", "current_zone_rest_load_kwh", "mdi:home-lightning-bolt-outline"),
    ("next_zone_load", "next_zone_load_kwh", "mdi:home-clock-outline"),
    ("next_zone_pv", "next_zone_pv_kwh", "mdi:solar-power-variant-outline"),
)


class PlanEnergySensor(G13Entity, SensorEntity):
    """Prognoza energii (zużycie lub produkcja PV) dla bloku strefy."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: G13Coordinator, key: str, field: str, icon: str) -> None:
        super().__init__(coordinator, key)
        self._field = field
        self._attr_icon = icon

    @property
    def native_value(self) -> float:
        return getattr(self.coordinator.data, self._field)

    @property
    def extra_state_attributes(self) -> dict:
        plan = self.coordinator.data
        if self._field == "current_zone_rest_load_kwh":
            return {"strefa": plan.zone.value, "do": plan.next_change.isoformat()}
        return {
            "strefa": plan.next_zone.value if plan.next_zone else None,
            "od": plan.next_change.isoformat(),
            "do": plan.next_zone_end.isoformat() if plan.next_zone_end else None,
        }


class _ZoneUsageSensor(G13Entity, SensorEntity):
    """Rzeczywiste zużycie z licznika domu w bloku strefy."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1


class PreviousZoneUsageSensor(_ZoneUsageSensor):
    """Zużycie w poprzedniej strefie."""

    _attr_icon = "mdi:history"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "previous_zone_usage")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.zone_usage.get("previous_kwh")

    @property
    def extra_state_attributes(self) -> dict:
        usage = self.coordinator.zone_usage
        if not usage:
            return {"uwaga": "Wskaż licznik zużycia domu w ustawieniach integracji."}
        return {
            "strefa": usage["previous_zone"].value,
            "od": usage["previous_start"].isoformat(),
            "do": usage["previous_end"].isoformat(),
        }


class CurrentZoneUsageSensor(_ZoneUsageSensor):
    """Zużycie od początku bieżącej strefy."""

    _attr_icon = "mdi:counter"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "current_zone_usage")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.zone_usage.get("current_kwh")

    @property
    def extra_state_attributes(self) -> dict:
        usage = self.coordinator.zone_usage
        if not usage:
            return {"uwaga": "Wskaż licznik zużycia domu w ustawieniach integracji."}
        return {
            "strefa": self.coordinator.data.zone.value,
            "od": usage["current_start"].isoformat(),
        }


class SourceSensor(G13Entity, SensorEntity):
    """Z czego teraz najtaniej zasilać dom: sieć, PV czy magazyn."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["siec", "pv", "magazyn"]
    _attr_icon = "mdi:source-branch"

    def __init__(self, coordinator: G13Coordinator) -> None:
        super().__init__(coordinator, "source")

    @property
    def native_value(self) -> str:
        return self.coordinator.data.source

    @property
    def extra_state_attributes(self) -> dict:
        plan = self.coordinator.data
        return {"opis": plan.reason, "plan_godzinowy": list(plan.schedule)}


class MoneySensor(G13Entity, SensorEntity):
    """Koszt planu albo oszczędność względem pracy bez magazynu (horyzont ok. 36 h)."""

    _attr_native_unit_of_measurement = "zł"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: G13Coordinator, key: str, field: str, icon: str) -> None:
        super().__init__(coordinator, key)
        self._field = field
        self._attr_icon = icon

    @property
    def native_value(self) -> float:
        return getattr(self.coordinator.data, self._field)
