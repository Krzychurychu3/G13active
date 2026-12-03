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


# ---------------------------------------------------------------- historia
from custom_components.enea_g13active.history import LoadModel  # noqa: E402
from custom_components.enea_g13active.prices import parse_pse, price_at  # noqa: E402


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


# ------------------------------------------------------------ optymalizator
from custom_components.enea_g13active.optimizer import Step, optimize  # noqa: E402

PRICES = {Zone.POBOR: 0.69, Zone.POZOSTALE: 0.90, Zone.OGRANICZANIE: 0.97}  # ceny przykładowe do testów


def test_optimizer_simple_arbitrage_by_hand():
    """Dwie godziny: tania i droga. Opłaca się naładować w taniej i zużyć w drogiej."""
    def step(hour, buy):
        return Step(at(12, 3, hour), 1.0, "x", 1.0, 0.0, buy, 0.0, False)

    result = optimize(
        [step(5, 0.5), step(7, 1.0)], stored_kwh=0.0, usable_kwh=3.6, efficiency=0.81,
        charge_kw=5, grid_charge_kw=5, discharge_kw=5, end_value=0.0,
    )
    first, second = result.steps
    # sprawność w jedną stronę 0,9: żeby oddać 1 kWh, trzeba zmagazynować 1/0,9 i pobrać 1/0,81
    assert first.action == "ladowanie_z_sieci"
    assert first.grid_charge_kwh == pytest.approx(1 / 0.81, abs=0.12)
    assert second.action == "zasilanie_domu"
    assert second.grid_import_kwh == pytest.approx(0.0, abs=0.1)
    assert result.baseline_cost == pytest.approx(1.5)
    assert result.cost < result.baseline_cost
    assert result.savings == pytest.approx(result.baseline_cost - result.cost, abs=0.01)

    # przy małej różnicy cen strata na sprawności zjada zysk – magazyn nie pracuje
    flat = optimize(
        [step(5, 0.9), step(7, 1.0)], stored_kwh=0.0, usable_kwh=3.6, efficiency=0.81,
        charge_kw=5, grid_charge_kw=5, discharge_kw=5, end_value=0.0,
    )
    assert [r.action for r in flat.steps] == ["podtrzymanie", "podtrzymanie"]
    assert flat.savings == pytest.approx(0.0, abs=0.01)


def test_optimizer_pv_surplus_charges_battery_then_exports():
    steps = [
        Step(at(7, 3, 12), 1.0, "x", 1.0, 4.0, 0.69, 0.2, False),
        Step(at(7, 3, 19), 1.0, "x", 2.0, 0.0, 0.97, 0.6, False),
    ]
    result = optimize(steps, 0.0, 2.0, 1.0, 5, 2, 5, 0.0)
    noon, evening = result.steps
    assert noon.action == "ladowanie_z_pv"
    assert noon.soc_end_kwh == pytest.approx(2.0)
    assert noon.export_pv_kwh == pytest.approx(1.0)
    assert noon.grid_import_kwh == 0
    assert evening.battery_to_home_kwh == pytest.approx(2.0)
    assert evening.grid_import_kwh == pytest.approx(0.0)


def test_winter_night_charges_from_grid_for_expensive_day():
    result = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=1.0, buy_prices=PRICES)
    assert result.zone == Zone.POBOR
    assert result.mode == Mode.GRID_CHARGE and result.grid_charge
    assert 70 <= result.floor_soc <= 95
    assert result.source == "siec"
    assert result.savings > 0
    # więcej PV jutro -> mniej trzeba kupić
    sunny = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=12.0, buy_prices=PRICES)
    assert sunny.floor_soc < result.floor_soc
    # brak prognozy = 0 kWh PV, czyli wariant ostrożny
    missing = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=None, buy_prices=PRICES)
    assert missing.forecast_missing
    assert missing.floor_soc >= result.floor_soc


