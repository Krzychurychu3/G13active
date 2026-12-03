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
    zone_start,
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


# ---------------------------------------------------------------- historia
from custom_components.enea_g13active.history import LoadModel  # noqa: E402
from custom_components.enea_g13active.prices import (  # noqa: E402
    best_sell_slots,
    parse_pse,
    price_at,
)


def _history(start_day, days, value_for):
    hourly = {}
    cursor = datetime(start_day.year, start_day.month, start_day.day, tzinfo=TZ)
    for _ in range(days * 24):
        hourly[cursor] = value_for(cursor)
        cursor += timedelta(hours=1)
    return hourly


def test_load_model_profile_and_weekend_split():
    today = date(2026, 12, 3)

    def value(moment):
        weekend = moment.weekday() >= 5
        if 17 <= moment.hour < 21:
            return 2.0 if weekend else 1.0
        return 0.5

    model = LoadModel(_history(date(2026, 11, 1), 32, value), today)
    assert model.ready
    assert model.hour_kwh(at(12, 3, 18)) == pytest.approx(1.0)  # czwartek
    assert model.hour_kwh(at(12, 5, 18)) == pytest.approx(2.0)  # sobota
    assert model.hour_kwh(at(12, 3, 3)) == pytest.approx(0.5)
    # 17:30–19:00 w czwartek = 1,5 h × 1 kWh, z 10 % zapasu
    assert model.predict(at(12, 3, 17, 30), at(12, 3, 19), 10) == pytest.approx(1.65)
    assert model.seasonal_factor(today) == 1.0  # brak danych sprzed roku


def test_load_model_seasonal_factor_from_last_year():
    today = date(2026, 12, 3)

    def value(moment):
        day = moment.date()
        if day >= date(2026, 11, 1):
            return 0.5  # ostatnie tygodnie: 12 kWh na dobę
        # rok temu: po 25 listopada zużycie rosło o 30 %
        return 0.65 if day >= date(2025, 11, 25) else 0.5

    hourly = _history(date(2025, 10, 20), 70, value)
    hourly.update(_history(date(2026, 11, 1), 32, value))
    model = LoadModel(hourly, today)
    factor = model.seasonal_factor(today)
    # okno odniesienia (4 tygodnie) częściowo obejmuje już wyższe zużycie
    assert 1.1 < factor < 1.3
    assert model.hour_kwh(at(12, 3, 10)) == pytest.approx(0.5 * factor)


def test_load_model_not_ready_with_little_data():
    model = LoadModel(_history(date(2026, 12, 1), 2, lambda m: 0.5), date(2026, 12, 3))
    assert not model.ready
    assert model.predict(at(12, 3, 10), at(12, 3, 11)) is None


def test_history_shifts_charge_target():
    def evening_heavy(start, end):
        # 10 kWh między 13 a 20, poza tym nic
        hours = 0.0
        cursor = start
        while cursor < end:
            step = min(cursor.replace(minute=0, second=0) + timedelta(hours=1), end)
            if 13 <= cursor.hour < 20:
                hours += (step - cursor).total_seconds() / 3600
            cursor = step
        return hours * 10 / 7

    flat = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=0.0, daily_load_kwh=5)
    heavy = plan(
        at(12, 3, 23, 30), soc=20, forecast_kwh=0.0, daily_load_kwh=5, load_between=evening_heavy
    )
    assert heavy.load_from_history and not flat.load_from_history
    assert heavy.floor_soc > flat.floor_soc
    assert heavy.expensive_load_kwh == pytest.approx(10.0)
    assert heavy.floor_soc == 75  # 15 % + 10 kWh / 17,6 kWh = 71,8 % -> 75 %


