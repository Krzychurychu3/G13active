"""Testy stref i planera (bez Home Assistant)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.enea_g13active.planner import Mode, PlanInput, make_plan
from custom_components.enea_g13active.zones import (
    ZONE_TABLE,
    Zone,
    day_schedule,
    hours_by_zone,
    next_change,
    next_start_of,
    zone_at,
)

TZ = ZoneInfo("Europe/Warsaw")

# liczba godzin (ograniczanie, pobór) w dobie wg wyciągu z taryfy
EXPECTED_HOURS = {
    1: (8, 7), 2: (7, 7), 3: (10, 6), 4: (8, 6), 5: (8, 8), 6: (8, 8),
    7: (8, 8), 8: (8, 8), 9: (9, 6), 10: (9, 6), 11: (9, 7), 12: (10, 7),
}


def at(month, day, hour, minute=0, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=TZ)


@pytest.mark.parametrize("month", range(1, 13))
def test_hours_per_day(month):
    start = at(month, 10, 0)
    hours = hours_by_zone(start, start + timedelta(days=1))
    limit, cheap = EXPECTED_HOURS[month]
    assert hours[Zone.OGRANICZANIE] == limit
    assert hours[Zone.POBOR] == cheap
    assert sum(hours.values()) == 24
    assert set(ZONE_TABLE) == set(range(1, 13))


def test_known_hours():
    # wrzesień – przykład z komunikatu Enea Operator
    assert zone_at(at(9, 15, 12)) == Zone.POBOR
    assert zone_at(at(9, 15, 7)) == Zone.OGRANICZANIE
    assert zone_at(at(9, 15, 22, 59)) == Zone.OGRANICZANIE
    assert zone_at(at(9, 15, 9, 30)) == Zone.POZOSTALE
    assert zone_at(at(9, 15, 16, 30)) == Zone.POZOSTALE
    assert zone_at(at(9, 15, 2)) == Zone.POZOSTALE
    # grudzień
    assert zone_at(at(12, 3, 23, 30)) == Zone.POBOR
    assert zone_at(at(12, 3, 5, 59)) == Zone.POBOR
    assert zone_at(at(12, 3, 6, 30)) == Zone.POZOSTALE
    assert zone_at(at(12, 3, 8)) == Zone.OGRANICZANIE
    assert zone_at(at(12, 3, 11)) == Zone.POZOSTALE
    assert zone_at(at(12, 3, 13)) == Zone.OGRANICZANIE
    assert zone_at(at(12, 3, 19, 59)) == Zone.OGRANICZANIE
    assert zone_at(at(12, 3, 20)) == Zone.POZOSTALE
    # październik: pozostałe 23–7
    assert zone_at(at(10, 5, 6, 30)) == Zone.POZOSTALE
    assert zone_at(at(10, 5, 7)) == Zone.OGRANICZANIE


def test_changes():
    assert next_change(at(12, 3, 11, 34)) == at(12, 3, 13)
    assert next_change(at(12, 3, 23, 10)) == at(12, 4, 6)
    assert next_start_of(Zone.POBOR, at(12, 3, 11, 34)) == at(12, 3, 23)
    assert next_start_of(Zone.POBOR, at(12, 3, 23, 30)) == at(12, 4, 23)
    assert next_start_of(Zone.POBOR, at(7, 3, 12)) == at(7, 4, 9)
    schedule = day_schedule(at(12, 3, 15))
    assert schedule[0] == {"od": "00:00", "do": "06:00", "strefa": "zalecany_pobor"}
    assert schedule[-1] == {"od": "23:00", "do": "24:00", "strefa": "zalecany_pobor"}


def test_meter_on_winter_time():
    # lipiec, czas letni: licznik w czasie zimowym przełącza godzinę później
    assert zone_at(at(7, 3, 9, 30)) == Zone.POBOR
    assert zone_at(at(7, 3, 9, 30), meter_on_winter_time=True) == Zone.OGRANICZANIE
    assert zone_at(at(7, 3, 10, 30), meter_on_winter_time=True) == Zone.POBOR
    # zimą bez różnicy
    assert zone_at(at(12, 3, 6, 30), meter_on_winter_time=True) == Zone.POZOSTALE


def sun(day: date):
    if day.month in (11, 12, 1, 2):
        rise, sunset = (7, 45), (15, 45)
    else:
        rise, sunset = (4, 45), (21, 0)
    return (
        datetime(day.year, day.month, day.day, *rise, tzinfo=TZ),
        datetime(day.year, day.month, day.day, *sunset, tzinfo=TZ),
    )


def plan(now, soc, forecast_kwh, **kwargs):
    values = {
        "now": now,
        "soc": soc,
        "capacity_kwh": 17.6,
        "min_soc": 15,
        "daily_load_kwh": 15,
        "forecast_factor": 0.8,
        "forecast": (lambda day: forecast_kwh),
        "sun_times": sun,
    }
    values.update(kwargs)
    return make_plan(PlanInput(**values))


def test_winter_night_low_forecast_charges_from_grid():
    result = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=1.0)
    assert result.zone == Zone.POBOR
    assert result.mode == Mode.GRID_CHARGE
    assert result.grid_charge
    # 17 h poza tanią strefą * 0,625 kW = 10,6 kWh minus trochę PV -> ok. 70–75 %
    assert 65 <= result.floor_soc <= 80
    assert result.next_change == at(12, 4, 6)


def test_winter_night_already_charged_holds():
    result = plan(at(12, 4, 2), soc=90, forecast_kwh=1.0)
    assert result.mode == Mode.HOLD
    assert result.floor_soc == 100
    assert not result.grid_charge


def test_winter_night_big_forecast_needs_less():
    low = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=0.0)
    high = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=12.0)
    assert high.floor_soc < low.floor_soc
    # ranek 6–7:45 jest przed wschodem słońca, więc coś zawsze trzeba mieć
    assert high.mode == Mode.GRID_CHARGE
    assert high.floor_soc >= 20


def test_missing_forecast_is_conservative():
    result = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=None)
    assert result.forecast_missing
    assert result.mode == Mode.GRID_CHARGE
    assert result.floor_soc == plan(at(12, 3, 23, 30), soc=20, forecast_kwh=0.0).floor_soc


def test_expensive_zone_powers_house():
    result = plan(at(12, 3, 14), soc=60, forecast_kwh=1.0)
    assert result.zone == Zone.OGRANICZANIE
    assert result.mode == Mode.HOME
    assert result.floor_soc == 15
    assert not result.grid_charge


def test_neutral_zone_keeps_reserve_for_expensive_hours():
    # 11:00 w grudniu: przed nami droga strefa 13–20 (7 h ≈ 4,4 kWh)
    result = plan(at(12, 3, 11), soc=60, forecast_kwh=0.0)
    assert result.zone == Zone.POZOSTALE
    assert result.mode == Mode.HOME
    assert result.floor_soc == 40  # 15 % + 4,375 kWh / 17,6 kWh = 39,9 % -> 40 %
    low = plan(at(12, 3, 11), soc=35, forecast_kwh=0.0)
    assert low.mode == Mode.HOLD
    # po drogiej strefie rezerwa nie jest już potrzebna
    late = plan(at(12, 3, 21), soc=35, forecast_kwh=0.0)
    assert late.floor_soc == 15


def test_neutral_zone_disabled_holds():
    result = plan(at(12, 3, 11), soc=60, forecast_kwh=0.0, use_battery_in_neutral=False)
    assert result.mode == Mode.HOLD
    assert result.floor_soc == 100


def test_summer_sunny_day_no_grid_charge():
    # lipiec 10:00, słonecznie: PV samo naładuje magazyn w taniej strefie
    result = plan(at(7, 3, 10), soc=30, forecast_kwh=45.0)
    assert result.zone == Zone.POBOR
    assert result.mode == Mode.HOLD
    assert not result.grid_charge


def test_summer_cloudy_day_charges_in_cheap_zone():
    result = plan(at(7, 3, 10), soc=30, forecast_kwh=3.0)
    assert result.mode == Mode.GRID_CHARGE
    assert result.floor_soc >= 60


def test_selling_only_surplus_and_only_at_high_price():
    base = dict(sell_enabled=True, sell_min_price=0.8)
    # wieczór w lipcu, pełny magazyn, wysoka cena
    selling = plan(at(7, 3, 19), soc=100, forecast_kwh=40.0, rce_price=1.2, **base)
    assert selling.mode == Mode.SELL
    assert selling.selling
    assert 15 < selling.floor_soc < 100
    # niska cena -> bez sprzedaży
    cheap = plan(at(7, 3, 19), soc=100, forecast_kwh=40.0, rce_price=0.3, **base)
    assert cheap.mode == Mode.HOME
    # magazyn tylko na własne potrzeby -> bez sprzedaży
    low = plan(at(7, 3, 19), soc=selling.floor_soc, forecast_kwh=40.0, rce_price=1.2, **base)
    assert not low.selling
    # tania strefa -> nigdy nie sprzedajemy z magazynu
    noon = plan(at(7, 3, 12), soc=100, forecast_kwh=40.0, rce_price=1.2, **base)
    assert not noon.selling
    # wyłączone -> bez sprzedaży
    off = plan(at(7, 3, 19), soc=100, forecast_kwh=40.0, rce_price=1.2)
    assert not off.selling
