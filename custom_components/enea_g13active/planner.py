"""Planowanie pracy magazynu energii pod taryfę G13active.

Moduł nie zależy od Home Assistant – da się go testować osobno.

Zasada działania:
* strefa zalecanego poboru (najtańsza): dom bierze prąd z sieci, magazyn nie
  jest rozładowywany, a jeśli prognoza PV nie pokryje potrzeb do następnej
  taniej strefy – magazyn jest doładowywany z sieci do wyliczonego poziomu;
* strefa zalecanego ograniczania (najdroższa): dom zasilany z magazynu;
* pozostałe godziny: magazyn zasila dom tylko tą energią, która nie będzie
  potrzebna w nadchodzących drogich godzinach;
* sprzedaż z magazynu (opcjonalnie): gdy cena RCE jest wysoka, do sieci idzie
  nadwyżka ponad to, co potrzebne do następnej taniej strefy.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
import math

from .zones import Zone, next_change, next_start_of, zone_at

SunTimes = Callable[[date], "tuple[datetime, datetime] | None"]
Forecast = Callable[[date], "float | None"]


class Mode(StrEnum):
    """Tryb pracy magazynu."""

    GRID_CHARGE = "ladowanie_z_sieci"
    HOLD = "podtrzymanie"
    HOME = "zasilanie_domu"
    SELL = "sprzedaz"


@dataclass(slots=True)
class PlanInput:
    """Dane wejściowe planera."""

    now: datetime
    soc: float | None
    capacity_kwh: float
    min_soc: float
    daily_load_kwh: float
    forecast_factor: float
    forecast: Forecast
    sun_times: SunTimes
    use_battery_in_neutral: bool = True
    sell_enabled: bool = False
    rce_price: float | None = None
    sell_min_price: float = 0.8
    meter_on_winter_time: bool = False


@dataclass(slots=True)
class Plan:
    """Wynik planowania."""

    zone: Zone
    mode: Mode
    floor_soc: int
    grid_charge: bool
    selling: bool
    need_kwh: float
    pv_kwh: float
    next_change: datetime
    next_cheap_start: datetime
    forecast_missing: bool
    reason: str

    def as_dict(self) -> dict:
        data = asdict(self)
        data["zone"] = self.zone.value
        data["mode"] = self.mode.value
        return data


def _next_hour(when: datetime) -> datetime:
    return when.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def _ceil5(value: float) -> int:
    return int(math.ceil(value / 5.0 - 1e-9) * 5)


def _sun_fraction(start: datetime, end: datetime, sun: tuple[datetime, datetime]) -> float:
    """Jaka część dziennej produkcji PV przypada na przedział [start, end).

    Przyjęty kształt produkcji: połówka sinusoidy od wschodu do zachodu słońca.
    """
    rise, sunset = sun
    span = (sunset - rise).total_seconds()
    if span <= 0:
        return 0.0

    def cumulative(moment: datetime) -> float:
        x = (moment - rise).total_seconds() / span
        x = min(max(x, 0.0), 1.0)
        return (1 - math.cos(math.pi * x)) / 2

    return max(cumulative(end) - cumulative(start), 0.0)


class _Energy:
    """Pomocnik: produkcja PV i zużycie w przedziałach czasu."""

    def __init__(self, data: PlanInput) -> None:
        self._data = data
        self.load_kw = max(data.daily_load_kwh, 0.0) / 24.0
        self.missing = False
        self.pv_total = 0.0

    def pv(self, start: datetime, end: datetime) -> float:
        """Prognozowana produkcja PV (po korekcie) w przedziale [start, end)."""
        total = 0.0
        day = start.date()
        while day <= end.date():
            sun = self._data.sun_times(day)
            if sun is not None:
                fraction = _sun_fraction(start, end, sun)
                if fraction > 0:
                    value = self._data.forecast(day)
                    if value is None:
                        self.missing = True
                    else:
                        total += max(value, 0.0) * fraction
            day += timedelta(days=1)
        return total * self._data.forecast_factor

    def steps(self, start: datetime, end: datetime):
        """Kolejne kroki godzinowe: (początek, godziny, strefa, pv, zużycie)."""
        cursor = start
        while cursor < end:
            step_end = min(_next_hour(cursor), end)
            hours = (step_end - cursor).total_seconds() / 3600
            yield (
                cursor,
                hours,
                zone_at(cursor, self._data.meter_on_winter_time),
                self.pv(cursor, step_end),
                self.load_kw * hours,
            )
            cursor = step_end

    def required(self, start: datetime, end: datetime, include_neutral: bool) -> float:
        """Ile energii musi być w magazynie w chwili `start`.

        Liczone wstecz: nadwyżka PV z wcześniejszej godziny zmniejsza potrzebę
        na późniejsze godziny, ale nie odwrotnie.
        """
        usable = self._data.capacity_kwh * (100 - self._data.min_soc) / 100
        need = 0.0
        self.pv_total = 0.0
        for _, _, zone, pv, load in reversed(list(self.steps(start, end))):
            self.pv_total += pv
            delta = load - pv
            if zone == Zone.POBOR or (zone == Zone.POZOSTALE and not include_neutral):
                # w tych godzinach dom może brać z sieci – liczy się tylko nadwyżka PV
                delta = min(delta, 0.0)
            need = min(max(need + delta, 0.0), usable)
        return need

    def surplus(self, start: datetime, end: datetime) -> float:
        """Nadwyżka PV ponad zużycie domu w przedziale (trafi do magazynu)."""
        return sum(max(pv - load, 0.0) for _, _, _, pv, load in self.steps(start, end))


def make_plan(data: PlanInput) -> Plan:
    """Wyznacz tryb pracy magazynu na teraz."""
    winter = data.meter_on_winter_time
    now = data.now
    zone = zone_at(now, winter)
    change = next_change(now, winter)
    cheap_start = next_start_of(Zone.POBOR, now, winter)
    energy = _Energy(data)
    capacity = max(data.capacity_kwh, 0.1)
    min_soc = min(max(data.min_soc, 0.0), 100.0)

    def to_soc(kwh: float) -> int:
        return int(min(max(_ceil5(min_soc + kwh / capacity * 100), _ceil5(min_soc)), 100))

    floor = int(round(min_soc))
    mode = Mode.HOME
    grid = False
    need = 0.0
    pv = 0.0

    if zone == Zone.POBOR:
        # ile trzeba mieć w magazynie na koniec taniej strefy
        need = energy.required(change, cheap_start, data.use_battery_in_neutral)
        pv = energy.pv_total
        window_surplus = energy.surplus(now, change)
        target = to_soc(max(need - window_surplus, 0.0))
        if need - window_surplus > 0.05 and (data.soc is None or data.soc < target):
            mode, floor, grid = Mode.GRID_CHARGE, target, True
            reason = (
                f"Tania strefa: do następnej taniej strefy potrzeba {need:.1f} kWh, "
                f"PV da ok. {pv + energy.pv(now, change):.1f} kWh – ładuję z sieci do {target}%."
            )
        else:
            mode, floor = Mode.HOLD, 100
            reason = (
                "Tania strefa: dom zasilany z sieci, magazyn czeka "
                f"(potrzeba {need:.1f} kWh jest pokryta)."
            )
    elif zone == Zone.POZOSTALE:
        if data.use_battery_in_neutral:
            need = energy.required(now, cheap_start, False)
            pv = energy.pv_total
            floor = to_soc(need) if need > 0.05 else int(round(min_soc))
            if data.soc is not None and data.soc <= floor:
                mode = Mode.HOLD
                reason = (
                    f"Pozostałe godziny: magazyn zostawia {need:.1f} kWh "
                    f"na drogie godziny (rezerwa {floor}%)."
                )
            else:
                mode = Mode.HOME
                reason = (
                    f"Pozostałe godziny: magazyn zasila dom do poziomu {floor}% "
                    f"(rezerwa {need:.1f} kWh na drogie godziny)."
                )
        else:
            mode, floor = Mode.HOLD, 100
            reason = "Pozostałe godziny: magazyn czeka na drogą strefę."
    else:
        need = energy.required(now, cheap_start, data.use_battery_in_neutral)
        pv = energy.pv_total
        reason = "Droga strefa: dom zasilany z magazynu."

    selling = False
    if (
        data.sell_enabled
        and zone != Zone.POBOR
        and data.rce_price is not None
        and data.rce_price >= data.sell_min_price
        and data.soc is not None
    ):
        reserve = energy.required(now, cheap_start, data.use_battery_in_neutral)
        sell_floor = min(to_soc(reserve) + 5, 100)
        if data.soc > sell_floor + 2:
            selling = True
            mode, floor, grid = Mode.SELL, sell_floor, False
            need, pv = reserve, energy.pv_total
            reason = (
                f"Cena RCE {data.rce_price:.2f} zł/kWh ≥ {data.sell_min_price:.2f} – "
                f"sprzedaję nadwyżkę z magazynu do poziomu {sell_floor}%."
            )

    return Plan(
        zone=zone,
        mode=mode,
        floor_soc=int(floor),
        grid_charge=grid,
        selling=selling,
        need_kwh=round(need, 2),
        pv_kwh=round(pv, 2),
        next_change=change,
        next_cheap_start=cheap_start,
        forecast_missing=energy.missing,
        reason=reason,
    )
