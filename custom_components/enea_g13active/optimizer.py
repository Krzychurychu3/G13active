"""Optymalizacja kosztu: sieć, PV czy magazyn – i kiedy ładować albo sprzedawać.

Moduł nie zależy od Home Assistant.

Dla każdej godziny najbliższych ~36 h znane są: prognoza zużycia domu,
prognoza produkcji PV, cena zakupu z sieci (strefa G13active) i cena sprzedaży
(RCE). Program dynamiczny szuka takiego przebiegu naładowania magazynu, przy
którym rachunek jest najniższy:

    koszt = energia pobrana z sieci × cena strefy − energia oddana × cena sprzedaży

Uwzględnia sprawność magazynu, ograniczenia mocy i drobny koszt zużycia
magazynu (żeby nie cyklował bez korzyści). Energia, która zostaje w magazynie na
końcu horyzontu, jest wyceniana po najniższej cenie zakupu.

Założenie o falowniku: nadwyżka PV ponad zużycie domu najpierw ładuje magazyn,
a dopiero reszta trafia do sieci.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

LEVELS = 36
WEAR_COST = 0.01  # zł za kWh przepuszczoną przez magazyn
_EPS = 1e-6


@dataclass(slots=True)
class Step:
    """Dane jednej godziny (lub jej części)."""

    start: datetime
    hours: float
    zone: str
    load_kwh: float
    pv_kwh: float
    buy_price: float
    sell_price: float  # zł/kWh, już po uwzględnieniu współczynnika; nigdy < 0
    can_sell: bool  # czy wolno oddawać energię z magazynu w tej godzinie


@dataclass(slots=True)
class StepResult:
    """Decyzja optymalizatora dla jednego kroku."""

    step: Step
    soc_start_kwh: float
    soc_end_kwh: float
    grid_import_kwh: float
    grid_charge_kwh: float  # część poboru, która ładuje magazyn
    export_pv_kwh: float
    export_battery_kwh: float
    battery_to_home_kwh: float
    cost: float

    @property
    def action(self) -> str:
        if self.export_battery_kwh > 0.01:
            return "sprzedaz"
        if self.grid_charge_kwh > 0.01:
            return "ladowanie_z_sieci"
        if self.battery_to_home_kwh > 0.01:
            return "zasilanie_domu"
        if self.soc_end_kwh > self.soc_start_kwh + 0.01:
            return "ladowanie_z_pv"
        return "podtrzymanie"


@dataclass(slots=True)
class Optimum:
    """Najtańszy plan."""

    steps: list[StepResult]
    cost: float  # koszt planu (bez wartości energii pozostałej w magazynie)
    baseline_cost: float  # koszt bez magazynu
    savings: float  # oszczędność względem pracy bez magazynu


def _options(
    step: Step,
    stored: float,
    levels: list[float],
    usable: float,
    eff: float,
    charge_kw: float,
    grid_charge_kw: float,
    discharge_kw: float,
):
    """Możliwe decyzje w jednym kroku.

    Zwraca krotki: (energia w magazynie po kroku, koszt, pobór z sieci,
    ładowanie z sieci, eksport PV, eksport z magazynu, magazyn -> dom).
    """
    surplus = max(step.pv_kwh - step.load_kwh, 0.0)
    deficit = max(step.load_kwh - step.pv_kwh, 0.0)
    max_charge = charge_kw * step.hours
    max_grid = grid_charge_kw * step.hours
    max_discharge = discharge_kw * step.hours
    buy, sell = step.buy_price, step.sell_price
    options = []

    # nadwyżka PV sama ładuje magazyn (tak działa falownik), reszta idzie do sieci
    pv_in = min(surplus, max(usable - stored, 0.0) / eff, max_charge)
    after_pv = stored + pv_in * eff
    export_pv = surplus - pv_in
    base_cost = deficit * buy - export_pv * sell + pv_in * eff * WEAR_COST
    options.append((after_pv, base_cost, deficit, 0.0, export_pv, 0.0, 0.0))

    # doładowanie z sieci do wyższych poziomów
    for level in levels:
        if level <= after_pv + _EPS:
            continue
        extra = (level - after_pv) / eff
        if extra > max_grid + _EPS or pv_in + extra > max_charge + _EPS:
            break
        options.append(
            (
                level,
                base_cost + extra * buy + (level - after_pv) * WEAR_COST,
                deficit + extra,
                extra,
                export_pv,
                0.0,
                0.0,
            )
        )

    if surplus <= _EPS and deficit > _EPS and stored > _EPS:
        # magazyn zasila dom – w całości albo na ile wystarczy
        to_home = min(deficit, stored * eff, max_discharge)
        after_home = stored - to_home / eff
        home_cost = (deficit - to_home) * buy + (to_home / eff) * WEAR_COST
        options.append(
            (after_home, home_cost, deficit - to_home, 0.0, 0.0, 0.0, to_home)
        )
        # ... i dodatkowo sprzedaje nadwyżkę do sieci
        if step.can_sell and to_home >= deficit - _EPS:
            for level in levels:
                if level >= after_home - _EPS:
                    break
                to_grid = (after_home - level) * eff
                if to_home + to_grid > max_discharge + _EPS:
                    continue
                options.append(
                    (
                        level,
                        home_cost - to_grid * sell + (after_home - level) * WEAR_COST,
                        0.0,
                        0.0,
                        0.0,
                        to_grid,
                        to_home,
                    )
                )
    elif surplus <= _EPS and deficit <= _EPS and step.can_sell and stored > _EPS:
        for level in levels:
            if level >= stored - _EPS:
                break
            to_grid = (stored - level) * eff
            if to_grid > max_discharge + _EPS:
                continue
            options.append(
                (level, -to_grid * sell + (stored - level) * WEAR_COST, 0.0, 0.0, 0.0, to_grid, 0.0)
            )
    return options


def _interpolate(values: list[float], stored: float, unit: float) -> float:
    position = min(max(stored / unit, 0.0), len(values) - 1)
    low = int(position)
    high = min(low + 1, len(values) - 1)
    fraction = position - low
    return values[low] * (1 - fraction) + values[high] * fraction


def optimize(
    steps: list[Step],
    stored_kwh: float,
    usable_kwh: float,
    efficiency: float,
    charge_kw: float,
    grid_charge_kw: float,
    discharge_kw: float,
    end_value: float,
) -> Optimum:
    """Znajdź najtańszy przebieg naładowania magazynu.

    `stored_kwh` – energia ponad minimalny SOC; `usable_kwh` – pojemność
    użytkowa (od minimalnego SOC do 100 %); `efficiency` – sprawność całego
    cyklu ładowanie+rozładowanie (0–1); `end_value` – wartość 1 kWh pozostałej
    w magazynie na końcu horyzontu.
    """
    eff = max(min(efficiency, 1.0), 0.5) ** 0.5
    usable = max(usable_kwh, 0.1)
    unit = usable / LEVELS
    levels = [index * unit for index in range(LEVELS + 1)]
    count = len(steps)
    limits = (usable, eff, charge_kw, grid_charge_kw, discharge_kw)

    # value[i][k] – najniższy koszt od kroku i, gdy w magazynie jest levels[k]
    value = [[0.0] * (LEVELS + 1) for _ in range(count + 1)]
    value[count] = [-level * eff * end_value for level in levels]
    for i in range(count - 1, -1, -1):
        following = value[i + 1]
        for k, level in enumerate(levels):
            value[i][k] = min(
                option[1] + _interpolate(following, option[0], unit)
                for option in _options(steps[i], level, levels, *limits)
            )

    results: list[StepResult] = []
    start = min(max(stored_kwh, 0.0), usable)
    stored = start
    plan_cost = 0.0
    baseline = 0.0
    for i, step in enumerate(steps):
        best = min(
            _options(step, stored, levels, *limits),
            key=lambda option: option[1] + _interpolate(value[i + 1], option[0], unit),
        )
        after, cost, grid_import, grid_charge, export_pv, export_battery, to_home = best
        results.append(
            StepResult(
                step=step,
                soc_start_kwh=stored,
                soc_end_kwh=after,
                grid_import_kwh=grid_import,
                grid_charge_kwh=grid_charge,
                export_pv_kwh=export_pv,
                export_battery_kwh=export_battery,
                battery_to_home_kwh=to_home,
                cost=cost,
            )
        )
        plan_cost += cost
        baseline += (
            max(step.load_kwh - step.pv_kwh, 0.0) * step.buy_price
            - max(step.pv_kwh - step.load_kwh, 0.0) * step.sell_price
        )
        stored = after

    savings = baseline - (plan_cost - (stored - start) * eff * end_value)
    return Optimum(results, plan_cost, baseline, savings)
