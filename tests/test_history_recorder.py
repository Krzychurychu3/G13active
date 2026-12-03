"""Test wczytywania historii zużycia z prawdziwego rejestratora Home Assistant."""

from datetime import datetime

import pytest

from .test_integration import (  # noqa: F401 - inverter to fixture
    PRICES,
    TZ,
    USER_INPUT,
    _setup,
    _state,
    inverter,
)


@pytest.fixture(autouse=True)
def _enable(recorder_mock, enable_custom_integrations, monkeypatch):
    # rejestrator musi wystartować przed Home Assistant, stąd osobny plik
    monkeypatch.setattr("custom_components.enea_g13active.inverter._WRITE_PAUSE", 0)

    async def fake_fetch(self, day):
        return []

    monkeypatch.setattr(
        "custom_components.enea_g13active.coordinator.G13Coordinator._async_fetch_day",
        fake_fetch,
    )
    yield


async def test_history_drives_charge_target(hass, inverter, freezer):
    """Zużycie z historii (skupione w drogich godzinach) podnosi cel ładowania."""
    from datetime import timedelta

    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import async_import_statistics
    from homeassistant.util import dt as dt_util

    now = datetime(2026, 12, 3, 23, 30, tzinfo=TZ)
    freezer.move_to(now)
    rows = []
    total = 0.0
    start = datetime(2026, 10, 20, 0, 0, tzinfo=TZ)
    while start < datetime(2026, 12, 3, 23, 0, tzinfo=TZ):
        # 1,2 kWh w każdej godzinie 13–20, poza tym 0,2 kWh  -> 12,4 kWh na dobę
        total += 1.2 if 13 <= start.hour < 20 else 0.2
        rows.append({"start": dt_util.as_utc(start), "state": total, "sum": total})
        start += timedelta(hours=1)
    metadata = {
        "has_mean": False,
        "has_sum": True,
        "name": None,
        "source": "recorder",
        "statistic_id": "sensor.inverter_total_load_consumption",
        "unit_of_measurement": "kWh",
        "unit_class": "energy",
    }
    try:
        from homeassistant.components.recorder.models import StatisticMeanType

        metadata["mean_type"] = StatisticMeanType.NONE
    except ImportError:
        pass
    async_import_statistics(hass, metadata, rows)
    await get_instance(hass).async_block_till_done()

    entry = await _setup(hass, dict(USER_INPUT, load_energy_entity="sensor.inverter_total_load_consumption"))
    coordinator = entry.runtime_data
    assert coordinator.load_model is not None and coordinator.load_model.ready
    assert coordinator.load_model.recent_daily_kwh == pytest.approx(11.8, abs=0.8)
    plan = coordinator.data
    assert plan.load_from_history
    sensor = _state(hass, "_zuzycie_drogie")
    assert sensor.attributes["zrodlo"] == "historia"
    # drogie godziny grudnia: 7–10 (3 h × 0,2) i 13–20 (7 h × 1,2) = 9,0 kWh + 10 % zapasu
    assert float(sensor.state) == pytest.approx(9.9, abs=0.3)
    assert plan.mode.value == "ladowanie_z_sieci"

    # integracja wystartowała w środku strefy – zużycie poprzedniej strefy (20–23)
    # jest odtwarzane ze statystyk godzinowych: 3 h × 0,2 kWh
    previous = _state_by_key(hass, "previous_zone_usage")
    assert float(previous.state) == pytest.approx(0.6, abs=0.05)
    assert previous.attributes["strefa"] == "pozostale"


def _state_by_key(hass, key):
    from homeassistant.helpers import entity_registry as er

    from custom_components.enea_g13active.const import DOMAIN

    registry = er.async_get(hass)
    entity_id = next(
        entry.entity_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN and entry.unique_id == f"{entry.config_entry_id}_{key}"
    )
    return hass.states.get(entity_id)