def test_no_grid_charging_when_price_spread_too_small():
    flat = {Zone.POBOR: 0.92, Zone.POZOSTALE: 0.95, Zone.OGRANICZANIE: 0.97}
    result = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=1.0, buy_prices=flat)
    # 0,92 zł / 0,9 sprawności = 1,02 zł > 0,97 zł: ładowanie z sieci się nie opłaca
    assert result.mode == Mode.HOLD
    assert not result.grid_charge
    assert all(row["decyzja"] != "ladowanie_z_sieci" for row in result.schedule)


def test_charged_battery_waits_in_cheap_zone_and_works_in_expensive():
    night = plan(at(12, 4, 2), soc=95, forecast_kwh=1.0, buy_prices=PRICES)
    assert night.mode == Mode.HOLD and night.floor_soc == 100
    day = plan(at(12, 3, 14), soc=60, forecast_kwh=1.0, buy_prices=PRICES)
    assert day.zone == Zone.OGRANICZANIE
    assert day.mode == Mode.HOME and day.source == "magazyn"
    assert 15 <= day.floor_soc <= 30
    assert not day.grid_charge


def test_low_battery_is_saved_for_the_expensive_zone():
    # 11:00, pozostałe godziny (0,90 zł), za dwie godziny droga strefa (0,97 zł)
    low = plan(at(12, 3, 11), soc=30, forecast_kwh=0.0, buy_prices=PRICES)
    assert low.zone == Zone.POZOSTALE
    assert low.mode == Mode.HOLD and low.source == "siec"
    # pełniejszy magazyn starczy na oba rodzaje godzin
    full = plan(at(12, 3, 11), soc=90, forecast_kwh=0.0, buy_prices=PRICES)
    assert full.mode == Mode.HOME


def test_summer_cheap_zone_pv_or_grid():
    sunny = plan(at(7, 3, 10), soc=30, forecast_kwh=45.0, buy_prices=PRICES)
    assert sunny.mode == Mode.HOLD and not sunny.grid_charge
    assert sunny.source == "pv"
    cloudy = plan(at(7, 3, 10), soc=30, forecast_kwh=3.0, buy_prices=PRICES)
    assert cloudy.mode == Mode.GRID_CHARGE
    assert cloudy.floor_soc >= 60


def test_history_shifts_charge_target():
    def evening_heavy(start, end):
        hours = 0.0
        cursor = start
        while cursor < end:
            step = min(cursor.replace(minute=0, second=0) + timedelta(hours=1), end)
            if 13 <= cursor.hour < 20:
                hours += (step - cursor).total_seconds() / 3600
            cursor = step
        return hours * 10 / 7

    flat = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=0.0, daily_load_kwh=5, buy_prices=PRICES)
    heavy = plan(
        at(12, 3, 23, 30), soc=20, forecast_kwh=0.0, daily_load_kwh=5,
        buy_prices=PRICES, load_between=evening_heavy,
    )
    assert heavy.load_from_history and not flat.load_from_history
    assert heavy.floor_soc > flat.floor_soc
    assert heavy.expensive_load_kwh == pytest.approx(10.0)
    # 10 kWh w drogich godzinach / sprawność 0,95 w jedną stronę ≈ 10,5 kWh ≈ 60 % + 15 %
    assert 70 <= heavy.floor_soc <= 80


def _slots(day_start, prices_by_hour, default=0.3, days=2):
    slots = []
    for index in range(96 * days):
        moment = day_start + timedelta(minutes=15 * index)
        slots.append((moment, prices_by_hour.get(moment.hour, default)))
    return slots


