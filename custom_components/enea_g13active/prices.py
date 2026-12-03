"""Ceny RCE z PSE.

Moduł nie zależy od Home Assistant.

API PSE (https://api.raporty.pse.pl/api/rce-pln) zwraca ceny w zł/MWh dla
okresów 15-minutowych; pole `dtime_utc` to KONIEC okresu w czasie UTC.
Ceny na następny dzień pojawiają się zwykle wczesnym popołudniem.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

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
