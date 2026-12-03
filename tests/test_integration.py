"""Testy integracji w prawdziwym Home Assistant (z udawanym falownikiem Deye)."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType

from custom_components.enea_g13active.const import DOMAIN

TZ = ZoneInfo("Europe/Warsaw")
P = "inverter"
PRICES: dict = {}

USER_INPUT = {
    "forecast_tomorrow_entity": "sensor.energy_production_tomorrow",
    "forecast_today_entity": "sensor.energy_production_today",
    "battery_soc_entity": "sensor.inverter_battery",
    "battery_capacity_kwh": 17.6,
    "inverter_type": "deye_solarman",
    "inverter_prefix": "inverter",
    "rce_price_entity": "sensor.rce",
    "managed_loads": ["switch.bojler"],
    "meter_on_winter_time": False,
}


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations, monkeypatch):
    # zamrożony zegar w testach zatrzymałby przerwy między zapisami
    monkeypatch.setattr("custom_components.enea_g13active.inverter._WRITE_PAUSE", 0)

    # testy nie łączą się z PSE; ceny podaje słownik PRICES
    async def fake_fetch(self, day):
        return list(PRICES.get(day, []))

    PRICES.clear()
    monkeypatch.setattr(
        "custom_components.enea_g13active.coordinator.G13Coordinator._async_fetch_day",
        fake_fetch,
    )
    yield


@pytest.fixture
async def inverter(hass: HomeAssistant):
    """Udawany falownik: encje + usługi, które zapisują stan i liczą zapisy."""
    await hass.config.async_set_time_zone("Europe/Warsaw")
    hass.config.latitude = 52.0
    hass.config.longitude = 19.0
    writes: list[tuple[str, object]] = []

    for n in range(1, 7):
        hass.states.async_set(f"number.{P}_program_{n}_soc", "30", {"min": 0, "max": 100})
        hass.states.async_set(
            f"select.{P}_program_{n}_charging",
            "Disabled",
            {"options": ["Disabled", "Grid", "Generator", "Both"]},
        )
    hass.states.async_set(f"switch.{P}_battery_grid_charging", "off")
    hass.states.async_set(
        f"select.{P}_work_mode",
        "Zero Export To Load",
        {"options": ["Selling First", "Zero Export To Load", "Zero Export To CT"]},
    )
    hass.states.async_set(f"select.{P}_time_of_use", "Week")
    hass.states.async_set("sensor.inverter_battery", "20", {"unit_of_measurement": "%"})
    hass.states.async_set(
        "sensor.energy_production_tomorrow", "1.2", {"unit_of_measurement": "kWh"}
    )
    hass.states.async_set(
        "sensor.energy_production_today", "900", {"unit_of_measurement": "Wh"}
    )
    hass.states.async_set("sensor.rce", "450", {"unit_of_measurement": "PLN/MWh"})
    hass.states.async_set("switch.bojler", "off")

    def _entities(call: ServiceCall) -> list[str]:
        ids = call.data["entity_id"]
        return [ids] if isinstance(ids, str) else list(ids)

    async def set_value(call: ServiceCall) -> None:
        for entity_id in _entities(call):
            writes.append((entity_id, call.data["value"]))
            attrs = hass.states.get(entity_id).attributes
            hass.states.async_set(entity_id, str(call.data["value"]), attrs)

    async def select_option(call: ServiceCall) -> None:
        for entity_id in _entities(call):
            writes.append((entity_id, call.data["option"]))
            attrs = hass.states.get(entity_id).attributes
            hass.states.async_set(entity_id, call.data["option"], attrs)

    async def turn(call: ServiceCall) -> None:
        for entity_id in _entities(call):
            writes.append((entity_id, call.service))
            hass.states.async_set(entity_id, "on" if call.service == "turn_on" else "off")

    def register() -> None:
        hass.services.async_register("number", "set_value", set_value)
        hass.services.async_register("select", "select_option", select_option)
        for domain in ("switch", "homeassistant"):
            hass.services.async_register(domain, "turn_on", turn)
            hass.services.async_register(domain, "turn_off", turn)

    register()
    hass.data["mock_inverter_register"] = register
    return writes


KEYS = {
    "_strefa": "zone",
    "_poziom": "battery_soc",
    "_cena_rce": "rce_price",
    "_zuzycie_drogie": "expensive_load",
    "_nastepna_strefa": "next_zone",
    "_zrodlo": "source",
    "_cena_tania": "price_cheap",
    "_cena_droga": "price_expensive",
    "_wartosc_sprzedazy": "sell_factor_pct",
    "_oszczednosc": "savings",
    "_prognoza_nastepna": "next_zone_load",
    "_zuzycie_poprzednia": "previous_zone_usage",
    "_zuzycie_biezaca": "current_zone_usage",
    "_tryb_magazynu": "mode",
    "_docelowy_soc": "target_soc",
    "_tani_prad": "cheap",
    "_drogi_prad": "expensive",
    "_sterowanie_automatyczne": "enabled",
    "_sprzedaz_z_magazynu": "sell_enabled",
}


def _state(hass, suffix):
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    matches = [
        entry.entity_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN
        and entry.unique_id == f"{entry.config_entry_id}_{KEYS[suffix]}"
    ]
    assert len(matches) == 1, matches
    return hass.states.get(matches[0])


async def _setup(hass, data=None):
    entry = MockConfigEntry(domain=DOMAIN, data=data or USER_INPUT, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # integracja ładuje prawdziwe platformy number/switch, które nadpisują udawane usługi
    hass.data["mock_inverter_register"]()
    return entry


async def _switch(hass, entity_id, service):
    # prawdziwa usługa switch została w teście podmieniona – wołamy encję bezpośrednio
    from homeassistant.helpers import entity_component  # noqa: F401

    platform_entities = hass.data["entity_components"]["switch"].entities
    entity = next(e for e in platform_entities if e.entity_id == entity_id)
    if service == "turn_on":
        await entity.async_turn_on()
    else:
        await entity.async_turn_off()
    await hass.async_block_till_done()


async def test_config_flow_requires_forecast_and_checks_inverter(hass, inverter):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    required = [str(key) for key in result["data_schema"].schema if key.__class__.__name__ == "Required"]
    assert "forecast_tomorrow_entity" in required

    bad = dict(USER_INPUT, inverter_prefix="falownik")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], bad)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"inverter_prefix": "inverter_entities_missing"}
    assert "falownik_program_1_soc" in result["description_placeholders"]["missing"]

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["forecast_tomorrow_entity"] == "sensor.energy_production_tomorrow"
    await hass.async_block_till_done()


async def test_preview_mode_does_not_touch_inverter(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 23, 30, tzinfo=TZ))
    await _setup(hass)
    assert _state(hass, "_strefa").state == "zalecany_pobor"
    assert _state(hass, "_tryb_magazynu").state == "ladowanie_z_sieci"
    assert _state(hass, "_tani_prad").state == "on"
    assert _state(hass, "_drogi_prad").state == "off"
    assert _state(hass, "_sterowanie_automatyczne").state == "off"
    assert inverter == []  # nic nie zapisano do falownika


async def test_night_charging_then_expensive_zone(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 23, 30, tzinfo=TZ))
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    await _switch(hass, _state(hass, "_sterowanie_automatyczne").entity_id, "turn_on")

    target = int(float(_state(hass, "_docelowy_soc").state))
    assert 70 <= target <= 95
    for n in range(1, 7):
        assert float(hass.states.get(f"number.{P}_program_{n}_soc").state) == target
        assert hass.states.get(f"select.{P}_program_{n}_charging").state == "Grid"
    assert hass.states.get(f"switch.{P}_battery_grid_charging").state == "on"
    assert hass.states.get(f"select.{P}_work_mode").state == "Zero Export To Load"

    # kolejne przeliczenie bez zmian -> żadnych nowych zapisów
    count = len(inverter)
    await coordinator.async_refresh()
    assert len(inverter) == count

    # magazyn naładowany -> podtrzymanie (SOC 100, bez ładowania z sieci)
    hass.states.async_set("sensor.inverter_battery", str(target), {"unit_of_measurement": "%"})
    await coordinator.async_refresh()
    assert _state(hass, "_tryb_magazynu").state == "podtrzymanie"
    assert float(hass.states.get(f"number.{P}_program_3_soc").state) == 100
    assert hass.states.get(f"select.{P}_program_3_charging").state == "Disabled"

    # droga strefa -> dom z magazynu do minimalnego SOC
    freezer.move_to(datetime(2026, 12, 4, 8, 0, tzinfo=TZ))
    await coordinator.async_refresh()
    assert _state(hass, "_strefa").state == "zalecane_ograniczanie"
    assert _state(hass, "_drogi_prad").state == "on"
    # dom z magazynu; magazyn pracuje do poziomu, który plan przewiduje na koniec dnia
    assert _state(hass, "_tryb_magazynu").state == "zasilanie_domu"
    assert 15 <= float(hass.states.get(f"number.{P}_program_1_soc").state) <= 40
    assert hass.states.get(f"select.{P}_program_1_charging").state == "Disabled"
    # odbiornik wyłączony po wyjściu z taniej strefy
    assert ("switch.bojler", "turn_off") in inverter

    # początek taniej strefy -> odbiornik włączony
    freezer.move_to(datetime(2026, 12, 4, 23, 0, 10, tzinfo=TZ))
    await coordinator.async_refresh()
    assert ("switch.bojler", "turn_on") in inverter


async def test_selling_and_restoring_work_mode(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 7, 3, 22, 0, tzinfo=TZ))  # po zachodzie słońca
    hass.states.async_set("sensor.inverter_battery", "100", {"unit_of_measurement": "%"})
    hass.states.async_set("sensor.energy_production_tomorrow", "40", {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.energy_production_today", "40", {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.rce", "1200", {"unit_of_measurement": "PLN/MWh"})
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    await _switch(hass, _state(hass, "_sterowanie_automatyczne").entity_id, "turn_on")
    assert hass.states.get(f"select.{P}_work_mode").state == "Zero Export To Load"

    await _switch(hass, _state(hass, "_sprzedaz_z_magazynu").entity_id, "turn_on")
    assert _state(hass, "_tryb_magazynu").state == "sprzedaz"
    assert hass.states.get(f"select.{P}_work_mode").state == "Selling First"
    floor = float(hass.states.get(f"number.{P}_program_6_soc").state)
    assert 15 <= floor < 100

    # cena spada do zera -> sprzedaż nic nie daje, powrót do poprzedniego trybu pracy
    hass.states.async_set("sensor.rce", "0", {"unit_of_measurement": "PLN/MWh"})
    await coordinator.async_refresh()
    assert hass.states.get(f"select.{P}_work_mode").state == "Zero Export To Load"
    assert _state(hass, "_tryb_magazynu").state == "zasilanie_domu"


async def test_turning_control_off_releases_inverter(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 23, 30, tzinfo=TZ))
    await _setup(hass)
    switch_id = _state(hass, "_sterowanie_automatyczne").entity_id
    await _switch(hass, switch_id, "turn_on")
    assert hass.states.get(f"select.{P}_program_2_charging").state == "Grid"
    await _switch(hass, switch_id, "turn_off")
    for n in range(1, 7):
        assert float(hass.states.get(f"number.{P}_program_{n}_soc").state) == 15
        assert hass.states.get(f"select.{P}_program_{n}_charging").state == "Disabled"
    count = len(inverter)
    await hass.async_block_till_done()
    assert len(inverter) == count


async def test_without_inverter_and_unload(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 11, 34, tzinfo=TZ))
    data = {
        "forecast_tomorrow_entity": "sensor.energy_production_tomorrow",
        "battery_soc_entity": "sensor.inverter_battery",
        "battery_capacity_kwh": 17.6,
        "inverter_type": "none",
        "meter_on_winter_time": False,
    }
    entry = await _setup(hass, data)
    assert _state(hass, "_strefa").state == "pozostale"
    await _switch(hass, _state(hass, "_sterowanie_automatyczne").entity_id, "turn_on")
    assert inverter == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow_changes_configuration(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 11, 34, tzinfo=TZ))
    entry = await _setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    changed = dict(USER_INPUT, battery_capacity_kwh=20.0)
    changed.pop("rce_price_entity")
    changed.pop("managed_loads")
    result = await hass.config_entries.options.async_configure(result["flow_id"], changed)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.conf["battery_capacity_kwh"] == 20.0
    assert coordinator.conf["rce_price_entity"] is None
    assert not coordinator.conf["managed_loads"]


async def test_battery_level_sensor_follows_source(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 11, 34, tzinfo=TZ))
    await _setup(hass)
    sensor = _state(hass, "_poziom")
    assert float(sensor.state) == 20
    assert sensor.attributes["unit_of_measurement"] == "%"
    assert sensor.attributes["device_class"] == "battery"
    # zmiana w falowniku widoczna od razu, bez czekania na przeliczenie planu
    hass.states.async_set("sensor.inverter_battery", "57", {"unit_of_measurement": "%"})
    await hass.async_block_till_done()
    assert float(_state(hass, "_poziom").state) == 57
    hass.states.async_set("sensor.inverter_battery", "unavailable")
    await hass.async_block_till_done()
    assert _state(hass, "_poziom").state == "unknown"


def _day_prices(day, peak_hours, peak=1.5, base=0.3):
    """Ceny kwadransowe: wysoka cena w podanych godzinach lokalnych."""
    from datetime import UTC, timedelta

    slots = []
    start = datetime(day.year, day.month, day.day, tzinfo=TZ)
    for index in range(96):
        moment = start + timedelta(minutes=15 * index)
        slots.append((moment.astimezone(UTC), peak if moment.hour in peak_hours else base))
    return slots


async def test_sells_only_in_best_price_quarters(hass, inverter, freezer):
    from datetime import date

    freezer.move_to(datetime(2026, 7, 3, 19, 5, tzinfo=TZ))
    PRICES[date(2026, 7, 3)] = _day_prices(date(2026, 7, 3), peak_hours={20})
    hass.states.async_set("sensor.inverter_battery", "100", {"unit_of_measurement": "%"})
    hass.states.async_set("sensor.energy_production_tomorrow", "40", {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.energy_production_today", "40", {"unit_of_measurement": "kWh"})
    data = dict(USER_INPUT)
    data.pop("rce_price_entity")
    entry = await _setup(hass, data)
    coordinator = entry.runtime_data
    await _switch(hass, _state(hass, "_sterowanie_automatyczne").entity_id, "turn_on")
    await _switch(hass, _state(hass, "_sprzedaz_z_magazynu").entity_id, "turn_on")

    # 19:05 – cena 0,30 zł, poniżej progu: czekamy na 20:00
    assert float(_state(hass, "_cena_rce").state) == pytest.approx(0.3)
    assert _state(hass, "_tryb_magazynu").state == "zasilanie_domu"
    assert hass.states.get(f"select.{P}_work_mode").state == "Zero Export To Load"
    planned = _state(hass, "_tryb_magazynu").attributes["planowana_sprzedaz"]
    assert planned and all(slot.startswith("20:") for slot in planned)

    # 20:05 – najdroższa godzina: sprzedaż
    freezer.move_to(datetime(2026, 7, 3, 20, 5, tzinfo=TZ))
    await coordinator.async_refresh()
    assert float(_state(hass, "_cena_rce").state) == pytest.approx(1.5)
    assert _state(hass, "_tryb_magazynu").state == "sprzedaz"
    assert hass.states.get(f"select.{P}_work_mode").state == "Selling First"

    # 21:05 – po szczycie cen: koniec sprzedaży
    freezer.move_to(datetime(2026, 7, 3, 21, 5, tzinfo=TZ))
    await coordinator.async_refresh()
    assert _state(hass, "_tryb_magazynu").state == "zasilanie_domu"
    assert hass.states.get(f"select.{P}_work_mode").state == "Zero Export To Load"


async def test_zone_usage_sensors_follow_counter(hass, inverter, freezer):
    counter = "sensor.inverter_total_load_consumption"

    def set_counter(value):
        hass.states.async_set(counter, str(value), {"unit_of_measurement": "kWh"})

    # 10:02 – początek strefy „pozostałe" (10–13) w grudniu
    freezer.move_to(datetime(2026, 12, 3, 10, 2, tzinfo=TZ))
    set_counter(1000.0)
    entry = await _setup(hass, dict(USER_INPUT, load_energy_entity=counter))
    coordinator = entry.runtime_data
    assert _state(hass, "_nastepna_strefa").state == "zalecane_ograniczanie"
    assert float(_state(hass, "_prognoza_nastepna").state) == pytest.approx(15 / 24 * 7, abs=0.01)
    assert float(_state(hass, "_zuzycie_biezaca").state) == 0
    assert _state(hass, "_zuzycie_poprzednia").state == "unknown"

    freezer.move_to(datetime(2026, 12, 3, 12, 30, tzinfo=TZ))
    set_counter(1001.8)
    await coordinator.async_refresh()
    assert float(_state(hass, "_zuzycie_biezaca").state) == pytest.approx(1.8)

    # 13:00 – zaczyna się droga strefa; poprzednia (10–13) zużyła 2,5 kWh
    freezer.move_to(datetime(2026, 12, 3, 13, 0, 10, tzinfo=TZ))
    set_counter(1002.5)
    await coordinator.async_refresh()
    previous = _state(hass, "_zuzycie_poprzednia")
    assert float(previous.state) == pytest.approx(2.5)
    assert previous.attributes["strefa"] == "pozostale"
    assert float(_state(hass, "_zuzycie_biezaca").state) == 0
    assert _state(hass, "_nastepna_strefa").state == "pozostale"

    freezer.move_to(datetime(2026, 12, 3, 15, 0, tzinfo=TZ))
    set_counter(1004.0)
    await coordinator.async_refresh()
    assert float(_state(hass, "_zuzycie_biezaca").state) == pytest.approx(1.5)
    assert float(_state(hass, "_zuzycie_poprzednia").state) == pytest.approx(2.5)


async def test_source_and_savings_sensors(hass, inverter, freezer):
    # droga strefa, naładowany magazyn -> najtaniej z magazynu
    freezer.move_to(datetime(2026, 12, 3, 14, 0, tzinfo=TZ))
    hass.states.async_set("sensor.inverter_battery", "70", {"unit_of_measurement": "%"})
    entry = await _setup(hass)
    source = _state(hass, "_zrodlo")
    assert source.state == "magazyn"
    plan = source.attributes["plan_godzinowy"]
    assert len(plan) == 24 and plan[0]["strefa"] == "zalecane_ograniczanie"
    assert plan[0]["cena_zakupu"] == 1.045  # stawka z taryfy dla drogiej strefy
    assert float(_state(hass, "_oszczednosc").state) > 0

    # tania strefa w nocy -> najtaniej z sieci
    freezer.move_to(datetime(2026, 12, 4, 1, 0, tzinfo=TZ))
    await entry.runtime_data.async_refresh()
    assert _state(hass, "_zrodlo").state == "siec"


async def test_tariff_defaults_and_validity_warning(hass, inverter, freezer):
    freezer.move_to(datetime(2026, 12, 3, 14, 0, tzinfo=TZ))
    entry = await _setup(hass)
    # energia 0,6187 + dystrybucja zmienna brutto w strefie
    assert float(_state(hass, "_cena_tania").state) == pytest.approx(0.762)
    assert float(_state(hass, "_cena_droga").state) == pytest.approx(1.045)
    assert float(_state(hass, "_wartosc_sprzedazy").state) == pytest.approx(123)
    zone = _state(hass, "_strefa")
    assert zone.attributes["cena_zakupu_z_taryfy"]["razem_brutto"] == 1.045
    assert zone.attributes["taryfa_wazna_do"] == "2026-12-31"
    assert not any("taryfy ważnej" in note for note in entry.runtime_data.problems)

    # po Nowym Roku integracja przypomina o sprawdzeniu nowej taryfy
    freezer.move_to(datetime(2027, 1, 2, 14, 0, tzinfo=TZ))
    await entry.runtime_data.async_refresh()
    assert any("taryfy ważnej do 31.12.2026" in note for note in entry.runtime_data.problems)


async def test_old_example_prices_are_replaced_once(hass, inverter, freezer, hass_storage):
    """Przykładowe ceny z wersji 2.0 są jednorazowo zastępowane stawkami z taryfy."""
    from pytest_homeassistant_custom_component.common import mock_restore_cache_with_extra_data

    from homeassistant.core import State
    from homeassistant.helpers import entity_registry as er

    freezer.move_to(datetime(2026, 12, 3, 14, 0, tzinfo=TZ))
    entry = MockConfigEntry(domain=DOMAIN, data=USER_INPUT, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    ids = {}
    for key in ("price_cheap", "price_expensive"):
        ids[key] = registry.async_get_or_create(
            "number", DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry
        ).entity_id

    def restored(entity_id, value):
        return (
            State(entity_id, str(value)),
            {"native_max_value": 5, "native_min_value": 0, "native_step": 0.001,
             "native_unit_of_measurement": "zł/kWh", "native_value": value},
        )

    # 0,69 to stara wartość przykładowa; 1,20 użytkownik wpisał sam
    mock_restore_cache_with_extra_data(
        hass, [restored(ids["price_cheap"], 0.69), restored(ids["price_expensive"], 1.20)]
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get(ids["price_cheap"]).state) == pytest.approx(0.762)
    assert float(hass.states.get(ids["price_expensive"]).state) == pytest.approx(1.20)