# -------------------------------------------------------------------- ceny
def test_parse_pse_uses_slot_start_and_kwh():
    payload = {
        "value": [
            {"dtime_utc": "2026-12-02 23:30:00", "rce_pln": 838.49},
            {"dtime_utc": "2026-12-02 23:15:00", "rce_pln": 884.05},
            {"dtime_utc": "zly", "rce_pln": 1},
        ]
    }
    slots = parse_pse(payload)
    assert len(slots) == 2
    assert slots[0][0] == datetime(2026, 12, 2, 23, 0, tzinfo=ZoneInfo("UTC"))
    assert slots[0][1] == pytest.approx(0.88405)
    assert price_at(slots, datetime(2026, 12, 3, 0, 20, tzinfo=TZ)) == pytest.approx(0.83849)
    assert price_at(slots, datetime(2026, 12, 3, 5, 0, tzinfo=TZ)) is None


def _slots(day_start, prices_by_hour, default=0.3):
    slots = []
    for index in range(96):
        moment = day_start + timedelta(minutes=15 * index)
        slots.append((moment, prices_by_hour.get(moment.hour, default)))
    return slots


def test_best_sell_slots_picks_most_expensive_quarters():
    slots = _slots(at(7, 3, 0), {19: 1.0, 20: 1.5, 21: 1.2})
    # 5 kWh przy 5 kW = 4 kwadranse -> cała godzina 20
    chosen = best_sell_slots(slots, at(7, 3, 18), at(7, 4, 9), 5.0, 5.0, 0.8)
    assert [slot.hour for slot in chosen] == [20, 20, 20, 20]
    # 7,5 kWh -> jeszcze 2 kwadranse z godziny 21
    chosen = best_sell_slots(slots, at(7, 3, 18), at(7, 4, 9), 7.5, 5.0, 0.8)
    assert sorted({slot.hour for slot in chosen}) == [20, 21]
    assert len(chosen) == 6
    # próg ceny odcina tańsze godziny; minione kwadranse nie wracają
    assert best_sell_slots(slots, at(7, 3, 18), at(7, 4, 9), 50.0, 5.0, 1.3) == [
        at(7, 3, 20, m) for m in (0, 15, 30, 45)
    ]
    assert best_sell_slots(slots, at(7, 3, 22), at(7, 4, 9), 5.0, 5.0, 0.8) == []
    assert best_sell_slots(slots, at(7, 3, 18), at(7, 4, 9), 0.0, 5.0, 0.8) == []


def test_planner_waits_for_price_peak():
    slots = _slots(at(7, 3, 0), {19: 1.0, 20: 1.5})
    common = dict(
        forecast_kwh=40.0, sell_enabled=True, sell_min_price=0.8, price_slots=slots, sell_power_kw=20.0
    )
    # przy 20 kW cała nadwyżka mieści się w godzinie 20 – o 19 jeszcze czekamy
    early = plan(at(7, 3, 19, 10), soc=100, **common)
    assert not early.selling
    assert early.sell_slots and all(slot.hour == 20 for slot in early.sell_slots)
    assert "czeka na sprzedaż o 20:00" in early.reason
    peak = plan(at(7, 3, 20, 10), soc=100, **common)
    assert peak.selling and peak.mode == Mode.SELL
    assert peak.rce_price == pytest.approx(1.5)
    # mała moc -> potrzeba więcej kwadransów, więc sprzedaż także o 19
    slow = plan(at(7, 3, 19, 10), soc=100, **dict(common, sell_power_kw=2.0))
    assert slow.selling


def test_zone_start_and_zone_blocks():
    assert zone_start(at(12, 3, 12, 26)) == at(12, 3, 10)
    assert zone_start(at(12, 4, 2)) == at(12, 3, 23)
    assert zone_start(at(12, 3, 13)) == at(12, 3, 13)
    # 12:26 w grudniu: bieżąca strefa (pozostałe) do 13:00, następna droga 13–20
    result = plan(at(12, 3, 12, 30), soc=60, forecast_kwh=4.0, daily_load_kwh=24)
    assert result.current_zone_rest_load_kwh == pytest.approx(0.5)
    assert result.next_zone == Zone.OGRANICZANIE
    assert result.next_zone_end == at(12, 3, 20)
    assert result.next_zone_load_kwh == pytest.approx(7.0)
    assert 0 < result.next_zone_pv_kwh < 4.0 * 0.8