def test_sells_from_battery_only_when_it_pays():
    slots = _slots(at(7, 3, 0), {19: 1.0, 20: 1.5})
    common = dict(forecast_kwh=40.0, buy_prices=PRICES, price_slots=slots, sell_enabled=True)
    # 19:10 – cena 1,00 zł, ale o 20 będzie 1,50 zł; przy dużej mocy czekamy na szczyt
    early = plan(at(7, 3, 19, 10), soc=100, sell_power_kw=20.0, **common)
    assert not early.selling
    assert early.sell_slots and early.sell_slots[0].hour == 20
    assert "Sprzedaż nadwyżki zaplanowana na 20:00" in early.reason
    peak = plan(at(7, 3, 20, 10), soc=100, sell_power_kw=20.0, **common)
    assert peak.selling and peak.mode == Mode.SELL
    assert peak.rce_price == pytest.approx(1.5)
    # 1,50 zł za sprzedaż to więcej niż 0,97 zł za późniejszy zakup – opłaca się oddać wszystko
    assert peak.floor_soc == 15
    # gdy sprzedana energia jest warta tylko 50 % RCE (0,75 zł), zostaje zapas na drogi wieczór
    half = plan(at(7, 3, 20, 10), soc=100, sell_power_kw=20.0, sell_factor=0.5, **common)
    assert not half.selling or half.floor_soc > 15
    # sprzedaż wyłączona -> magazyn tylko dla domu
    off = plan(at(7, 3, 20, 10), soc=100, **dict(common, sell_enabled=False))
    assert not off.selling and not off.sell_slots
    # tania strefa w południe -> nie sprzedajemy, PV ładuje magazyn
    noon = plan(at(7, 3, 12), soc=50, **common)
    assert not noon.selling


def test_does_not_sell_energy_that_must_be_bought_back_dearer():
    # grudzień, brak PV: sprzedana energia musiałaby wrócić z sieci po 0,97 zł
    cheap_rce = _slots(at(12, 3, 0), {17: 0.60})
    result = plan(
        at(12, 3, 17, 5), soc=60, forecast_kwh=0.0, buy_prices=PRICES,
        price_slots=cheap_rce, sell_enabled=True,
    )
    assert not result.selling and not result.sell_slots
    assert result.mode == Mode.HOME
    # ale przy bardzo wysokiej cenie RCE sprzedaż wygrywa nawet zimą
    spike = _slots(at(12, 3, 0), {17: 3.5})
    result = plan(
        at(12, 3, 17, 5), soc=60, forecast_kwh=0.0, buy_prices=PRICES,
        price_slots=spike, sell_enabled=True,
    )
    assert result.selling
    # minimalna cena sprzedaży działa jak bezpiecznik
    guarded = plan(
        at(12, 3, 17, 5), soc=60, forecast_kwh=0.0, buy_prices=PRICES,
        price_slots=spike, sell_enabled=True, sell_min_price=4.0,
    )
    assert not guarded.selling


def test_schedule_and_money_fields():
    result = plan(at(12, 3, 12, 30), soc=60, forecast_kwh=4.0, daily_load_kwh=24, buy_prices=PRICES)
    assert len(result.schedule) == 24
    row = result.schedule[0]
    assert set(row) == {
        "godzina", "strefa", "zuzycie_kwh", "pv_kwh", "cena_zakupu", "cena_sprzedazy",
        "decyzja", "z_sieci_kwh", "do_sieci_kwh", "soc_na_koniec",
    }
    assert row["strefa"] == "pozostale" and row["cena_zakupu"] == 0.9
    assert result.savings >= 0


# ------------------------------------------------------ taryfa i rozliczenia
from custom_components.enea_g13active import tariff  # noqa: E402


def test_tariff_prices_match_enea_2026():
    # dystrybucja zmienna netto: stawka sieciowa + jakościowa + OZE + kogeneracyjna
    assert tariff.distribution_gross(Zone.POBOR) == pytest.approx((0.0730 + 0.0435) * 1.23)
    assert tariff.distribution_gross(Zone.POZOSTALE) == pytest.approx((0.2456 + 0.0435) * 1.23)
    assert tariff.distribution_gross(Zone.OGRANICZANIE) == pytest.approx((0.3032 + 0.0435) * 1.23)
    assert tariff.default_buy_prices() == {
        Zone.POBOR: 0.762,
        Zone.POZOSTALE: 0.974,
        Zone.OGRANICZANIE: 1.045,
    }
    assert tariff.ENERGY_GROSS == pytest.approx(tariff.ENERGY_NET * 1.23, abs=0.0001)
    # planer bez podanych cen używa taryfy, a sprzedaż wycenia jak depozyt (× 1,23)
    result = plan(at(12, 3, 14), soc=60, forecast_kwh=0.0)
    assert result.schedule[0]["cena_zakupu"] == 1.045
    slots = _slots(at(12, 3, 0), {17: 1.0})
    priced = plan(at(12, 3, 17, 5), soc=60, forecast_kwh=0.0, price_slots=slots)
    assert priced.schedule[0]["cena_sprzedazy"] == pytest.approx(1.23)


