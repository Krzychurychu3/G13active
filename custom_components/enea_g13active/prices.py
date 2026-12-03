"""Ceny RCE z PSE i wybór najlepszych kwadransów na sprzedaż.

Moduł nie zależy od Home Assistant.

API PSE (https://api.raporty.pse.pl/api/rce-pln) zwraca ceny w zł/MWh dla
okresów 15-minutowych; pole `dtime_utc` to KONIEC okresu w czasie UTC.
Ceny na następny dzień pojawiają się zwykle wczesnym popołudniem.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math

PSE_URL = "https://api.raporty.pse.pl/api/rce-pln"
SLOT = timedelta(minutes=15)

PriceSlots = list[tuple[datetime, float]]


def parse_pse(payload: dict) -> PriceSlots:
    """Zamień odpowiedź API na listę (początek kwadransa UTC, cena zł/kWh)."""
    slots: PriceSlots = []
    for row in payload.get("value", []):
        try:
            end = datetime.strptime(row["dtime_utc"], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=UTC
            )
            price = float(row["rce_pln"]) / 1000.0
        except (KeyError, TypeError, ValueError):
            continue
        slots.append((end - SLOT, price))
    slots.sort(key=lambda item: item[0])
    return slots


def price_at(slots: PriceSlots, when: datetime) -> float | None:
    """Cena obowiązująca w danej chwili."""
    for start, price in slots:
        if start <= when < start + SLOT:
            return price
    return None


def best_sell_slots(
    slots: PriceSlots,
    now: datetime,
    until: datetime,
    surplus_kwh: float,
    power_kw: float,
    min_price: float,
    allowed=None,
) -> list[datetime]:
    """Wybierz najdroższe kwadranse, w których warto oddać nadwyżkę.

    Zwraca początki wybranych kwadransów (od najwcześniejszego). Wybieranych
    jest tyle kwadransów, ile trzeba, by przy podanej mocy oddać `surplus_kwh`.
    `allowed(start)` pozwala wykluczyć kwadranse (np. w taniej strefie).
    """
    if surplus_kwh <= 0 or power_kw <= 0:
        return []
    per_slot = power_kw * 0.25
    count = max(1, math.ceil(surplus_kwh / per_slot - 1e-9))
    candidates = [
        (start, price)
        for start, price in slots
        if start + SLOT > now
        and start < until
        and price >= min_price
        and (allowed is None or allowed(start))
    ]
    candidates.sort(key=lambda item: (-item[1], item[0]))
    return sorted(start for start, _ in candidates[:count])
