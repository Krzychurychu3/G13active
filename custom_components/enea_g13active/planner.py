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

from .prices import SLOT, PriceSlots, best_sell_slots, price_at
from .zones import Zone, next_change, next_start_of, zone_at

SunTimes = Callable[[date], "tuple[datetime, datetime] | None"]
Forecast = Callable[[date], "float | None"]
LoadBetween = Callable[[datetime, datetime], "float | None"]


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
    # prognoza zużycia z historii; None -> równomiernie z daily_load_kwh
    load_between: LoadBetween | None = None
    # ceny RCE na dziś/jutro (kwadranse); None -> tylko bieżąca cena rce_price
    price_slots: PriceSlots | None = None
    sell_power_kw: float = 5.0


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
    expensive_load_kwh: float = 0.0
    sell_slots: tuple[datetime, ...] = ()
    rce_price: float | None = None
    load_from_history: bool = False
    # zużycie i produkcja w blokach stref
    current_zone_rest_load_kwh: float = 0.0
    next_zone: Zone | None = None
    next_zone_end: datetime | None = None
    next_zone_load_kwh: float = 0.0
    next_zone_pv_kwh: float = 0.0

    def as_dict(self) -> dict:
        data = asdict(self)
        data["zone"] = self.zone.value
        data["mode"] = self.mode.value
        data["next_zone"] = self.next_zone.value if self.next_zone else None
        data["sell_slots"] = [slot.isoformat() for slot in self.sell_slots]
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
        self.history_used = False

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
                self._load(cursor, step_end, hours),
            )
            cursor = step_end

    def _load(self, start: datetime, end: datetime, hours: float) -> float:
        if self._data.load_between is not None:
            value = self._data.load_between(start, end)
            if value is not None:
                self.history_used = True
                return max(value, 0.0)
        return self.load_kw * hours

    def expensive_load(self, start: datetime, end: datetime) -> float:
        """Zużycie domu w drogich godzinach w przedziale [start, end)."""
        return sum(
            load
            for _, _, zone, _, load in self.steps(start, end)
            if zone == Zone.OGRANICZANIE
        )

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
    sell_slots: tuple[datetime, ...] = ()
    current_price = data.rce_price
    if data.price_slots:
        slot_price = price_at(data.price_slots, now)
        if slot_price is not None:
            current_price = slot_price

    if data.sell_enabled and zone != Zone.POBOR and data.soc is not None:
        reserve = energy.required(now, cheap_start, data.use_battery_in_neutral)
        reserve_pv = energy.pv_total
        sell_floor = min(to_soc(reserve) + 5, 100)
        surplus = (data.soc - sell_floor) / 100 * capacity
        sell_now = False
        if surplus > 0.3 and data.price_slots:
            tz = now.tzinfo
            sell_slots = tuple(
                best_sell_slots(
                    data.price_slots,
                    now,
                    cheap_start,
                    surplus,
                    data.sell_power_kw,
                    data.sell_min_price,
                    allowed=lambda start: zone_at(start.astimezone(tz), winter)
                    != Zone.POBOR,
                )
            )
            sell_now = any(start <= now < start + SLOT for start in sell_slots)
        elif surplus > 0.3 and current_price is not None:
            sell_now = current_price >= data.sell_min_price
        if sell_now and data.soc > sell_floor + 2:
            selling = True
            mode, floor, grid = Mode.SELL, sell_floor, False
            need, pv = reserve, reserve_pv
            reason = (
                f"Cena RCE {current_price:.2f} zł/kWh – to jeden z najlepszych kwadransów "
                f"przed tanią strefą. Sprzedaję nadwyżkę {surplus:.1f} kWh "
                f"do poziomu {sell_floor}%."
                if data.price_slots
                else f"Cena RCE {current_price:.2f} zł/kWh ≥ {data.sell_min_price:.2f} – "
                f"sprzedaję nadwyżkę z magazynu do poziomu {sell_floor}%."
            )
        elif sell_slots:
            first = sell_slots[0].astimezone(now.tzinfo)
            reason += (
                f" Nadwyżka {surplus:.1f} kWh czeka na sprzedaż o {first:%H:%M}."
            )

    expensive = energy.expensive_load(now, cheap_start)
    rest_load = sum(load for *_, load in energy.steps(now, change))
    next_end = next_change(change, winter)
    next_steps = list(energy.steps(change, next_end))
    next_load = sum(step[4] for step in next_steps)
    next_pv = sum(step[3] for step in next_steps)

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
        expensive_load_kwh=round(expensive, 2),
        sell_slots=sell_slots,
        rce_price=current_price,
        load_from_history=energy.history_used,
        current_zone_rest_load_kwh=round(rest_load, 2),
        next_zone=zone_at(change, winter),
        next_zone_end=next_end,
        next_zone_load_kwh=round(next_load, 2),
        next_zone_pv_kwh=round(next_pv, 2),
    )