def test_default_tariff_spread_justifies_night_charging():
    # 0,762 zł / 0,9 sprawności = 0,85 zł < 0,974 i 1,045 zł -> opłaca się ładować nocą
    result = plan(at(12, 3, 23, 30), soc=20, forecast_kwh=0.0)
    assert result.mode == Mode.GRID_CHARGE
    assert result.floor_soc >= 70


def test_zones_change_with_the_month_inside_one_plan():
    # 28 lutego 23:30: tania strefa (luty 23–6) kończy się o północy,
    # bo od 1 marca noc to „pozostałe godziny", a tania strefa wypada 10–16
    feb = plan(at(2, 28, 23, 30), soc=20, forecast_kwh=0.0)
    assert feb.zone == Zone.POBOR
    assert feb.next_change == at(3, 1, 0)
    assert feb.next_zone == Zone.POZOSTALE
    assert feb.next_zone_end == at(3, 1, 6)
    assert feb.next_cheap_start == at(3, 1, 10)
    assert feb.mode == Mode.GRID_CHARGE  # ostatnie pół godziny taniego prądu
    by_hour = {row["godzina"]: row for row in feb.schedule}
    assert by_hour["01.03 00:00"]["strefa"] == "pozostale"
    assert by_hour["01.03 00:00"]["cena_zakupu"] == 0.974
    assert by_hour["01.03 06:00"]["strefa"] == "zalecane_ograniczanie"
    assert by_hour["01.03 10:00"]["strefa"] == "zalecany_pobor"
    assert by_hour["01.03 10:00"]["cena_zakupu"] == 0.762

    # 31 października 23:30: w październiku noc jest „pozostała", od 1 listopada tania
    oct_ = plan(at(10, 31, 23, 30), soc=20, forecast_kwh=0.0)
    assert oct_.zone == Zone.POZOSTALE
    assert oct_.next_change == at(11, 1, 0)
    assert oct_.next_zone == Zone.POBOR
    assert oct_.next_zone_end == at(11, 1, 6)
    assert oct_.mode != Mode.GRID_CHARGE  # czeka pół godziny na tanią strefę
    rows = {row["godzina"]: row["decyzja"] for row in oct_.schedule}
    assert rows["01.11 00:00"] == "ladowanie_z_sieci"

    # każdy miesiąc: plan dnia zgadza się z tabelą taryfy
    for month in range(1, 13):
        day = plan(at(month, 15, 0, 5), soc=50, forecast_kwh=5.0)
        limit, cheap = EXPECTED_HOURS[month]
        zones = [row["strefa"] for row in day.schedule]
        assert zones.count("zalecane_ograniczanie") == limit, month
        assert zones.count("zalecany_pobor") == cheap, month


def test_monthly_rcem_settlement_makes_timing_irrelevant():
    spike = _slots(at(12, 3, 0), {17: 3.5})
    common = dict(forecast_kwh=0.0, price_slots=spike, sell_enabled=True)
    hourly = plan(at(12, 3, 17, 5), soc=60, **common)
    assert hourly.selling  # przy godzinowej RCE szczyt cen się liczy
    monthly = plan(at(12, 3, 17, 5), soc=60, rcem_price=0.45, **common)
    assert not monthly.selling  # 0,45 × 1,23 = 0,55 zł < koszt odkupienia
    assert monthly.rce_price == pytest.approx(0.45)
    assert {row["cena_sprzedazy"] for row in monthly.schedule} == {0.553}  # 0,45 × 1,23 = 0,5535
