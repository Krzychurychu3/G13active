"""Sterowanie falownikiem Deye / Sunsynk przez integrację Solarman.

Falownik ma sześć programów „Time of Use". Zamiast przestawiać ich godziny,
integracja wpisuje do wszystkich sześciu ten sam docelowy SOC i ten sam tryb
ładowania – niezależnie od tego, który program jest akurat aktywny, falownik
zachowuje się tak samo:

* SOC = X, ładowanie „Grid"      -> ładuj z sieci do X %, potem trzymaj
* SOC = 100, ładowanie wyłączone -> nie rozładowuj magazynu (dom z sieci)
* SOC = X, ładowanie wyłączone   -> zasilaj dom z magazynu do X %
* tryb pracy „Selling First"     -> oddawaj energię z magazynu do sieci do X %

Zapis następuje tylko wtedy, gdy wartość w falowniku jest inna niż potrzebna.
"""

from __future__ import annotations

import asyncio
import logging

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DEYE_PROGRAMS, DEYE_SELLING_MODE

_LOGGER = logging.getLogger(__name__)

_UNAVAILABLE = ("unavailable", "unknown")
_WRITE_PAUSE = 0.4


def deye_entities(prefix: str) -> dict[str, str]:
    """Nazwy encji falownika dla podanego przedrostka."""
    entities = {
        "grid_charging": f"switch.{prefix}_battery_grid_charging",
        "work_mode": f"select.{prefix}_work_mode",
        "time_of_use": f"select.{prefix}_time_of_use",
    }
    for number in DEYE_PROGRAMS:
        entities[f"soc_{number}"] = f"number.{prefix}_program_{number}_soc"
        entities[f"charging_{number}"] = f"select.{prefix}_program_{number}_charging"
    return entities


def missing_deye_entities(hass: HomeAssistant, prefix: str) -> list[str]:
    """Wymagane encje, których nie ma w Home Assistant."""
    entities = deye_entities(prefix)
    required = [entities["grid_charging"]]
    for number in DEYE_PROGRAMS:
        required.append(entities[f"soc_{number}"])
        required.append(entities[f"charging_{number}"])
    return [entity_id for entity_id in required if hass.states.get(entity_id) is None]


class DeyeSolarmanController:
    """Zapisuje ustawienia magazynu do falownika."""

    def __init__(self, hass: HomeAssistant, prefix: str) -> None:
        self.hass = hass
        self.entities = deye_entities(prefix)
        self.problems: list[str] = []
        self.previous_work_mode: str | None = None

    async def async_apply(self, floor_soc: int, grid_charge: bool, selling: bool) -> None:
        """Ustaw falownik zgodnie z planem."""
        self.problems = []
        tou = self.hass.states.get(self.entities["time_of_use"])
        if tou is not None and tou.state.lower() in ("disabled", "off"):
            self.problems.append(
                "Funkcja Time of Use w falowniku jest wyłączona – programy nie zadziałają."
            )

        for number in DEYE_PROGRAMS:
            await self._set_number(self.entities[f"soc_{number}"], floor_soc)
            await self._set_charging(self.entities[f"charging_{number}"], grid_charge)

        if grid_charge:
            await self._turn_on(self.entities["grid_charging"])

        await self._set_selling(selling)

        if self.problems:
            _LOGGER.warning("Enea G13active: %s", "; ".join(self.problems))

    async def _call(self, domain: str, service: str, data: dict) -> bool:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            self.problems.append(f"{data.get('entity_id')}: {err}")
            return False
        await asyncio.sleep(_WRITE_PAUSE)
        return True

    async def _set_number(self, entity_id: str, value: float) -> None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in _UNAVAILABLE:
            self.problems.append(f"{entity_id}: encja niedostępna")
            return
        low = state.attributes.get("min")
        high = state.attributes.get("max")
        if low is not None:
            value = max(value, float(low))
        if high is not None:
            value = min(value, float(high))
        try:
            if abs(float(state.state) - value) < 0.5:
                return
        except ValueError:
            pass
        await self._call("number", "set_value", {"entity_id": entity_id, "value": value})

    async def _set_select(self, entity_id: str, option: str) -> None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in _UNAVAILABLE:
            self.problems.append(f"{entity_id}: encja niedostępna")
            return
        if state.state == option:
            return
        await self._call("select", "select_option", {"entity_id": entity_id, "option": option})

    async def _set_charging(self, entity_id: str, grid_charge: bool) -> None:
        state = self.hass.states.get(entity_id)
        if state is None:
            self.problems.append(f"{entity_id}: brak encji")
            return
        options = [str(option) for option in state.attributes.get("options", [])]
        wanted = "Grid" if grid_charge else "Disabled"
        if wanted not in options:
            needle = "grid" if grid_charge else "disab"
            wanted = next(
                (option for option in options if needle in option.lower()), wanted
            )
        await self._set_select(entity_id, wanted)

    async def _turn_on(self, entity_id: str) -> None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in _UNAVAILABLE:
            self.problems.append(f"{entity_id}: encja niedostępna")
            return
        if state.state != "on":
            await self._call("switch", "turn_on", {"entity_id": entity_id})

    async def _set_selling(self, selling: bool) -> None:
        entity_id = self.entities["work_mode"]
        state = self.hass.states.get(entity_id)
        if state is None or state.state in _UNAVAILABLE:
            if selling:
                self.problems.append(f"{entity_id}: brak encji – sprzedaż niemożliwa")
            return
        if selling:
            if state.state != DEYE_SELLING_MODE:
                options = state.attributes.get("options", [])
                if DEYE_SELLING_MODE not in options:
                    self.problems.append(
                        f"{entity_id}: brak trybu „{DEYE_SELLING_MODE}” – sprzedaż niemożliwa"
                    )
                    return
                self.previous_work_mode = state.state
                await self._set_select(entity_id, DEYE_SELLING_MODE)
        elif self.previous_work_mode is not None:
            previous, self.previous_work_mode = self.previous_work_mode, None
            if state.state == DEYE_SELLING_MODE:
                await self._set_select(entity_id, previous)
