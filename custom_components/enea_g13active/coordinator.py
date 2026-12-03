"""Koordynator: zbiera dane, liczy plan i steruje falownikiem oraz odbiornikami."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET, UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CAPACITY,
    CONF_FORECAST_TODAY,
    CONF_FORECAST_TOMORROW,
    CONF_INVERTER_PREFIX,
    CONF_INVERTER_TYPE,
    CONF_LOAD_ENERGY,
    CONF_LOADS,
    CONF_METER_WINTER_TIME,
    CONF_RCE_ENTITY,
    CONF_SOC_ENTITY,
    DEFAULT_CAPACITY,
    DEFAULTS_VERSION,
    DEFAULT_PREFIX,
    DEFAULT_SETTINGS,
    DOMAIN,
    HISTORY_DAYS,
    INVERTER_DEYE,
    PRICE_REFRESH_MINUTES,
    SET_DAILY_LOAD,
    SET_EFFICIENCY,
    SET_ENABLED,
    SET_FORECAST_FACTOR,
    SET_GRID_CHARGE_POWER,
    SET_LOAD_MARGIN,
    SET_MIN_SOC,
    SET_PRICE_CHEAP,
    SET_PRICE_EXPENSIVE,
    SET_PRICE_NEUTRAL,
    SET_RCEM,
    SET_SELL,
    SET_SELL_FACTOR,
    SET_SELL_POWER,
    SET_SELL_PRICE,
    STORAGE_VERSION,
    UPDATE_MINUTES,
)
from .history import LoadModel
from .inverter import DeyeSolarmanController
from .planner import Plan, PlanInput, make_plan
from .prices import PSE_URL, PriceSlots, parse_pse
from .tariff import VALID_UNTIL
from .zones import Zone, zone_at, zone_start

_LOGGER = logging.getLogger(__name__)

_ENERGY_FACTORS = {"wh": 0.001, "kwh": 1.0, "mwh": 1000.0}


class G13Coordinator(DataUpdateCoordinator[Plan]):
    """Liczy plan co kilka minut i przy każdej zmianie godziny."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=UPDATE_MINUTES),
        )
        self.conf: dict = {**entry.data, **entry.options}
        self.settings: dict[str, float | bool] = dict(DEFAULT_SETTINGS)
        self.controller: DeyeSolarmanController | None = None
        if self.conf.get(CONF_INVERTER_TYPE) == INVERTER_DEYE:
            self.controller = DeyeSolarmanController(
                hass, self.conf.get(CONF_INVERTER_PREFIX) or DEFAULT_PREFIX
            )
        self.problems: list[str] = []
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._latched: dict[str, float] = {}
        self._last_zone: Zone | None = None
        self._unsub_hour = None
        self.load_model: LoadModel | None = None
        self._history_day: date | None = None
        self.prices: PriceSlots = []
        # stan licznika zużycia na początku bloków stref: ISO czasu -> kWh
        self._marks: dict[str, float] = {}
        self.zone_usage: dict = {}
        # True: ustawienia zapisane przed wprowadzeniem stawek z taryfy
        self.migrate_old_defaults = False
        self._prices_fetched: datetime | None = None

    # ------------------------------------------------------------------ start
    async def async_start(self) -> None:
        """Wczytaj zapamiętane dane i włącz wyzwalanie o pełnych godzinach."""
        stored = await self._store.async_load() or {}
        self._latched = dict(stored.get("latched", {}))
        self._marks = dict(stored.get("marks", {}))
        self.migrate_old_defaults = stored.get("defaults_version", 1) < DEFAULTS_VERSION
        if self.migrate_old_defaults:
            self._save()
        if self.controller is not None:
            self.controller.previous_work_mode = stored.get("previous_work_mode")

        @callback
        def _on_hour(_now: datetime) -> None:
            self.hass.async_create_task(self.async_request_refresh())

        self._unsub_hour = async_track_time_change(
            self.hass, _on_hour, minute=[0, 15, 30, 45], second=5
        )

    @callback
    def async_stop(self) -> None:
        if self._unsub_hour is not None:
            self._unsub_hour()
            self._unsub_hour = None

    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {
                "latched": self._latched,
                "marks": self._marks,
                "defaults_version": DEFAULTS_VERSION,
                "previous_work_mode": (
                    self.controller.previous_work_mode if self.controller else None
                ),
            },
            5,
        )

    # ----------------------------------------------------------- odczyt encji
    def _number(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    def _energy_kwh(self, entity_id: str | None) -> float | None:
        value = self._number(entity_id)
        if value is None:
            return None
        unit = str(
            self.hass.states.get(entity_id).attributes.get("unit_of_measurement", "kWh")
        ).lower()
        return value * _ENERGY_FACTORS.get(unit, 1.0)

    def _rce_price(self) -> float | None:
        """Cena RCE w zł/kWh (czujniki zwykle podają zł/MWh)."""
        entity_id = self.conf.get(CONF_RCE_ENTITY)
        value = self._number(entity_id)
        if value is None:
            return None
        unit = str(
            self.hass.states.get(entity_id).attributes.get("unit_of_measurement", "")
        ).lower()
        if "mwh" in unit or (not unit and abs(value) > 20):
            return value / 1000.0
        return value

    def _forecast(self, day: date) -> float | None:
        today = dt_util.now().date()
        if day == today:
            value = self._energy_kwh(self.conf.get(CONF_FORECAST_TODAY))
            if value is not None:
                return value
            return self._latched.get(day.isoformat())
        if day == today + timedelta(days=1):
            return self._energy_kwh(self.conf.get(CONF_FORECAST_TOMORROW))
        return None

    def _sun_times(self, day: date) -> tuple[datetime, datetime] | None:
        rise = get_astral_event_date(self.hass, SUN_EVENT_SUNRISE, day)
        sunset = get_astral_event_date(self.hass, SUN_EVENT_SUNSET, day)
        if rise is None or sunset is None:
            return None
        return dt_util.as_local(rise), dt_util.as_local(sunset)

    def _latch_forecast(self) -> None:
        """Zapamiętaj prognozę „na jutro" – po północy będzie prognozą „na dziś"."""
        today = dt_util.now().date()
        tomorrow = (today + timedelta(days=1)).isoformat()
        value = self._energy_kwh(self.conf.get(CONF_FORECAST_TOMORROW))
        changed = False
        if value is not None and self._latched.get(tomorrow) != value:
            self._latched[tomorrow] = value
            changed = True
        for key in [key for key in self._latched if key < today.isoformat()]:
            del self._latched[key]
            changed = True
        if changed:
            self._save()

    # ------------------------------------------------------- historia zużycia
    async def _async_refresh_history(self) -> str | None:
        """Raz na dobę wczytaj godzinowe zużycie z ostatnich miesięcy."""
        entity_id = self.conf.get(CONF_LOAD_ENERGY)
        if not entity_id:
            self.load_model = None
            return None
        today = dt_util.now().date()
        if self._history_day == today:
            return None
        if "recorder" not in self.hass.config.components:
            return "Rejestrator (recorder) jest wyłączony – brak historii zużycia."
        # import dopiero tutaj: integracja działa także bez rejestratora
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )

        end = dt_util.start_of_local_day()
        start = end - timedelta(days=HISTORY_DAYS)
        try:
            rows = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                dt_util.as_utc(start),
                dt_util.as_utc(end),
                {entity_id},
                "hour",
                {"energy": UnitOfEnergy.KILO_WATT_HOUR},
                {"change"},
            )
        except Exception as err:  # noqa: BLE001 - historia nie może zatrzymać sterowania
            return f"Nie udało się wczytać historii zużycia: {err}"
        hourly: dict[datetime, float] = {}
        for row in rows.get(entity_id, []):
            change = row.get("change")
            if change is None:
                continue
            hourly[dt_util.as_local(dt_util.utc_from_timestamp(row["start"]))] = float(
                change
            )
        self.load_model = LoadModel(hourly, today)
        self._history_day = today
        if not self.load_model.ready:
            return (
                "Za mało historii zużycia (potrzeba kilku dni danych godzinowych) – "
                "używam stałego zużycia dobowego."
            )
        return None

    async def _async_stat_sum(
        self, entity_id: str, start: datetime, end: datetime, period: str
    ) -> float | None:
        """Zużycie w przedziale policzone ze statystyk rejestratora."""
        if end <= start or "recorder" not in self.hass.config.components:
            return None
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )

        try:
            rows = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                dt_util.as_utc(start),
                dt_util.as_utc(end),
                {entity_id},
                period,
                {"energy": UnitOfEnergy.KILO_WATT_HOUR},
                {"change"},
            )
        except Exception:  # noqa: BLE001
            return None
        values = [
            row["change"] for row in rows.get(entity_id, []) if row.get("change") is not None
        ]
        return float(sum(values)) if values else None

    async def _async_track_zone_usage(self, now: datetime) -> None:
        """Rzeczywiste zużycie w bieżącej i poprzedniej strefie (z licznika)."""
        entity_id = self.conf.get(CONF_LOAD_ENERGY)
        if not entity_id:
            self.zone_usage = {}
            return
        winter = bool(self.conf.get(CONF_METER_WINTER_TIME, False))
        current_start = zone_start(now, winter)
        previous_start = zone_start(current_start - timedelta(minutes=1), winter)
        current_key = current_start.isoformat()
        previous_key = previous_start.isoformat()
        counter = self._energy_kwh(entity_id)
        changed = False

        if counter is not None and current_key not in self._marks:
            if (now - current_start) <= timedelta(minutes=UPDATE_MINUTES + 1):
                self._marks[current_key] = counter
            else:
                # integracja nie działała na początku strefy – odtwórz ze statystyk
                since = await self._async_stat_sum(entity_id, current_start, now, "5minute")
                if since is not None:
                    self._marks[current_key] = counter - since
            changed = current_key in self._marks

        current_kwh = None
        if counter is not None and current_key in self._marks:
            current_kwh = counter - self._marks[current_key]
            if current_kwh < 0:  # licznik został wyzerowany
                self._marks[current_key] = counter
                current_kwh, changed = 0.0, True

        previous_kwh = None
        if current_key in self._marks and previous_key in self._marks:
            previous_kwh = self._marks[current_key] - self._marks[previous_key]
            if previous_kwh < 0:
                previous_kwh = None
        if previous_kwh is None:
            previous_kwh = await self._async_stat_sum(
                entity_id, previous_start, current_start, "hour"
            )

        keep = {current_key, previous_key}
        for key in [key for key in self._marks if key not in keep]:
            del self._marks[key]
            changed = True
        if changed:
            self._save()

        self.zone_usage = {
            "current_kwh": None if current_kwh is None else round(current_kwh, 2),
            "current_start": current_start,
            "previous_kwh": None if previous_kwh is None else round(previous_kwh, 2),
            "previous_zone": zone_at(previous_start, winter),
            "previous_start": previous_start,
            "previous_end": current_start,
        }

    def _load_between(self, start: datetime, end: datetime) -> float | None:
        if self.load_model is None or not self.load_model.ready:
            return None
        return self.load_model.predict(
            start, end, float(self.settings[SET_LOAD_MARGIN])
        )

    # ---------------------------------------------------------------- ceny RCE
    async def _async_fetch_day(self, day: date) -> PriceSlots:
        """Pobierz ceny RCE z PSE dla jednej doby handlowej."""
        session = async_get_clientsession(self.hass)
        params = {
            "$filter": f"business_date eq '{day.isoformat()}'",
            "$first": "200",
        }
        async with session.get(
            PSE_URL, params=params, timeout=aiohttp.ClientTimeout(total=20)
        ) as response:
            response.raise_for_status()
            return parse_pse(await response.json(content_type=None))

    async def _async_refresh_prices(self) -> str | None:
        now = dt_util.now()
        today = now.date()
        tomorrow = today + timedelta(days=1)
        has_tomorrow = any(
            dt_util.as_local(start).date() == tomorrow for start, _ in self.prices
        )
        age = (
            None
            if self._prices_fetched is None
            else (now - self._prices_fetched).total_seconds() / 60
        )
        due = age is None or age >= PRICE_REFRESH_MINUTES
        # ceny na jutro pojawiają się po południu – wtedy sprawdzaj częściej
        if not due and not has_tomorrow and now.hour >= 13 and age >= 15:
            due = True
        if not due:
            return None
        self._prices_fetched = now
        try:
            slots = await self._async_fetch_day(today)
            slots += await self._async_fetch_day(tomorrow)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            return f"Nie udało się pobrać cen RCE z PSE: {err}"
        if slots:
            self.prices = sorted(slots, key=lambda item: item[0])
        return None

    # ------------------------------------------------------------ aktualizacja
    async def _async_update_data(self) -> Plan:
        self._latch_forecast()
        settings = self.settings
        history_note = await self._async_refresh_history()
        price_note = await self._async_refresh_prices()
        await self._async_track_zone_usage(dt_util.now())
        plan = make_plan(
            PlanInput(
                now=dt_util.now(),
                soc=self._number(self.conf.get(CONF_SOC_ENTITY)),
                capacity_kwh=float(self.conf.get(CONF_CAPACITY, DEFAULT_CAPACITY)),
                min_soc=float(settings[SET_MIN_SOC]),
                daily_load_kwh=float(settings[SET_DAILY_LOAD]),
                forecast_factor=float(settings[SET_FORECAST_FACTOR]) / 100.0,
                forecast=self._forecast,
                sun_times=self._sun_times,
                sell_enabled=bool(settings[SET_SELL]),
                rce_price=self._rce_price(),
                sell_min_price=float(settings[SET_SELL_PRICE]),
                meter_on_winter_time=bool(self.conf.get(CONF_METER_WINTER_TIME, False)),
                load_between=self._load_between,
                price_slots=self.prices or None,
                sell_power_kw=float(settings[SET_SELL_POWER]),
                buy_prices={
                    Zone.POBOR: float(settings[SET_PRICE_CHEAP]),
                    Zone.POZOSTALE: float(settings[SET_PRICE_NEUTRAL]),
                    Zone.OGRANICZANIE: float(settings[SET_PRICE_EXPENSIVE]),
                },
                sell_factor=float(settings[SET_SELL_FACTOR]) / 100.0,
                efficiency=float(settings[SET_EFFICIENCY]) / 100.0,
                grid_charge_kw=float(settings[SET_GRID_CHARGE_POWER]),
                rcem_price=float(settings[SET_RCEM]),
            )
        )

        problems: list[str] = []
        if plan.forecast_missing:
            problems.append("Brak prognozy PV – przyjmuję produkcję 0 kWh.")
        if self._number(self.conf.get(CONF_SOC_ENTITY)) is None:
            problems.append("Brak odczytu poziomu naładowania magazynu.")
        if dt_util.now().date() > VALID_UNTIL:
            problems.append(
                f"Strefy i ceny pochodzą z taryfy ważnej do {VALID_UNTIL:%d.%m.%Y} – "
                "sprawdź nową taryfę Enea i zaktualizuj integrację lub ceny."
            )
        if history_note:
            problems.append(history_note)
        if price_note and settings[SET_SELL]:
            problems.append(price_note)
        if settings[SET_SELL] and plan.rce_price is None and not settings[SET_RCEM]:
            problems.append("Brak ceny RCE – sprzedaż z magazynu wstrzymana.")

        if settings[SET_ENABLED]:
            if self.controller is not None:
                previous_mode = self.controller.previous_work_mode
                await self.controller.async_apply(
                    plan.floor_soc, plan.grid_charge, plan.selling
                )
                problems.extend(self.controller.problems)
                if previous_mode != self.controller.previous_work_mode:
                    self._save()
            await self._async_switch_loads(plan.zone)
        self._last_zone = plan.zone
        self.problems = problems
        return plan

    async def _async_switch_loads(self, zone: Zone) -> None:
        """Włącz odbiorniki na początku taniej strefy, wyłącz na jej końcu."""
        loads = self.conf.get(CONF_LOADS) or []
        if not loads or self._last_zone is None or zone == self._last_zone:
            return
        if zone == Zone.POBOR:
            service = "turn_on"
        elif self._last_zone == Zone.POBOR:
            service = "turn_off"
        else:
            return
        await self.hass.services.async_call(
            "homeassistant", service, {"entity_id": list(loads)}, blocking=False
        )

    async def async_set_setting(self, key: str, value: float | bool) -> None:
        """Zmiana ustawienia z encji (przełącznik / liczba)."""
        self.settings[key] = value
        if key == SET_ENABLED and not value:
            await self.async_release_inverter()
        await self.async_refresh()

    async def async_release_inverter(self) -> None:
        """Po wyłączeniu sterowania: zwykła praca (dom z magazynu, bez ładowania z sieci)."""
        if self.controller is None:
            return
        await self.controller.async_apply(
            int(round(float(self.settings[SET_MIN_SOC]))), False, False
        )
        self._save()
