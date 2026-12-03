"""Prognoza zużycia domu na podstawie historii (do 12 miesięcy wstecz).

Moduł nie zależy od Home Assistant. Dostaje godzinowe zużycie z przeszłości
i odpowiada na pytanie „ile dom zużyje między godziną A i B".

Metoda:
* profil godzinowy z ostatnich 28 dni – osobno dni robocze i weekendy,
  bo to on najlepiej opisuje aktualne nawyki;
* poprawka sezonowa z danych sprzed roku: o ile w tym samym tygodniu rok temu
  zużycie było wyższe lub niższe niż w czterech tygodniach przed nim;
* zapas bezpieczeństwa w procentach, ustawiany przez użytkownika.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import fmean

RECENT_DAYS = 28
MIN_SAMPLES_DAYTYPE = 4
MIN_SAMPLES_ANY = 5
SEASON_MIN, SEASON_MAX = 0.75, 1.5


def _is_weekend(day: date) -> bool:
    return day.weekday() >= 5


class LoadModel:
    """Model zużycia zbudowany z godzinowej historii."""

    def __init__(self, hourly: dict[datetime, float], today: date) -> None:
        """`hourly`: początek godziny (czas lokalny) -> zużycie w kWh."""
        self.today = today
        self._by_daytype: dict[tuple[bool, int], list[float]] = defaultdict(list)
        self._by_hour: dict[int, list[float]] = defaultdict(list)
        daily: dict[date, list[float]] = defaultdict(list)

        recent_from = today - timedelta(days=RECENT_DAYS)
        for start, value in hourly.items():
            if value is None or value < 0:
                continue
            day = start.date()
            if day >= today:
                continue
            daily[day].append(value)
            if day >= recent_from:
                self._by_daytype[(_is_weekend(day), start.hour)].append(value)
                self._by_hour[start.hour].append(value)

        # doby z niemal kompletem danych
        self._daily = {
            day: sum(values) for day, values in daily.items() if len(values) >= 20
        }
        self.history_days = len(self._daily)
        recent = [
            total for day, total in self._daily.items() if day >= recent_from
        ]
        self.recent_daily_kwh = fmean(recent) if recent else None
        self.ready = (
            sum(1 for hour in range(24) if len(self._by_hour[hour]) >= MIN_SAMPLES_ANY)
            == 24
        )

    # ------------------------------------------------------------- sezonowość
    def _mean_daily(self, start: date, end: date) -> float | None:
        values = [
            total for day, total in self._daily.items() if start <= day < end
        ]
        return fmean(values) if len(values) >= 5 else None

    def seasonal_factor(self, day: date) -> float:
        """Jak zużycie w okolicy tego dnia rok temu miało się do 4 tygodni przed nim."""
        year_ago = day - timedelta(days=365)
        around = self._mean_daily(
            year_ago - timedelta(days=7), year_ago + timedelta(days=8)
        )
        reference_end = self.today - timedelta(days=365)
        before = self._mean_daily(
            reference_end - timedelta(days=RECENT_DAYS), reference_end
        )
        if not around or not before:
            return 1.0
        return min(max(around / before, SEASON_MIN), SEASON_MAX)

    # ---------------------------------------------------------------- prognoza
    def hour_kwh(self, when: datetime) -> float | None:
        """Prognozowane zużycie w pełnej godzinie zaczynającej się o `when`."""
        typed = self._by_daytype.get((_is_weekend(when.date()), when.hour), [])
        if len(typed) >= MIN_SAMPLES_DAYTYPE:
            base = fmean(typed)
        else:
            anyday = self._by_hour.get(when.hour, [])
            if len(anyday) < MIN_SAMPLES_ANY:
                return None
            base = fmean(anyday)
        return base * self.seasonal_factor(when.date())

    def predict(self, start: datetime, end: datetime, margin_pct: float = 0.0) -> float | None:
        """Prognozowane zużycie w przedziale [start, end) z zapasem."""
        total = 0.0
        cursor = start
        while cursor < end:
            hour_start = cursor.replace(minute=0, second=0, microsecond=0)
            step_end = min(hour_start + timedelta(hours=1), end)
            value = self.hour_kwh(hour_start)
            if value is None:
                return None
            total += value * (step_end - cursor).total_seconds() / 3600
            cursor = step_end
        return total * (1 + margin_pct / 100.0)

    def summary(self) -> dict:
        """Opis modelu do atrybutów encji."""
        return {
            "dni_historii": self.history_days,
            "srednie_zuzycie_dobowe_28_dni_kwh": (
                round(self.recent_daily_kwh, 1) if self.recent_daily_kwh else None
            ),
            "poprawka_sezonowa": round(self.seasonal_factor(self.today), 2),
            "profil_gotowy": self.ready,
        }
