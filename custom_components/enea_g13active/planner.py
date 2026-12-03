"""Planowanie pracy magazynu energii pod taryfę G13active.

Moduł nie zależy od Home Assistant – da się go testować osobno.

Decyzje podejmuje optymalizator kosztu (optimizer.py). Dla każdej godziny
porównuje on cenę zakupu w strefie G13active, cenę sprzedaży RCE, prognozę
zużycia domu i prognozę produkcji PV, i wybiera najtańszy wariant:

* dom zasilany z sieci, magazyn czeka albo ładuje się z sieci;
* dom zasilany z magazynu;
* nadwyżka z magazynu sprzedawana do sieci.

Wynik jest tłumaczony na jedno z czterech ustawień falownika (Mode).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
import math

from .optimizer import Optimum, Step, StepResult, optimize
from .prices import PriceSlots, price_at
from .tariff import DEPOSIT_FACTOR, default_buy_prices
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
    sell_enabled: bool = False
    rce_price: float | None = None
    sell_min_price: float = 0.8
    meter_on_winter_time: bool = False
    # prognoza zużycia z historii; None -> równomiernie z daily_load_kwh
    load_between: LoadBetween | None = None
    # ceny RCE na dziś/jutro (kwadranse); None -> tylko bieżąca cena rce_price
    price_slots: PriceSlots | None = None
    sell_power_kw: float = 5.0
    # ceny zakupu brutto (energia + dystrybucja) w zł/kWh dla każdej strefy
    buy_prices: dict[Zone, float] | None = None
    sell_factor: float = DEPOSIT_FACTOR
    # > 0: energia oddana rozliczana po stałej miesięcznej cenie RCEm (zł/kWh)
    rcem_price: float = 0.0
    efficiency: float = 0.9
    grid_charge_kw: float = 2.0
    horizon_hours: int = 36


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
    # wynik optymalizacji
    source: str = "siec"
    plan_cost: float = 0.0
    savings: float = 0.0
    prices_estimated: bool = False
    schedule: tuple[dict, ...] = ()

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


DEFAULT_BUY_PRICES = default_buy_prices()


def _floor5(value: float) -> int:
    return int(math.floor(value / 5.0 + 1e-9) * 5)


def _hour_sell_price(data: PlanInput, start: datetime, end: datetime, first: bool):
    """Średnia cena RCE w godzinie; (cena zł/kWh, czy szacowana)."""
    if data.rcem_price > 0:
        return data.rcem_price, False
    slots = data.price_slots or []

    def mean(a: datetime, b: datetime) -> float | None:
        values = [price for moment, price in slots if a <= moment < b]
        return sum(values) / len(values) if values else None

    exact = mean(start, end)
    if exact is not None:
        return exact, False
    # brak opublikowanej ceny: weź tę samą godzinę z poprzednich dni
    for days in (1, 2):
        shift = timedelta(days=days)
        proxy = mean(start - shift, end - shift)
        if proxy is not None:
            return proxy, True
    if first and data.rce_price is not None:
        return data.rce_price, False
    return None, True


def make_plan(data: PlanInput) -> Plan:
    """Wyznacz najtańszy tryb pracy magazynu na teraz."""
    winter = data.meter_on_winter_time
    now = data.now
    zone = zone_at(now, winter)
    change = next_change(now, winter)
    cheap_start = next_start_of(Zone.POBOR, now, winter)
    energy = _Energy(data)
    capacity = max(data.capacity_kwh, 0.1)
    min_soc = min(max(data.min_soc, 0.0), 95.0)
    usable = capacity * (100 - min_soc) / 100
    buy_prices = {**DEFAULT_BUY_PRICES, **(data.buy_prices or {})}
    soc = data.soc if data.soc is not None else min_soc
    stored = max(soc - min_soc, 0.0) / 100 * capacity

    def to_soc(stored_kwh: float) -> float:
        return min_soc + stored_kwh / capacity * 100

    # ------------------------------------------------ dane godzinowe dla optymalizatora
    horizon_end = now + timedelta(hours=max(data.horizon_hours, 12))
    steps: list[Step] = []
    estimated = False
    for index, (start, hours, step_zone, pv, load) in enumerate(
        energy.steps(now, horizon_end)
    ):
        end = start + timedelta(hours=hours)
        raw, guessed = _hour_sell_price(data, start, end, index == 0)
        estimated = estimated or guessed
        raw = raw if raw is not None else 0.0
        steps.append(
            Step(
                start=start,
                hours=hours,
                zone=step_zone.value,
                load_kwh=load,
                pv_kwh=pv,
                buy_price=buy_prices[step_zone],
                sell_price=max(raw, 0.0) * data.sell_factor,
                can_sell=data.sell_enabled and raw >= data.sell_min_price,
            )
        )

    optimum: Optimum = optimize(
        steps,
        stored_kwh=stored,
        usable_kwh=usable,
        efficiency=data.efficiency,
        charge_kw=max(data.sell_power_kw, data.grid_charge_kw, 1.0),
        grid_charge_kw=data.grid_charge_kw,
        discharge_kw=max(data.sell_power_kw, 1.0),
        end_value=min(buy_prices.values()),
    )
    results: list[StepResult] = optimum.steps
    first = results[0]
    block = [result for result in results if result.step.start < change]

    # ------------------------------------------------ decyzja -> ustawienie falownika
    grid = False
    selling = False
    grid_charge_block = sum(result.grid_charge_kwh for result in block)
    block_end_stored = block[-1].soc_end_kwh
    block_peak_stored = max(result.soc_end_kwh for result in block)
    buy_now = first.step.buy_price
    sell_now = first.step.sell_price

    if first.export_battery_kwh > 0.01 and data.soc is not None:
        # sprzedaż: do poziomu zaplanowanego na koniec ciągu godzin sprzedaży
        end_stored = first.soc_end_kwh
        for result in results[1:]:
            if result.export_battery_kwh <= 0.01:
                break
            end_stored = result.soc_end_kwh
        mode, selling = Mode.SELL, True
        floor = min(max(_ceil5(to_soc(end_stored)), _ceil5(min_soc)), 100)
        reason = (
            f"Sprzedaż z magazynu: cena RCE {sell_now:.2f} zł/kWh jest teraz wyższa "
            f"niż wartość tej energii później. Oddaję do poziomu {floor}%."
        )
    elif grid_charge_block > 0.05:
        target = min(max(_ceil5(to_soc(block_peak_stored)), _ceil5(min_soc)), 100)
        if data.soc is None or data.soc < target:
            mode, floor, grid = Mode.GRID_CHARGE, target, True
            reason = (
                f"Ładowanie z sieci do {target}%: prąd kosztuje teraz {buy_now:.2f} zł/kWh, "
                "a ta energia zastąpi droższy pobór w kolejnych godzinach."
            )
        else:
            mode, floor = Mode.HOLD, 100
            reason = (
                f"Magazyn naładowany do planowanych {target}%. "
                f"Dom zasilany z sieci po {buy_now:.2f} zł/kWh."
            )
    elif block_end_stored < first.soc_start_kwh - 0.05:
        mode = Mode.HOME
        # rezerwa tylko na godziny droższe niż obecna (albo na zaplanowaną sprzedaż);
        # resztę magazyn może oddać domowi już teraz, gdyby zużycie było większe
        lowest = first.soc_start_kwh
        for result in results:
            if result.grid_charge_kwh > 0.01:
                break
            if result.step.buy_price > buy_now + 0.005:
                break
            if result.export_battery_kwh > 0.01:
                break
            lowest = min(lowest, result.soc_end_kwh)
        floor = max(_floor5(to_soc(lowest)), int(math.ceil(min_soc)))
        reason = (
            f"Dom zasilany z magazynu: prąd z sieci kosztuje teraz {buy_now:.2f} zł/kWh. "
            f"Magazyn pracuje do poziomu {floor}%."
        )
    else:
        mode, floor = Mode.HOLD, 100
        if first.step.pv_kwh >= first.step.load_kwh:
            reason = "Dom zasilany z PV, nadwyżka ładuje magazyn."
        else:
            reason = (
                f"Dom zasilany z sieci po {buy_now:.2f} zł/kWh – energia w magazynie "
                "jest więcej warta w droższych godzinach."
            )

    if first.step.pv_kwh >= first.step.load_kwh and first.step.load_kwh > 0:
        source = "pv"
    elif mode in (Mode.HOME, Mode.SELL):
        source = "magazyn"
    else:
        source = "siec"

    sell_slots = tuple(
        result.step.start for result in results if result.export_battery_kwh > 0.01
    )
    if sell_slots and not selling:
        first_sale = sell_slots[0].astimezone(now.tzinfo)
        reason += f" Sprzedaż nadwyżki zaplanowana na {first_sale:%H:%M}."
    if estimated and data.sell_enabled:
        reason += " Część cen RCE jest szacowana (jeszcze nieopublikowane)."

    # ------------------------------------------------ informacje dla czujników
    need = energy.required(now, cheap_start, True)
    pv_total = energy.pv_total
    expensive = energy.expensive_load(now, cheap_start)
    rest_load = sum(result.step.load_kwh for result in block)
    next_end = next_change(change, winter)
    next_block = [
        result for result in results if change <= result.step.start < next_end
    ]
    current_price = data.rce_price
    if data.rcem_price > 0:
        current_price = data.rcem_price
    elif data.price_slots:
        slot_price = price_at(data.price_slots, now)
        if slot_price is not None:
            current_price = slot_price

    schedule = tuple(
        {
            "godzina": result.step.start.astimezone(now.tzinfo).strftime("%d.%m %H:%M"),
            "strefa": result.step.zone,
            "zuzycie_kwh": round(result.step.load_kwh, 2),
            "pv_kwh": round(result.step.pv_kwh, 2),
            "cena_zakupu": round(result.step.buy_price, 3),
            "cena_sprzedazy": round(result.step.sell_price, 3),
            "decyzja": result.action,
            "z_sieci_kwh": round(result.grid_import_kwh, 2),
            "do_sieci_kwh": round(result.export_pv_kwh + result.export_battery_kwh, 2),
            "soc_na_koniec": round(to_soc(result.soc_end_kwh)),
        }
        for result in results[:24]
    )

    return Plan(
        zone=zone,
        mode=mode,
        floor_soc=int(floor),
        grid_charge=grid,
        selling=selling,
        need_kwh=round(need, 2),
        pv_kwh=round(pv_total, 2),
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
        next_zone_load_kwh=round(sum(r.step.load_kwh for r in next_block), 2),
        next_zone_pv_kwh=round(sum(r.step.pv_kwh for r in next_block), 2),
        source=source,
        plan_cost=round(optimum.cost, 2),
        savings=round(optimum.savings, 2),
        prices_estimated=estimated,
        schedule=schedule,
    )
