"""Koordynator: zbiera dane, liczy plan i steruje falownikiem oraz odbiornikami."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET
from homeassistant.core import HomeAssistant, callback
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
    CONF_LOADS,
    CONF_METER_WINTER_TIME,
    CONF_RCE_ENTITY,
    CONF_SOC_ENTITY,
    DEFAULT_CAPACITY,
    DEFAULT_PREFIX,
    DEFAULT_SETTINGS,
    DOMAIN,
    INVERTER_DEYE,
    SET_DAILY_LOAD,
    SET_ENABLED,
    SET_FORECAST_FACTOR,
    SET_MIN_SOC,
    SET_SELL,
    SET_SELL_PRICE,
    SET_USE_NEUTRAL,
    STORAGE_VERSION,
    UPDATE_MINUTES,
)
from .inverter import DeyeSolarmanController
from .planner import Plan, PlanInput, make_plan
from .zones import Zone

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

    # ------------------------------------------------------------------ start
    async def async_start(self) -> None:
        """Wczytaj zapamiętane dane i włącz wyzwalanie o pełnych godzinach."""
        stored = await self._store.async_load() or {}
        self._latched = dict(stored.get("latched", {}))
        if self.controller is not None:
            self.controller.previous_work_mode = stored.get("previous_work_mode")

        @callback
        def _on_hour(_now: datetime) -> None:
            self.hass.async_create_task(self.async_request_refresh())

        self._unsub_hour = async_track_time_change(
            self.hass, _on_hour, minute=0, second=5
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

    # ------------------------------------------------------------ aktualizacja
    async def _async_update_data(self) -> Plan:
        self._latch_forecast()
        settings = self.settings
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
                use_battery_in_neutral=bool(settings[SET_USE_NEUTRAL]),
                sell_enabled=bool(settings[SET_SELL]),
                rce_price=self._rce_price(),
                sell_min_price=float(settings[SET_SELL_PRICE]),
                meter_on_winter_time=bool(self.conf.get(CONF_METER_WINTER_TIME, False)),
            )
        )

        problems: list[str] = []
        if plan.forecast_missing:
            problems.append("Brak prognozy PV – przyjmuję produkcję 0 kWh.")
        if self._number(self.conf.get(CONF_SOC_ENTITY)) is None:
            problems.append("Brak odczytu poziomu naładowania magazynu.")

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
