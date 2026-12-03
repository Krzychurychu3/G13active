"""Strefy czasowe taryfy G13active (Enea Operator).

Źródło: wyciąg z Taryfy dla usług dystrybucji energii elektrycznej
ENEA Operator sp. z o.o., pkt 2.2.11, obowiązujący do 31.12.2026 r.
Strefy są takie same w dni robocze, weekendy i święta.

Jeżeli Enea Operator zmieni godziny w kolejnej taryfie, wystarczy poprawić
tabelę ZONE_TABLE poniżej.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum


class Zone(StrEnum):
    """Strefa taryfy G13active."""

    POBOR = "zalecany_pobor"
    POZOSTALE = "pozostale"
    OGRANICZANIE = "zalecane_ograniczanie"


# miesiąc -> (przedziały zalecanego ograniczania, przedziały zalecanego poboru)
# przedział (od, do) w pełnych godzinach; (23, 6) oznacza 23:00–6:00.
# Wszystkie pozostałe godziny to strefa "pozostałe godziny doby".
ZONE_TABLE: dict[int, tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]] = {
    1: (((7, 10), (15, 20)), ((23, 6),)),
    2: (((7, 9), (16, 21)), ((23, 6),)),
    3: (((6, 9), (16, 23)), ((10, 16),)),
    4: (((6, 9), (18, 23)), ((10, 16),)),
    5: (((6, 9), (18, 23)), ((9, 17),)),
    6: (((6, 9), (18, 23)), ((9, 17),)),
    7: (((6, 9), (18, 23)), ((9, 17),)),
    8: (((6, 9), (18, 23)), ((9, 17),)),
    9: (((6, 9), (17, 23)), ((10, 16),)),
    10: (((7, 9), (16, 23)), ((10, 16),)),
    11: (((7, 9), (14, 21)), ((23, 6),)),
    12: (((7, 10), (13, 20)), ((23, 6),)),
}


def _in_ranges(hour: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    for start, end in ranges:
        if start < end:
            if start <= hour < end:
                return True
        elif hour >= start or hour < end:
            return True
    return False


def _meter_time(when: datetime, meter_on_winter_time: bool) -> datetime:
    """Czas, według którego licznik przełącza strefy."""
    if meter_on_winter_time:
        dst = when.dst()
        if dst:
            return when - dst
    return when


def zone_at(when: datetime, meter_on_winter_time: bool = False) -> Zone:
    """Strefa obowiązująca w danej chwili (czas lokalny, świadomy strefy)."""
    local = _meter_time(when, meter_on_winter_time)
    limit, recommended = ZONE_TABLE[local.month]
    if _in_ranges(local.hour, limit):
        return Zone.OGRANICZANIE
    if _in_ranges(local.hour, recommended):
        return Zone.POBOR
    return Zone.POZOSTALE


def _next_hour(when: datetime) -> datetime:
    return when.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def next_change(when: datetime, meter_on_winter_time: bool = False) -> datetime:
    """Najbliższa chwila, w której zmieni się strefa."""
    current = zone_at(when, meter_on_winter_time)
    probe = _next_hour(when)
    for _ in range(72):
        if zone_at(probe, meter_on_winter_time) != current:
            return probe
        probe += timedelta(hours=1)
    return probe


def zone_start(when: datetime, meter_on_winter_time: bool = False) -> datetime:
    """Początek trwającego właśnie bloku strefy."""
    current = zone_at(when, meter_on_winter_time)
    cursor = when.replace(minute=0, second=0, microsecond=0)
    for _ in range(72):
        previous = cursor - timedelta(hours=1)
        if zone_at(previous, meter_on_winter_time) != current:
            break
        cursor = previous
    return cursor


def next_start_of(
    zone: Zone, when: datetime, meter_on_winter_time: bool = False
) -> datetime:
    """Najbliższy początek podanej strefy po chwili `when`.

    Jeżeli strefa właśnie trwa, zwraca początek jej następnego wystąpienia.
    """
    probe = _next_hour(when)
    previous = zone_at(when, meter_on_winter_time)
    for _ in range(96):
        current = zone_at(probe, meter_on_winter_time)
        if current == zone and previous != zone:
            return probe
        previous = current
        probe += timedelta(hours=1)
    return probe


def hours_by_zone(
    start: datetime, end: datetime, meter_on_winter_time: bool = False
) -> dict[Zone, float]:
    """Liczba godzin każdej strefy w przedziale [start, end)."""
    result = {zone: 0.0 for zone in Zone}
    cursor = start
    while cursor < end:
        step_end = min(_next_hour(cursor), end)
        result[zone_at(cursor, meter_on_winter_time)] += (
            step_end - cursor
        ).total_seconds() / 3600
        cursor = step_end
    return result


def day_schedule(day: datetime, meter_on_winter_time: bool = False) -> list[dict[str, str]]:
    """Plan stref na całą dobę – do pokazania w atrybutach encji."""
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    blocks: list[dict[str, str]] = []
    cursor = start
    while cursor < end:
        zone = zone_at(cursor, meter_on_winter_time)
        change = min(next_change(cursor, meter_on_winter_time), end)
        blocks.append(
            {
                "od": cursor.strftime("%H:%M"),
                "do": "24:00" if change == end else change.strftime("%H:%M"),
                "strefa": zone.value,
            }
        )
        cursor = change
    return blocks
